"""Podcast mode: two hosts, Maya and Leo, talk through a topic or a source, and you can cut in.

Say "you both decide" (or press the button) and they agree on what you should do.
The source is shortened to what the local model can read quickly on a CPU, so long documents
are covered by their most important sentences, not every word.
"""

import asyncio
import io
import re
import time
import uuid
import wave
from collections import Counter
from datetime import datetime
from pathlib import Path

import aiohttp
from aiohttp import web

from assistant import ROOT, Call, take_sentence

OUT = ROOT / "generations" / "podcasts"
HOSTS = {"MAYA": "caramel-2-female", "LEO": "caramel-2-male"}
NAMES = {"MAYA": "Maya", "LEO": "Leo"}
DECIDE = re.compile(r"\b(decide|decision|verdict|conclu\w*|wrap (it )?up|bottom line|what should i do)\b", re.I)

# Each beat is (host, job). {p} is the discussion point.
SHORT = [("LEO", "react, then give the single most useful fact or idea about: {p}"),
         ("MAYA", "react, then say what the listener could actually do about it")]
NORMAL = [("LEO", "react, then bring the most surprising fact or idea about: {p}"),
          ("MAYA", "react, then ask Leo a sharp question about it"),
          ("LEO", "answer her, and add a trade-off or a risk"),
          ("MAYA", "give one practical thing the listener could do about: {p}")]
DETAILED = NORMAL[:3] + [("MAYA", "push back or add a real example, explaining how it works in practice"),
                         ("LEO", "give one more detail from the source about: {p}, or say what people get wrong"),
                         NORMAL[3]]
LENGTHS = {  # how many points, beats per point, words per line, and how much of the source to read
    "short": dict(points=2, beats=SHORT, words=30, budget=2800, label="short, about one minute"),
    "normal": dict(points=4, beats=NORMAL, words=40, budget=4800, label="normal, about four minutes"),
    "detailed": dict(points=7, beats=DETAILED, words=55, budget=7000, label="detailed, about ten minutes"),
}
INTRO = [("MAYA", "open the show: welcome the listener, and say in one or two sentences what today's episode "
                  "is about and why it matters to them")]
OUTRO = [("MAYA", "wrap up: the two or three biggest takeaways, in plain words"),
         ("LEO", "give a final thought, then invite the listener to ask you both to decide what they should do")]
VERDICT = [("MAYA", "the listener asked you both to decide. Give ONE clear recommendation for them, based on "
                    "everything discussed, and say why in one sentence"),
           ("LEO", "agree, or adjust her recommendation, and name the biggest risk to watch for"),
           ("MAYA", "give the first two concrete steps the listener should take this week, then close the show warmly")]

RULES = """You write the next line of a two-host podcast. Every word is spoken out loud by a voice model.
MAYA: warm, curious and practical. She wants to know what the listener should actually do.
LEO: calm and analytical. He brings evidence, trade-offs and risks, and sometimes disagrees.
How they talk: like two friends on a mic, not like a report. React to the last line first ("Right,", "Hmm, but", "Wait, really?"), then add ONE new idea. Short sentences. An "um" or "you know" now and then, not in every line. Never repeat what was already said. Never read out lists.
Use the source for facts. When it doesn't say, use general knowledge, never invent numbers, and say when you're unsure.
The LISTENER can cut in. When they do, talk to them directly as "you".
Write numbers as words. No markdown, no stage directions, no speaker name, no quotes. Just the words they say.

Example of the style:
MAYA: Okay, so here's what surprised me. People who work from home save about an hour a day.
LEO: An hour! That's, um, five hours a week. But I'd want to know what they do with it.
"""


# ---------------------------------------------------------------------------
# Reading a source
# ---------------------------------------------------------------------------

def _html(raw: bytes) -> tuple:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(raw, "lxml")
    title = (soup.find("meta", property="og:title") or {}).get("content") or (soup.title.string if soup.title else "")
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "aside", "form", "svg", "figure"]):
        tag.decompose()
    root = soup.find("article") or soup.find("main") or soup.body or soup
    parts = [t.get_text(" ", strip=True) for t in root.find_all(["h1", "h2", "h3", "p", "li", "blockquote"])]
    return (title or "").strip(), "\n".join(p for p in parts if len(p) > 30 or p.endswith("?"))


