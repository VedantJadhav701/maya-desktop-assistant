"""Meeting notes: Maya listens to your microphone and to what your speakers play (the other people on a call),
writes down what is said, and at the end sums it up: what it was about, what was decided, and who does what.

Everything stays on this computer, in notes/. Let the others know you're taking notes.
"""

import json
import queue
import re
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
NOTES = ROOT / "notes"
RATE, FRAME = 16000, 512
CHUNK_MIN, CHUNK_MAX = 12 * RATE, 30 * RATE  # Whisper hears best in pieces of up to 30 seconds
PAUSE = 16  # frames of quiet (about half a second) where a piece may end
PHANTOM = re.compile(r"^(?:you|thank you\.?|thanks for watching!?|bye\.?|\.+|music|\[.*\]|\(.*\))$", re.I)

PIECE = """You take notes on part of a meeting. Reply in JSON only:
{"points": ["what was discussed, one short sentence each"], "decisions": ["what was agreed"],
 "actions": [{"task": "what someone will do", "who": "the person's name, or empty"}]}
Use only what is in the transcript. Up to 6 points. A decision is only what the people clearly agreed or
decided ("we agreed", "we decided", "let's go with"): don't guess. Empty lists are fine. The transcript may have
speech-recognition mistakes: guess the meant word only when it is obvious."""

OVERALL = """You write the heading of meeting notes. Reply in JSON only:
{"title": "a short title, 3 to 6 words", "summary": "two or three plain sentences on what the meeting was about and how it ended"}
Use only what is in the notes."""


