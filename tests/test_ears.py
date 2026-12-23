"""Maya's ears: spoken clock times, perfect silence, how sure she is, and Whisper as the backup.

    python tests/test_ears.py            the real model, on made-up sound; nothing is recorded or played
"""
import asyncio
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")
from datetime import datetime  # noqa: E402

import ears  # noqa: E402
import tasks  # noqa: E402

bad = 0


def check(name, got, want):
    global bad
    if got != want:
        bad += 1
        print(f"WRONG {name}: {got!r}, not {want!r}")


# Times as Nano writes them, and what the rest of Maya should get
for said, want in {
    "Remind me at ten thirty to call home.": "Remind me at 10:30 to call home.",
    "We'll connect at ten thirty p.m. tonight.": "We'll connect at 10:30 p.m. tonight.",
    "Remind me tomorrow at six forty-five a.m. to go running.": "Remind me tomorrow at 6:45 a.m. to go running.",
    "At nine o five p.m. on Monday": "At 9:05 p.m. on Monday",
    "Five thirty tomorrow.": "5:30 tomorrow.",
    "Five thirty.": "5:30.",
    "Make it eight fifteen.": "Make it 8:15.",
    "Set an alarm for seven ten": "Set an alarm for 7:10",
    "The meeting is tomorrow eleven thirty": "The meeting is tomorrow 11:30",
    "From nine thirty to eleven fifteen": "From 9:30 to 11:15",
    "My meeting is at half-past four.": "My meeting is at 4:30.",
    "Remind me at a quarter to one to eat": "Remind me at 12:45 to eat",
    "Join the call at quarter past nine": "Join the call at 9:15",
    "Twenty five past six": "6:25",
    # not times
    "Remind me in ten fifteen minutes": "Remind me in ten fifteen minutes",
    "It's for two fifty rupees": "It's for two fifty rupees",
    "Call nine eight seven six five four.": "Call nine eight seven six five four.",
    "Play twenty one pilots": "Play twenty one pilots",
    "Wake me up at seven.": "Wake me up at seven.",
    "Remind me in five minutes to drink water.": "Remind me in five minutes to drink water.",
    "She turned twenty five": "She turned twenty five",
    "At 10:30 we start": "At 10:30 we start",
}.items():
    check(said, ears.clock_times(said), want)

for said, want in {"Yeah, mm-hmm, like open WhatsApp": "Yeah like open WhatsApp", "Mm-hmm.": "Mm-hmm.",
                   "Hmm, open Notepad.": "Open Notepad.", "The hum of the fan": "The hum of the fan"}.items():
    check(said, ears.no_fillers(said), want)

now = datetime(2026, 12, 23, 9, 0)
for said, day, hour, minute in (("remind me at ten thirty to call home", 23, 10, 30),
                                ("remind me at half past four to leave", 23, 16, 30),
                                ("remind me tomorrow at ten thirty a.m. to submit the report", 24, 10, 30),
                                ("remind me at four fifteen p.m. to join the meeting", 23, 16, 15),
                                ("wake me up at quarter to seven tomorrow morning", 24, 6, 45)):
    check(said, tasks.plan_reminder(ears.clock_times(said), now)["due"], datetime(2026, 12, day, hour, minute))

# The model itself
nano, rng = ears.Nano(), np.random.default_rng(1)
for seconds in (0.05, 0.6, 1.5, 3, 8):
    check(f"{seconds} s of perfect silence", nano(np.zeros(int(16000 * seconds), np.float32), True)[0], "")
check("hiss", nano(rng.normal(0, 0.02, 48000).astype(np.float32))[0], "")

# How sure: the same words twice is sure, different words aren't, getting stuck isn't
short, long = np.ones(16000, np.float32), np.ones(16000 * 5, np.float32)


def scripted(*texts):
    texts = list(texts)
    nano._hear = lambda audio: texts.pop(0)


scripted("open the project folder", "open the project folder")
check("same words", nano(long, True), ("open the project folder", 0.0))
scripted("yes i feel very happy on my birthday", "we have a lot of time in the evening")
check("different words", nano(long, True)[1] < -0.8, True)
scripted("we'll meet at the office tomorrow then", "we'll meet at the office tomorrow")
check("one word off", nano(long, True)[1] > -0.8, True)
scripted(None)
check("stuck", nano(long, True), ("", -3.0))
scripted("open notepad")  # listening twice would run out of texts
check("short clips once", nano(short, True), ("open notepad", 0.0))
scripted("a long meeting about the plan")
check("once when nobody asks", nano(long), ("a long meeting about the plan", 0.0))

# Whisper steps in when Nano fails, and for a second listen once it has loaded
from assistant import Heard, Models  # noqa: E402

models = Models.__new__(Models)
models.cpu = models.gpu = ThreadPoolExecutor(1)
models.whisper = models.fetching = None
models._load_whisper = lambda: setattr(models, "whisper", "loaded")
models._transcribe = lambda audio, hint=None: Heard(f"whisper {hint}")
models.nano = lambda audio, check: ("nano", -0.1)


async def backup():
    first = await models.transcribe(short, check=True)
    check("Nano first", (str(first), first.sure), ("nano", -0.1))
    check("hint, Whisper not loaded yet", str(await models.transcribe(short, "Notepad")), "")
    models.fetching.result()
    check("hint, Whisper loaded", str(await models.transcribe(short, "Notepad")), "whisper Notepad")

    def broken(audio, check):
        raise RuntimeError("broken")
    models.nano = broken
    check("Nano broken", str(await models.transcribe(short)), "whisper None")


asyncio.run(backup())
print("All right" if not bad else f"{bad} wrong")
sys.exit(bool(bad))