def _pdf(raw: bytes) -> tuple:
    import fitz
    with fitz.open(stream=raw, filetype="pdf") as doc:
        return (doc.metadata or {}).get("title", ""), "\n".join(page.get_text() for page in doc)


def _docx(raw: bytes) -> tuple:
    import docx
    d = docx.Document(io.BytesIO(raw))
    return d.core_properties.title or "", "\n".join(p.text for p in d.paragraphs)


def read_file(name: str, raw: bytes) -> tuple:
    kind = Path(name).suffix.lower()
    if kind == ".pdf":
        title, text = _pdf(raw)
    elif kind == ".docx":
        title, text = _docx(raw)
    elif kind in (".html", ".htm"):
        title, text = _html(raw)
    else:
        title, text = "", raw.decode("utf-8", errors="replace")
    return title or Path(name).stem, text


async def read_link(http: aiohttp.ClientSession, url: str) -> tuple:
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) CaramelPodcast/1.0"}
    async with http.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=25), allow_redirects=True) as res:
        if res.status >= 400:
            raise ValueError(f"The page answered with error {res.status}. Try another link, or paste the text.")
        raw = b""
        async for chunk in res.content.iter_chunked(1 << 16):  # one read() returns only what has arrived so far
            raw += chunk
            if len(raw) > 8 * 1024 * 1024:
                break
        if "pdf" in res.headers.get("Content-Type", "") or url.lower().endswith(".pdf"):
            return _pdf(raw)
        return _html(raw)


def condense(text: str, budget: int) -> str:
    """Keep the most important sentences, in their original order, within `budget` characters.

    A sentence counts as important when it uses the document's most frequent words.
    """
    text = re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", text)).strip()
    if len(text) <= budget:
        return text
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n", text) if len(s.strip()) > 25]
    words = lambda s: [w for w in re.findall(r"[a-z']+", s.lower()) if len(w) > 3]
    freq = Counter(w for s in sentences for w in set(words(s)))
    scores = [sum(freq[w] for w in set(words(s))) / (len(words(s)) + 6) ** 0.5 * (1.3 if i < 4 else 1)
              for i, s in enumerate(sentences)]
    keep, used = set(), 0
    for i in sorted(range(len(sentences)), key=lambda i: -scores[i]):
        if used + len(sentences[i]) + 1 <= budget:
            keep.add(i)
            used += len(sentences[i]) + 1
    return "\n".join(sentences[i] if i - 1 in keep or i == min(keep) else "... " + sentences[i] for i in sorted(keep))


async def add_source(request: web.Request) -> web.Response:
    """Take a topic, a link, pasted text or a file, and keep its text for the podcast."""
    app = request.app
    if request.headers.get("Origin") not in {f"http://{h}" for h in app["hosts"]}:
        raise web.HTTPForbidden(text="Use the local page.")
    fields = {}
    reader = await request.multipart()
    while part := await reader.next():
        if part.name == "file" and part.filename:
            fields["file"] = (part.filename, await part.read())
        elif part.name in ("topic", "text"):
            fields[part.name] = (await part.text()).strip()[:400_000]
    try:
        if "file" in fields and fields["file"][1]:
            title, text = read_file(*fields["file"])
        elif fields.get("text"):
            title, text = fields.get("topic") or "your text", fields["text"]
        elif re.match(r"https?://\S+$", fields.get("topic", "")):
            title, text = await read_link(app["http"], fields["topic"])
        elif fields.get("topic"):
            title, text = fields["topic"][:200], ""
        else:
            raise ValueError("Type a topic, paste a link or text, or choose a file.")
        title = re.sub(r"\s+", " ", title).strip()[:160]
        if fields.get("topic") and not text.strip() and "file" not in fields and fields["topic"].startswith("http"):
            raise ValueError("That page has no readable text. Paste the text instead.")
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    except Exception as exc:
        print(f"Couldn't read the source: {exc!r}", flush=True)
        return web.json_response({"error": "Couldn't read that. Try another link or file, or paste the text."}, status=400)
    sources = app["sources"]
    while len(sources) >= 5:
        sources.pop(next(iter(sources)))
    sid = uuid.uuid4().hex
    sources[sid] = {"title": title, "text": text}
    return web.json_response({"id": sid, "title": title, "words": len(text.split())})


# ---------------------------------------------------------------------------
# The show
# ---------------------------------------------------------------------------

