"""Call Caramel: a voice agent you talk to like a phone call. Everything runs on this computer.

Browser microphone -> Silero (are you talking?) -> Cohere Nano (what did you say?)
-> a local model in Ollama (what to answer) -> Caramel-2 (say it) -> browser speakers
"""

import argparse
import asyncio
import ctypes
import importlib.util
import json
import os
import re
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import aiohttp
import numpy as np
import onnxruntime
import torch
from aiohttp import web
from faster_whisper import WhisperModel
from num2words import num2words

from caramel import SAMPLE_RATE, STYLES, VOICES, CaramelEngine

EARS = os.environ.get("MAYA_EARS", "nano")  # "nano" (ears.py), or a Whisper model such as large-v3-turbo
WHISPER = "large-v3-turbo" if EARS == "nano" else EARS  # with Nano, only the backup
ROOT = Path(__file__).resolve().parent
OLLAMA = "http://127.0.0.1:11434"
# Live audio skips mastering, so level it here. Keep it modest: Windows sound effects can add 5 to 8 dB, then clip.
GAIN = {"caramel-2-female": 1.25, "caramel-2-male": 0.95}
# Of 20 seeds tested, the best mix of right words and smooth sound. A seed can get the words right and still sound rough.
SEED = {"caramel-2-female": 9, "caramel-2-male": 9}
STEPS = 10  # quality steps. More is smoother but slower; 10 is about twice as fast as it plays

MIC_RATE = 16000
FRAME = 512  # samples per microphone frame, 32 ms, the size Silero expects
PRE_ROLL = 16  # frames kept from before speech was noticed, so first words aren't cut off
START_FRAMES = 3  # about 0.1 s of speech starts your turn
INTERRUPT_FRAMES = 8  # about 0.25 s of speech interrupts the agent, so a cough doesn't
END_FRAMES = 8  # about 0.25 s of silence ends your turn. If you carry on before the answer starts, both parts count
MAX_TURN_FRAMES = 30 * MIC_RATE // FRAME

RULES = """You are on a live phone call. Everything you write is spoken out loud.
Talk the way people really talk on the phone: one to three short sentences, then let the other person speak.
Ask at most one question at a time. Plain spoken English only: no lists, no markdown, no emoji, no stage directions.
Write numbers, times and prices as words.
What you read from the caller is a speech transcript, so it can contain mishearings. If something makes no sense, ask.
You can only talk. Never claim that you booked, sent, looked up or changed anything. If you don't know, say so.

"""


def load_agents() -> list:
    return json.loads((ROOT / "agents.json").read_text(encoding="utf-8"))


def speakable(text: str) -> str:
    """Remove what can't be spoken, and write digits out as words."""
    text = re.sub(r"[*_`#~|<>\[\]{}]|[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]", "", text)
    text = text.replace("\u2014", ", ").replace("\u2013", " to ").replace("%", " percent").replace("&", " and ")
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    text = re.sub(r"\d+(\.\d+)?", lambda m: num2words(m[0]), text)
    return re.sub(r"\s+([,.!?])", r"\1", re.sub(r"\s+", " ", text)).strip()


def take_sentence(buffer: str, opening: bool):
    """Split off the first full sentence, joining very short ones like "Sure!" to the next.

    The opening of an answer may also split at a comma, so the agent starts talking sooner.
    """
    if opening and (m := re.match(r"(?:\S+\s+){3,}?\S+[,;:]\s+", buffer)) and not re.search(r"[.!?]\s", m[0]):
        return m[0].strip(), buffer[m.end():]
    for m in re.finditer(r"[.!?\u2026]+[\"')]*\s+", buffer):
        if len(buffer[:m.end()].split()) >= (3 if opening else 5):
            return buffer[:m.end()].strip(), buffer[m.end():]
    return None, buffer


