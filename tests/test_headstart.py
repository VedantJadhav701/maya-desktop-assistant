"""Opening an app while you're still talking, with a pretend microphone, Whisper and apps. Nothing real is opened.

    python tests/test_headstart.py
"""
import asyncio
import contextlib
import io
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import lessons  # noqa: E402
import overlay  # noqa: E402
import tasks  # noqa: E402

APPS = {"notepad": ("app", "Notepad", "np"), "whatsapp": ("app", "WhatsApp", "wa"), "youtube": ("site", "YouTube", "yt"),
        "note book": ("app", "Notepad", "np")}  # the last one is a guess at a sound-alike
WORD = 10  # microphone frames per word, about 0.3 s
bad = 0


class Mic:
    def __init__(self):
        self.frames = asyncio.Queue()

    def drain(self):
        pass


class Vad:
    def reset(self):
        pass

    def __call__(self, x):
        return float(x[0] > 0)


class Ears:
    """Hears one more word for every WORD frames of voice."""
    def __init__(self, words):
        self.words = words

    async def transcribe(self, audio, check=False):
        voiced = int((audio.reshape(-1, 512)[:, 0] > 0).sum())
        await asyncio.sleep(0)
        return overlay.__dict__.get("Heard", str)(" ".join(self.words[:max(1, voiced // WORD)]))


def talk(name, line, early, launched, taught=None, busy=False):
    """Say line: early is what's open before you finish; launched is everything opened once she's done."""
    global bad
    log, got = io.StringIO(), {}

    async def go(folder):
        m = overlay.Brain(None, lambda *a, **k: None)
        opened = []

        class Apps:
            find = staticmethod(lambda said: APPS.get(said))
            launch = staticmethod(lambda kind, target: opened.append(target))
        m.tasks, m.lessons, m.apps = tasks, lessons.Lessons(Path(folder) / "l.json"), Apps
        m.words = type("W", (), {"fix": staticmethod(lambda t: (t, []))})
        m.computer = type("C", (), {"foreground": staticmethod(lambda: 1), "title": staticmethod(lambda h: "x")})
        m.loop, m.mic, m.vad, m.models = asyncio.get_running_loop(), Mic(), Vad(), Ears(line.split())
        m.set = lambda *a: None
        if taught:
            m.lessons.learn(*taught, "taught", True)
        if busy:
            m.pending = {"task": "x"}

        async def yes(*a, **k):
            return True

        async def quiet(*a, **k):
            return ""

        async def none(*a, **k):
            return []
        m.opened, m.speak, m.done, m.chat, m.act, m.route = yes, quiet, quiet, quiet, quiet, none
        m.wa_send = m.youtube = m.web_answer = m.files = quiet
        real, tasks.Apps.launch = tasks.Apps.launch, Apps.launch
        try:
            async def speak_up():
                for v in [1.0] * (WORD * len(line.split())) + [0.0] * 30:
                    m.mic.frames.put_nowait(np.full(512, v, dtype=np.float32))
                    if v == 0.0 and "early" not in got:
                        got["early"] = list(opened)
                    for _ in range(4):
                        await asyncio.sleep(0.001)
            talking = asyncio.ensure_future(speak_up())
            audio, text = await m.listen(5)
            await talking
            await m.handle_turn(text or line)
        finally:
            tasks.Apps.launch = real
        got["all"] = opened
    with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(log):
        asyncio.run(go(folder))
    if got != {"early": early, "all": launched}:
        bad += 1
        print(f"FAIL {name}: {got}, wanted early {early}, all {launched}\n{log.getvalue()[-900:]}")


talk("opens at the and, and only once", "open notepad and type hello from the meeting room", ["np"], ["np"])
talk("politely", "can you open notepad and then type hello from here", ["np"], ["np"])
talk("before a message", "open whatsapp and message Sam that I will be late", ["wa"], ["wa"])
talk("one step waits for the end", "open notepad", [], ["np"])
talk("websites wait: the video opens the page itself", "open youtube and play some lofi music for me", [], [])
talk("a guess at a name waits", "open note book and what is the time over there", [], [])
APPS["not bad"] = APPS["notepad"]
talk("Notepad, as Whisper writes it", "open not bad and type hello from the meeting room", ["np"], ["np"])
talk("don't", "don't open notepad and tell me a story instead please", [], [])
talk("teaching isn't doing", "when I say work mode open notepad and be quiet", [], [])
talk("your own lesson decides", "open notepad and type hello from the meeting room", [], ["np"],
     taught=("open sesame", "open whatsapp"))
talk("not while she waits for an answer", "open notepad and type hello from the meeting room", [], ["np"], busy=True)

print("head start: all right" if not bad else f"head start: {bad} wrong")
sys.exit(1 if bad else 0)