class Podcast(Call):
    name = "Podcast"

    def __init__(self, *args, sources: dict, model: str):
        super().__init__(*args)
        self.sources, self.model = sources, model
        self.lines = []  # {"who", "text" as written, "heard": [sentences], "beat": index}
        self.beats, self.pos, self.first = [], 0, 0  # the running order, the next beat, first line shown to the model
        self.plan = None
        self.audio = {}  # sentence id -> list of 16-bit audio chunks, for saving
        self.saved = None

    async def start(self, request: dict):
        source = self.sources.get(str(request.get("source")))
        if not source:
            await self.send("error", text="The source was lost. Start the podcast again.")
            return
        self.length = LENGTHS.get(request.get("length"), LENGTHS["normal"])
        self.title = source["title"]
        if source["text"].strip():
            body = condense(source["text"], self.length["budget"])
            about = f"SOURCE ({self.title}):\n{body}"
        else:
            about = f"There is no source document. The topic is: {self.title}"
        self.messages = [{"role": "system", "content": f"{RULES}\nEpisode length: {self.length['label']}.\n\n{about}"}]
        self.vad.reset()
        self.answer()

    # The page reports what was heard; the hosts only remember that.

    def record(self, sid: int, pcm: bytes):
        self.audio.setdefault(sid, []).append(pcm)

    def spoken(self, sid: int):
        if sid in self.sentences:
            item = self.sentences[sid][1]
            if isinstance(item, dict) and any(line is item["line"] for line in self.lines):
                item["line"]["heard"].append(item["text"])
                item["line"]["sids"].append(sid)

    def get_ready(self):
        pass  # the episode keeps the model busy anyway

    async def stop_reply(self):
        await super().stop_reply()
        # Lines that were written but never heard go back into the running order.
        beats = [line["beat"] for line in self.lines if not line["heard"] and line["beat"] is not None]
        self.pos = min([self.pos, *beats])
        self.lines = [line for line in self.lines if line["heard"]]
        for line in self.lines:
            line["text"] = " ".join(line["heard"])

    async def ask(self, text: str):
        await self.stop_reply()
        self.answer(text=text)

    async def finished(self, rid: int):
        if rid == self.reply_id and self.sounding:
            self.sounding = False
            done = self.plan is not None and self.pos >= len(self.beats)
            await self.send("state", state="done" if done else "listening")
            if done:
                self.save()

    # Running the show ----------------------------------------------------------

    async def _answer(self, rid: int, t0: float, audio=None, text=None):
        try:
            if audio is not None:
                await self.send("state", state="thinking")
                text = await self.models.transcribe(audio)
                self.unheard = []
            if text and re.search(r"\w", text):
                await self.send("user", text=text)
                self.lines.append({"who": "LISTENER", "text": text, "heard": [text], "sids": [], "beat": None})
                if DECIDE.search(text):
                    self.beats[self.pos:] = VERDICT
                else:
                    ended = self.plan is not None and self.pos >= len(self.beats)
                    last = next((l["who"] for l in reversed(self.lines) if l["who"] in HOSTS), "LEO")
                    first, other = ("MAYA", "LEO") if last == "LEO" else ("LEO", "MAYA")
                    reply = [(first, "answer the listener directly and briefly"),
                             (other, "add a different angle or a practical tip" +
                              ("" if ended else ", then steer back to the episode"))]
                    self.beats[self.pos:self.pos] = reply
            if self.plan is None:
                await self._make_plan()
            if self.pos >= len(self.beats):
                await self.send("state", state="done")
                return
            await self._say(rid, self._script())
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"Error: {exc!r}", flush=True)
            offline = isinstance(exc, aiohttp.ClientConnectionError)
            await self.send("error", text="Ollama isn't running. Start it, then press Start podcast again."
                            if offline else str(exc))
            await self.send("state", state="listening")

    async def _make_plan(self):
        tokens = len(self.messages[0]["content"]) // 4
        await self.send("state", state=f"Reading the source, about {max(5, tokens // 50 + 8)} seconds")
        n = self.length["points"]
        prompt = (f"Plan an episode. Reply with a short catchy title on the first line, then {n} discussion points, "
                  f"one per line, each under twelve words. Nothing else.")
        out = ""
        async for piece in self.models.think(self.http, self.messages + [{"role": "user", "content": prompt}],
                                             limit=40 + 20 * n, model=self.model):
            out += piece
        rows = [re.sub(r"^\W*(\d+[.)]|title\s*:|point\s*\d*\s*:)?\s*|[*#\"]", "", r, flags=re.I).strip()
                for r in out.splitlines()]
        rows = [r for r in rows if r]
        title, points = (rows[0], rows[1:1 + n]) if len(rows) > 1 else (self.title, [])
        self.plan = {"title": title[:120], "points": points or ["the main idea", "what it means for you"]}
        show = INTRO + [(who, job.format(p=p)) for p in self.plan["points"] for who, job in self.length["beats"]] + OUTRO
        pending = self.beats[self.pos:]  # you may have asked something while the plan was being made
        self.beats = pending if pending[-1:] == VERDICT[-1:] else pending + show
        self.pos = 0
        await self.send("title", text=self.plan["title"])

    def _brief(self, who: str, job: str) -> str:
        # Older lines drop out in blocks, so the model rarely has to reread the transcript.
        if len(self.lines) - self.first > 22:
            self.first += 8
        transcript = "\n".join(f"{l['who']}: {l['text'].strip()}" for l in self.lines[self.first:])
        points = "\n".join(f"{i}. {p}" for i, p in enumerate(self.plan["points"], 1))
        return (f"Episode: {self.plan['title']}\nPlan:\n{points}\n\nTRANSCRIPT SO FAR:\n{transcript or '(nothing yet)'}"
                f"\n\nNow write {who}'s next line, under {self.length['words']} words. Job: {job}.")

    async def _script(self):
        """Write the show line by line. Each line is spoken while the next is being written."""
        while self.pos < len(self.beats):
            who, job = self.beats[self.pos]
            line = {"who": who, "text": "", "heard": [], "sids": [], "beat": self.pos}
            prompt = [self.messages[0], {"role": "user", "content": self._brief(who, job)}]
            self.lines.append(line)
            self.pos += 1
            buffer, opening, started = "", True, False
            async for piece in self.models.think(self.http, prompt, limit=int(self.length["words"] * 2.2),
                                                 model=self.model):
                buffer += piece.replace("\u2014", ", ")
                if not started:  # the model sometimes starts with the speaker's name anyway
                    if len(buffer) < 8:
                        continue
                    buffer = re.sub(r"^\W*(maya|leo)\W*:\s*", "", buffer, flags=re.I).lstrip('"')
                    started = True
                if m := re.search(r"\b(MAYA|LEO|LISTENER)\s*:", buffer):  # it started writing the other host
                    buffer = buffer[:m.start()]
                    break
                while True:
                    sentence, buffer = take_sentence(buffer, opening)
                    if not sentence:
                        break
                    opening = False
                    line["text"] += " " + sentence
                    yield {"text": sentence, "voice": HOSTS[who], "tone": "normal", "who": NAMES[who], "line": line}
            if buffer.strip().strip('"'):
                line["text"] += " " + buffer.strip().strip('"')
                yield {"text": buffer.strip().strip('"'), "voice": HOSTS[who], "tone": "normal",
                       "who": NAMES[who], "line": line}

    def save(self):
        """Keep what was heard: a WAV file and a transcript, in generations/podcasts/."""
        heard = [line for line in self.lines if line["heard"]]
        if not any(line["who"] in HOSTS for line in heard):
            return
        OUT.mkdir(parents=True, exist_ok=True)
        if not self.saved:
            title = (self.plan or {}).get("title") or self.title
            slug = re.sub(r"[^\w]+", "-", title.lower()).strip("-")[:60] or "episode"
            self.saved = OUT / f"{datetime.now():%Y-%m-%d %H%M} {slug}"
        with wave.open(str(self.saved.with_suffix(".wav")), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(48000)
            for line in heard:
                for sid in line["sids"]:
                    w.writeframes(b"".join(self.audio.get(sid, [])))
        text = [f"# {(self.plan or {}).get('title') or self.title}"]
        text += [f"**{NAMES.get(l['who'], 'You')}:** {' '.join(l['heard'])}" for l in heard]
        self.saved.with_suffix(".md").write_text("\n\n".join(text) + "\n", encoding="utf-8")
        print(f"Saved {self.saved.with_suffix('.wav')}", flush=True)
        asyncio.ensure_future(self.send("saved", path=str(self.saved.relative_to(ROOT)).replace("\\", "/")))