class Leveler:
    """Make live audio louder without distorting it: turn the volume down smoothly around loud peaks.

    It looks one 5 ms block ahead, so it holds back the last block until the next chunk or flush().
    """
    BLOCK = SAMPLE_RATE // 200
    CEILING = 0.5

    def __init__(self, gain: float):
        self.gain = self.level = self.node = gain
        self.held = np.zeros(0, dtype=np.float32)

    def __call__(self, chunk: np.ndarray, last: bool = False) -> np.ndarray:
        x = np.concatenate([self.held, chunk])
        if last:
            x = np.pad(x, (0, -len(x) % self.BLOCK + self.BLOCK))
        blocks = x[:len(x) // self.BLOCK * self.BLOCK].reshape(-1, self.BLOCK)
        if len(blocks) < 2:
            self.held = x
            return x[:0]
        safe = np.minimum(self.gain, self.CEILING / np.maximum(np.abs(blocks).max(axis=1), 1e-6))
        out, ramp = [], np.arange(self.BLOCK, dtype=np.float32) / self.BLOCK
        for i in range(len(blocks) - 1):
            self.level = min(safe[i], self.level * 1.03)  # recover slowly, about 50 dB a second
            end = min(self.level, safe[i + 1])
            out.append(blocks[i] * (self.node + (end - self.node) * ramp))
            self.node = end
        self.held = x[(len(blocks) - 1) * self.BLOCK:]
        return np.concatenate(out).astype(np.float32)

    def flush(self) -> np.ndarray:
        return self(np.zeros(0, dtype=np.float32), last=True)


class SpeechDetector:
    """Silero, run straight from the ONNX file in its package (importing the package needs torchaudio)."""

    def __init__(self):
        path = Path(importlib.util.find_spec("silero_vad").origin).parent / "data" / "silero_vad.onnx"
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        self.session = onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
        self.reset()

    def reset(self):
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.context = np.zeros(64, dtype=np.float32)

    def __call__(self, frame: np.ndarray) -> float:
        audio = np.concatenate([self.context, frame])
        self.context = frame[-64:]
        p, self.state = self.session.run(None, {"input": audio[None], "state": self.state,
                                                "sr": np.array(MIC_RATE, dtype=np.int64)})
        return float(p[0, 0])


class Heard(str):
    """What her ears wrote down, and how sure they were: near 0 is certain, below about -0.8 is mostly guessing."""
    sure = 0.0


class Models:
    """The voice runs on the GPU and the ears on the processor, each on a thread of its own, so she can listen while
    she talks. Whisper is the backup: it shares the GPU and its thread, and loads only when it's needed."""

    def __init__(self, llm: str):
        self.llm = self.loaded = llm
        self.keep_alive = "30m"  # how long Ollama keeps the chat model in RAM after its last use
        self.gpu = ThreadPoolExecutor(max_workers=1)
        self.cpu = ThreadPoolExecutor(max_workers=1)
        self.nano = self.whisper = self.fetching = None
        ears = self.cpu.submit(self._load_nano) if EARS == "nano" else None
        self.gpu.submit(self._load_voice).result()
        if ears:
            ears.result()
        if self.nano is None:
            self.gpu.submit(self._load_whisper).result()

    def _load_nano(self):
        try:
            from ears import Nano
            nano = Nano()
            nano(np.zeros(MIC_RATE, dtype=np.float32))
            self.nano = nano
            print("Ears: Cohere Nano, on the processor", flush=True)
        except Exception as exc:
            print(f"Ears: Cohere Nano didn't load ({exc!r}), so Whisper it is", flush=True)

    def _load_voice(self):
        self.voice = CaramelEngine()
        for _ in self.voice.stream("Just warming up.", steps=STEPS):
            pass

    def _load_whisper(self):
        if self.whisper:
            return
        if torch.cuda.is_available():
            # large-v3-turbo hears Indian English and command words far better than small.en (73 vs 67 key
            # words on an en-IN test), for ~0.4 s more per sentence. If the GPU is too full, small.en.
            for name in (WHISPER, "small.en"):
                try:
                    whisper = WhisperModel(name, device="cuda", compute_type="int8_float16")
                    whisper.transcribe(np.zeros(MIC_RATE, dtype=np.float32), language="en")
                    self.whisper = whisper
                    print(f"{'Backup ears' if self.nano else 'Ears'}: {name}", flush=True)
                    break
                except Exception as exc:
                    print(f"Ears: {name} didn't load ({exc!r})", flush=True)
                    torch.cuda.empty_cache()
        if self.whisper is None:
            self.whisper = WhisperModel("small.en", device="cpu", compute_type="int8")
        self._transcribe(np.zeros(MIC_RATE, dtype=np.float32))

    def _transcribe(self, audio: np.ndarray, hint: str = None) -> str:
        self._load_whisper()
        segments, _ = self.whisper.transcribe(audio, language="en", beam_size=1, condition_on_previous_text=False,
                                              initial_prompt=hint)
        kept = [s for s in segments if s.no_speech_prob < 0.6]
        heard = Heard(" ".join(s.text.strip() for s in kept).strip())
        if kept:  # long pieces count for more
            heard.sure = sum(s.avg_logprob * (s.end - s.start) for s in kept) / max(0.1, sum(s.end - s.start for s in kept))
        return heard

    async def transcribe(self, audio: np.ndarray, hint: str = None, check: bool = False) -> str:
        """hint: words you expect to hear, so they win over sound-alikes. Only Whisper can use one; when it isn't loaded
        yet, it starts loading for next time and this returns "".
        check: also find out how sure the words are (.sure), which listens twice to clips of 4 seconds and more."""
        loop = asyncio.get_running_loop()
        if self.nano and not hint:
            try:
                text, sure = await loop.run_in_executor(self.cpu, self.nano, audio, check)
                heard = Heard(text)
                heard.sure = sure
                return heard
            except Exception as exc:
                print(f"Ears: Cohere Nano failed ({exc!r}), asking Whisper", flush=True)
        elif self.nano and not self.whisper:
            self.fetching = self.fetching or self.gpu.submit(self._load_whisper)
            return Heard("")
        return await loop.run_in_executor(self.gpu, self._transcribe, audio, hint)

    async def speak(self, text: str, voice: str, style: str):
        """Yield 16-bit audio while it is being made. Stops early if the caller stops listening."""
        loop, queue, cancel = asyncio.get_running_loop(), asyncio.Queue(), threading.Event()

        level = Leveler(GAIN[voice])

        def put(audio):
            pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()
            loop.call_soon_threadsafe(queue.put_nowait, pcm)

        def work():
            try:
                for chunk in self.voice.stream(text, voice, style, seed=SEED[voice], steps=STEPS):
                    if cancel.is_set():
                        return
                    put(level(chunk))
                put(level.flush())
            except Exception as exc:
                loop.call_soon_threadsafe(queue.put_nowait, exc)
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        self.gpu.submit(work)
        try:
            while (item := await queue.get()) is not None:
                if isinstance(item, Exception):
                    raise item
                yield item
        finally:
            cancel.set()

    async def think(self, http: aiohttp.ClientSession, messages: list, limit: int = 200, model: str = None,
                    fmt: str = None, temperature: float = None):
        """Yield the answer as the local model writes it. It runs on the CPU, as the GPU is full."""
        model = model or self.llm
        if model != self.loaded:  # RAM is tight: unload the other model first
            try:
                await (await http.post(f"{OLLAMA}/api/generate", json={"model": self.loaded, "keep_alive": 0})).read()
            except aiohttp.ClientError:
                pass
            self.loaded = model
        body = {"model": model, "messages": messages, "stream": True, "think": False, "keep_alive": self.keep_alive,
                "options": {"num_gpu": 0, "num_ctx": 4096, "num_thread": 6, "num_predict": limit}}
        if temperature is not None:  # 0 for answers that must not vary, like where a button is
            body["options"]["temperature"] = temperature
        if fmt:
            body["format"] = fmt  # "json": the answer is always valid JSON
        async with http.post(f"{OLLAMA}/api/chat", json=body) as res:
            if res.status != 200:
                raise RuntimeError(f"Ollama said: {(await res.text())[:200]}")
            async for line in res.content:
                data = json.loads(line)
                if "error" in data:
                    raise RuntimeError(f"Ollama said: {data['error']}")
                yield data["message"]["content"]


class Call:
    name = "Caramel"

    def __init__(self, ws: web.WebSocketResponse, models: Models, http: aiohttp.ClientSession, vad):
        self.ws, self.models, self.http, self.vad = ws, models, http, vad
        self.messages = []
        self.reply = self.ready = None  # the tasks that are answering, and warming up the local model
        self.reply_id = 0
        self.sounding = False  # the caller is hearing the agent, or is about to
        self.sentences = {}  # sentence id -> (reply id, text)
        self.recent = deque(maxlen=PRE_ROLL)
        self.turn = None  # microphone frames of the current turn
        self.unheard = []  # finished turns that aren't transcribed yet
        self.loud = self.quiet = 0
        self.last_who = None

    async def send(self, kind: str, **data):
        if not self.ws.closed:
            await self.ws.send_json({"type": kind, **data})

    async def start(self, agent: dict):
        self.voice = agent["voice"] if agent.get("voice") in VOICES else VOICES[0]
        self.tone = agent["tone"] if agent.get("tone") in STYLES else "normal"
        now = datetime.now().strftime("%A, %B %d, %Y, %I:%M %p")
        self.messages = [{"role": "system", "content":
                          f"{RULES}{str(agent.get('instructions', ''))[:3000]}\n\nThe call started on {now}."}]
        self.vad.reset()
        self.answer(greeting=str(agent.get("greeting") or "Hey, it's Caramel. What's up?")[:300])

    # Listening ---------------------------------------------------------------

    async def hear(self, frame: bytes):
        if len(frame) != FRAME * 2:
            return
        audio = np.frombuffer(frame, "<i2").astype(np.float32) / 32768
        p = self.vad(audio)

        if self.turn is None:
            self.recent.append(audio)
            self.loud = self.loud + 1 if p > (0.7 if self.sounding else 0.5) else 0
            if self.loud >= (INTERRUPT_FRAMES if self.sounding else START_FRAMES):
                self.turn, self.loud, self.quiet = list(self.recent), 0, 0
                self.recent.clear()
                await self.stop_reply()
                await self.send("state", state="hearing")
            return

        self.turn.append(audio)
        self.quiet = self.quiet + 1 if p < 0.35 else 0
        if self.quiet >= END_FRAMES or len(self.turn) >= MAX_TURN_FRAMES:
            # If you paused and carried on, the first part may still be waiting here.
            self.unheard, self.turn = self.unheard + self.turn, None
            self.answer(audio=np.concatenate(self.unheard))

    # Answering ---------------------------------------------------------------

    def answer(self, **kwargs):
        self.reply_id += 1
        self.reply = asyncio.create_task(self._answer(self.reply_id, time.perf_counter(), **kwargs))

    async def stop_reply(self):
        if self.reply and not self.reply.done():
            self.reply.cancel()
            await asyncio.gather(self.reply, return_exceptions=True)
        if self.sounding:
            self.sounding = False
            await self.send("stop")
            self.get_ready()

    async def _answer(self, rid: int, t0: float, audio=None, greeting=None):
        try:
            if audio is not None:
                await self.send("state", state="thinking")
                text = await self.models.transcribe(audio)
                heard = time.perf_counter() - t0
                self.unheard = []
                if re.search(r"\w", text):
                    if self.messages[-1]["role"] == "user":  # you carried on before the agent answered
                        self.messages[-1]["content"] += " " + text
                    else:
                        self.messages.append({"role": "user", "content": text})
                    await self.send("user", text=text)
                elif self.messages[-1]["role"] != "user":
                    await self.send("state", state="listening")  # just a noise
                    return
            first = await self._say(rid, self._once(greeting) if greeting else self._write())
            if audio is not None and first:
                print(f"answered in {first - t0:.2f}s (understanding you took {heard:.2f}s)", flush=True)
            if greeting:
                self.get_ready()
            if not first:
                await self.send("state", state="listening")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"Error: {exc!r}", flush=True)
            offline = isinstance(exc, aiohttp.ClientConnectionError)
            await self.send("error", text="Ollama isn't running. Start it, then say that again." if offline else str(exc))
            await self.send("state", state="listening")

    async def _once(self, text: str):
        yield text

    def get_ready(self):
        """Let the local model read the call so far while you are talking, so it only has your new words left."""
        async def read():
            try:
                async for _ in self.models.think(self.http, messages, limit=1):
                    pass
            except Exception:
                pass  # if Ollama is down, the answer itself reports it

        if self.messages[-1]["role"] != "user":
            messages = self.messages + [{"role": "user", "content": "Hi"}]
            self.ready = asyncio.create_task(read())

    async def _write(self):
        # Drop old turns in blocks: each drop makes the model read the whole call again, which is slow on a CPU.
        if len(self.messages) > 25:
            cut = next(i for i in range(13, len(self.messages)) if self.messages[i]["role"] == "user")
            self.messages[1:cut] = []
        buffer, opening = "", True
        async for piece in self.models.think(self.http, self.messages):
            buffer += piece.replace("\u2014", ", ")
            while True:
                sentence, buffer = take_sentence(buffer, opening)
                if not sentence:
                    break
                opening = False
                yield sentence
        if buffer.strip():
            yield buffer

    async def _say(self, rid: int, sentences):
        """Speak sentences as they are written: the next one is being written while this one is spoken."""
        queue = asyncio.Queue(maxsize=8)
        first = None

        async def write():
            try:
                async for s in sentences:
                    await queue.put(s)
                await queue.put(None)
            except Exception as exc:
                await queue.put(exc)

        writer = asyncio.create_task(write())
        try:
            while (item := await queue.get()) is not None:
                if isinstance(item, Exception):
                    raise item
                if isinstance(item, str):
                    item = {"text": item, "voice": self.voice, "tone": self.tone, "who": self.name}
                item["text"] = text = speakable(item["text"])
                if not re.search(r"\w", text):
                    continue
                sid = len(self.sentences)
                self.sentences[sid] = (rid, item)
                await self.send("say", id=sid, text=text, who=item["who"])
                if self.last_who and item["who"] != self.last_who:  # a breath between speakers
                    pause = bytes(2 * SAMPLE_RATE * 3 // 10)
                    self.record(sid, pause)
                    await self.ws.send_bytes(pause)
                self.last_who = item["who"]
                async for pcm in self.models.speak(text, item["voice"], item["tone"]):
                    first = first or time.perf_counter()
                    self.sounding = True
                    self.record(sid, pcm)
                    await self.ws.send_bytes(pcm)
        finally:
            writer.cancel()
            await asyncio.gather(writer, return_exceptions=True)
            if first:
                await self.send("end", reply=rid)
        return first

    # The page reports what actually came out of the speakers, so an interrupted
    # agent only remembers the sentences you heard.

    def record(self, sid: int, pcm: bytes):
        pass  # a podcast keeps its audio

    def spoken(self, sid: int):
        if sid not in self.sentences:
            return
        rid, text = self.sentences[sid][0], self.sentences[sid][1]["text"]
        last = self.messages[-1]
        if last["role"] == "assistant" and last.get("_reply") == rid:
            last["content"] += " " + text
        elif rid == self.reply_id:
            self.messages.append({"role": "assistant", "content": text, "_reply": rid})

    async def finished(self, rid: int):
        if rid == self.reply_id and self.sounding:
            self.sounding = False
            await self.send("state", state="listening")
            self.get_ready()


async def call(request: web.Request) -> web.WebSocketResponse:
    app = request.app
    # Other websites must not be able to use the microphone link or the model.
    if request.host not in app["hosts"] or request.headers.get("Origin") not in {f"http://{h}" for h in app["hosts"]}:
        raise web.HTTPForbidden(text="Use the local page.")
    ws = web.WebSocketResponse(max_msg_size=64 * 1024)
    await ws.prepare(request)
    if app["line"]["busy"]:
        await ws.send_json({"type": "busy"})
        await ws.close()
        return ws
    app["line"]["busy"] = True
    line = None
    try:
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.BINARY and line and line.messages:
                await line.hear(msg.data)
            elif msg.type == aiohttp.WSMsgType.TEXT:
                data = json.loads(msg.data)
                if data["type"] == "start" and not line:
                    parts = (ws, app["models"], app["http"], app["vad"])
                    if "podcast" in data:
                        line = app["podcast"](*parts, sources=app["sources"], model=app["podcast_model"])
                        await line.start(data["podcast"])
                    else:
                        line = Call(*parts)
                        await line.start(data["agent"])
                elif not line:
                    continue
                elif data["type"] == "ask" and hasattr(line, "ask"):
                    await line.ask(str(data.get("text", ""))[:1000])
                elif data["type"] == "spoken":
                    line.spoken(data["id"])
                elif data["type"] == "gap":
                    print("The sound ran dry in the middle of a sentence. The computer is too busy.", flush=True)
                elif data["type"] == "finished":
                    await line.finished(data["reply"])
    finally:
        app["line"]["busy"] = False
        if line:
            for task in (line.reply, line.ready):
                if task:
                    task.cancel()
            if hasattr(line, "save"):
                line.save()
    return ws


async def warm(request: web.Request) -> web.Response:
    """Load the model for the mode you picked while you are still typing, not after you press start."""
    app = request.app
    if request.headers.get("Origin") not in {f"http://{h}" for h in app["hosts"]}:
        raise web.HTTPForbidden(text="Use the local page.")
    model = app["podcast_model"] if (await request.json()).get("mode") == "podcast" else app["models"].llm
    if not app["line"]["busy"] and model != app["models"].loaded:
        async def load():
            try:
                async for _ in app["models"].think(app["http"], [{"role": "user", "content": "Hi"}], limit=1, model=model):
                    pass
            except Exception:
                pass  # starting will report it
        asyncio.ensure_future(load())
    return web.json_response({"model": model})


async def page(request: web.Request) -> web.Response:
    return web.Response(text=(ROOT / "call.html").read_text(encoding="utf-8"), content_type="text/html",
                        headers={"X-Frame-Options": "DENY", "Cache-Control": "no-store"})


async def agents(request: web.Request) -> web.Response:
    return web.json_response(load_agents(), headers={"Cache-Control": "no-store"})


async def connections(app: web.Application):
    # Windows' own address lookup: the aiodns one that aiohttp picks when installed can't reach DNS on Windows.
    connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())
    async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=None, sock_read=120)) as http:
        app["http"] = http
        try:  # load the local model now instead of during the first call
            if app["preload"]:
                async for _ in app["models"].think(http, [{"role": "user", "content": "Hi"}], limit=1):
                    pass
        except Exception as exc:
            print(f"The local model didn't answer ({exc}). Check that Ollama is running and has "
                  f"{app['models'].llm!r}.", flush=True)
        print(f"Ready. Open http://127.0.0.1:{app['port']}", flush=True)
        yield
        try:  # give the local model's memory back
            await http.post(f"{OLLAMA}/api/generate", json={"model": app["models"].loaded, "keep_alive": 0})
        except aiohttp.ClientError:
            pass