class Recorder:
    """The microphone and the speakers' sound, mixed, cut into pieces at pauses, and written down."""

    def __init__(self, transcribe, fix=None, mic=None, quiet=lambda: False):
        """transcribe(audio) -> text, run on the recorder's own thread. quiet(): True while Maya is talking."""
        self.transcribe, self.fix, self.mic_device, self.quiet = transcribe, fix, mic, quiet
        self.frames = queue.Queue()
        self.pieces = queue.Queue()
        self.loop_lock = threading.Lock()
        self.loop_buf = np.zeros(0, dtype=np.float32)
        self.lines, self.running, self.speakers = [], False, False
        self.started = self.ended = None
        self.mic = self.loopback = self.pa = None
        self.live = None
        self.done = threading.Event()  # set when everything heard is written down

    # Sound in ---------------------------------------------------------------------------------------

    def start(self, label: str = "meeting"):
        import sounddevice as sd
        from assistant import SpeechDetector
        NOTES.mkdir(exist_ok=True)
        self.started, self.label = datetime.now(), label
        self.live = NOTES / f"{self.started:%Y-%m-%d %H%M} {label} (live).txt"
        self.vad = SpeechDetector()
        self.running = True
        self.mic = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=FRAME,
                                  device=self.mic_device, callback=self._heard)
        self.mic.start()
        try:
            self._open_loopback()
        except Exception as exc:  # no loopback device: notes from the microphone only
            print(f"Can't hear the speakers: {exc!r}", flush=True)
        threading.Thread(target=self._cut, name="meeting-cut", daemon=True).start()
        threading.Thread(target=self._write, name="meeting-write", daemon=True).start()

    def _open_loopback(self):
        import pyaudiowpatch as pyaudio
        self.pa = pyaudio.PyAudio()
        dev = self.pa.get_default_wasapi_loopback()
        rate, channels = int(dev["defaultSampleRate"]), max(1, int(dev["maxInputChannels"]))

        def heard(data, frames, info, status):
            x = np.frombuffer(data, dtype=np.float32).reshape(-1, channels).mean(axis=1)
            if rate == 48000:
                x = x[: len(x) // 3 * 3].reshape(-1, 3).mean(axis=1)  # 48k to 16k
            elif rate != RATE:
                x = np.interp(np.arange(0, len(x), rate / RATE), np.arange(len(x)), x).astype(np.float32)
            with self.loop_lock:
                self.loop_buf = np.concatenate([self.loop_buf, x.astype(np.float32)])[-RATE:]  # keep at most 1 s
            return (None, pyaudio.paContinue)

        self.loopback = self.pa.open(format=pyaudio.paFloat32, channels=channels, rate=rate, input=True,
                                     input_device_index=dev["index"], frames_per_buffer=rate // 20,
                                     stream_callback=heard)
        self.speakers = True
        print(f"Also hearing {dev['name']}", flush=True)

    def _heard(self, data, frames, at, status):
        self.frames.put(data[:, 0].copy())

    def _mixed(self, x: np.ndarray) -> np.ndarray:
        """The microphone frame, plus the same length of what the speakers played. Silence plays nothing."""
        with self.loop_lock:
            take = self.loop_buf[:len(x)]
            self.loop_buf = self.loop_buf[len(take):]
            if len(self.loop_buf) > RATE // 2:  # running behind: drop the oldest
                self.loop_buf = self.loop_buf[-RATE // 4:]
        if self.quiet():  # Maya talking: neither her voice nor its echo goes in the notes
            return np.zeros_like(x)
        if len(take):
            x = x.copy()
            x[:len(take)] += take
        return np.clip(x, -1, 1)

    # Cutting into pieces and writing them down -------------------------------------------------------

    def _cut(self):
        piece, quiet, voiced, at = [], 0, 0, 0.0
        while self.running or not self.frames.empty():
            try:
                x = self.frames.get(timeout=0.5)
            except queue.Empty:
                continue
            if len(x) != FRAME:
                continue
            x = self._mixed(x)
            p = self.vad(x)
            if not piece:
                at = time.time()
            piece.append(x)
            voiced += p > 0.5
            quiet = quiet + 1 if p < 0.35 else 0
            n = len(piece) * FRAME
            if (n >= CHUNK_MIN and quiet >= PAUSE) or n >= CHUNK_MAX or (quiet > 90 and n >= 4 * RATE):
                if voiced >= 10:
                    self.pieces.put((at, np.concatenate(piece)))
                piece, quiet, voiced = [], 0, 0
        if piece and voiced >= 10:
            self.pieces.put((at, np.concatenate(piece)))
        self.pieces.put(None)

    def _write(self):
        while (item := self.pieces.get()) is not None:
            at, audio = item
            try:
                text = self.transcribe(audio)
            except Exception as exc:
                print(f"Couldn't write down a piece: {exc!r}", flush=True)
                continue
            if self.fix:
                text, _ = self.fix(text)
            text = text.strip()
            if not text or PHANTOM.match(text) or re.search(r"thanks for watching|like and subscribe", text, re.I):
                continue
            stamp = time.strftime("%H:%M", time.localtime(at))
            self.lines.append((stamp, text))
            with open(self.live, "a", encoding="utf-8") as f:
                f.write(f"[{stamp}] {text}\n")
        self.ended = datetime.now()
        self.done.set()

    def stop(self) -> None:
        """Stop listening. Pieces already heard are still written down: wait on self.done."""
        self.running = False
        for s in (self.mic,):
            if s is not None:
                s.stop()
                s.close()
        if self.loopback is not None:
            try:
                self.loopback.stop_stream()
                self.loopback.close()
            finally:
                self.pa.terminate()
        self.mic = self.loopback = None

    def transcript(self) -> str:
        return "\n".join(f"[{s}] {t}" for s, t in self.lines)

    def minutes(self) -> float:
        return ((self.ended or datetime.now()) - self.started).total_seconds() / 60


# ---- Summing up -----------------------------------------------------------------------------------

def split(transcript: str, size: int = 5000) -> list:
    parts, part = [], ""
    for line in transcript.splitlines():
        if len(part) + len(line) > size and part:
            parts.append(part)
            part = ""
        part += line + "\n"
    return parts + ([part] if part.strip() else [])


async def ask_json(think, system: str, text: str, limit: int) -> dict:
    out = "".join([p async for p in think([{"role": "system", "content": system}, {"role": "user", "content": text}],
                                          limit, "json")])
    try:
        data = json.loads(out)
    except ValueError:
        m = re.search(r"\{.*\}", out, re.S)
        data = json.loads(m[0]) if m else {}
    return data if isinstance(data, dict) else {}


def _texts(items) -> list:
    return [str(i).strip(" .") for i in items or [] if isinstance(i, (str, int, float)) and str(i).strip(" .")]


def _same(a: str, b: str) -> bool:
    import difflib
    return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio() > 0.8


async def sum_up(think, transcript: str, progress=None) -> dict:
    """{"title", "summary", "points", "decisions", "actions": [{"task", "who"}]}.
    think(messages, limit, fmt) yields the model's answer. Long meetings are summed up a piece at a time."""
    points, decisions, actions = [], [], []
    parts = split(transcript)
    for i, part in enumerate(parts):
        if progress:
            progress(i + 1, len(parts))
        data = await ask_json(think, PIECE, part, 400)
        points += _texts(data.get("points"))
        for d in _texts(data.get("decisions")):
            if not any(_same(d, e) for e in decisions):
                decisions.append(d)
        for a in data.get("actions") or []:
            if isinstance(a, dict) and str(a.get("task", "")).strip(" ."):
                task, who = str(a["task"]).strip(" ."), str(a.get("who") or "").strip(" .")
                if who.lower() in ("", "none", "unknown", "empty", "n/a", "someone", "unassigned"):
                    who = ""
                if not any(_same(task, b["task"]) for b in actions):
                    actions.append({"task": task, "who": who})
            elif isinstance(a, str) and a.strip(" ."):
                actions.append({"task": a.strip(" ."), "who": ""})
    notes = "\n".join(["Points:"] + [f"- {p}" for p in points[:24]] + ["Decisions:"] +
                      [f"- {d}" for d in decisions] + ["Action items:"] +
                      [f"- {a['task']}" + (f" ({a['who']})" if a["who"] else "") for a in actions])
    head = await ask_json(think, OVERALL, notes[:5000], 160) if points or decisions or actions else {}
    return {"title": str(head.get("title") or "").strip(" .\"") or "Meeting notes",
            "summary": str(head.get("summary") or "").strip(), "points": points, "decisions": decisions,
            "actions": actions}


def save(rec: Recorder, notes: dict) -> Path:
    """notes/2026-12-20 1430 Weekly sync.md: the summary first, then everything that was said."""
    safe = re.sub(r"[^\w\- ]+", "", notes["title"]).strip()[:50] or "Meeting"
    path = NOTES / f"{rec.started:%Y-%m-%d %H%M} {safe}.md"
    end = rec.ended or datetime.now()
    out = [f"# {notes['title']}", "",
           f"{rec.started:%A %d %B %Y}, {rec.started:%H:%M} to {end:%H:%M} ({round(rec.minutes())} minutes)", ""]
    if notes["summary"]:
        out += [notes["summary"], ""]
    if notes["decisions"]:
        out += ["## Decisions", ""] + [f"- {d}" for d in notes["decisions"]] + [""]
    if notes["actions"]:
        out += ["## Action items", ""] + [f"- [ ] {a['task']}" + (f" ({a['who']})" if a["who"] else "")
                                         for a in notes["actions"]] + [""]
    if notes["points"]:
        out += ["## What was discussed", ""] + [f"- {p}" for p in notes["points"]] + [""]
    out += ["## Transcript", "", rec.transcript() or "(nothing was heard)", ""]
    path.write_text("\n".join(out), encoding="utf-8")
    try:
        rec.live.unlink()
    except OSError:
        pass
    return path


def latest() -> Path:
    files = sorted((p for p in NOTES.glob("*.md")), key=lambda p: p.stat().st_mtime) if NOTES.exists() else []
    return files[-1] if files else None


def read_notes(path: Path) -> dict:
    """The parts of a saved notes file, for reading them out."""
    text = path.read_text(encoding="utf-8")
    title = re.search(r"^# (.+)$", text, re.M)
    sections = dict(re.findall(r"^## (.+?)\n\n(.*?)(?=\n## |\Z)", text, re.S | re.M))
    head = text.split("\n## ", 1)[0].splitlines()
    summary = " ".join(l for l in head[3:] if l.strip())

    def items(name):
        return [re.sub(r"^- (?:\[[ x]\] )?", "", l).strip() for l in sections.get(name, "").splitlines()
                if l.startswith("- ")]
    return {"title": title[1] if title else path.stem, "when": head[2] if len(head) > 2 else "",
            "summary": summary, "decisions": items("Decisions"), "actions": items("Action items")}