def raise_priority():
    """The voice must not wait for the local model, or the sound breaks up."""
    if sys.platform == "win32":
        kernel = ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetPriorityClass(ctypes.c_void_p(kernel.GetCurrentProcess()), 0x8000)  # above normal


def make_app(models: Models, port: int, podcast_model: str, preload: bool = True) -> web.Application:
    """The call and podcast page. The desktop overlay serves it too, with the same models."""
    from podcast import Podcast, add_source
    app = web.Application()
    app["models"] = models
    app["vad"] = SpeechDetector()
    app["line"] = {"busy": False}  # one GPU, so one call at a time
    app["podcast"], app["podcast_model"], app["sources"] = Podcast, podcast_model, {}
    app["port"], app["preload"] = port, preload
    app["hosts"] = {f"127.0.0.1:{port}", f"localhost:{port}"}
    app.cleanup_ctx.append(connections)
    app.add_routes([web.get("/", page), web.get("/agents", agents), web.get("/call", call),
                    web.post("/source", add_source), web.post("/warm", warm)])
    return app


def main():
    parser = argparse.ArgumentParser(description="Call Caramel, a voice agent that runs on this computer.")
    parser.add_argument("--port", type=int, default=7861)
    parser.add_argument("--model", default="qwen3:1.7b",
                        help="Any chat model from `ollama list`. Bigger ones answer better, but slower.")
    parser.add_argument("--podcast-model", default="qwen3:4b-instruct-2507-q4_K_M",
                        help="The model that writes the podcast. Lines can take a few seconds, so quality wins here.")
    args = parser.parse_args()
    load_agents()  # a typo in agents.json should stop us here, not during a call
    raise_priority()
    print("Loading the voice and the ears...", flush=True)
    sys.modules.setdefault("assistant", sys.modules["__main__"])  # so podcast.py shares this module
    app = make_app(Models(args.model), args.port, args.podcast_model)
    web.run_app(app, host="127.0.0.1", port=args.port, print=None)


if __name__ == "__main__":
    main()
