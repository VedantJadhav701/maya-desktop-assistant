"""Maya's ears: Cohere Transcribe 2 Nano, on the processor, through transcribe.cpp.

About 0.25 s for a command on a laptop CPU, so the graphics card is left for her voice. What it needs help with:
- In perfect silence (a muted microphone, a gap in what the speakers play) it makes up a sentence. In real silence,
  which always has a little noise, it writes nothing. So every clip gets noise far too quiet to hear.
- It writes "ten thirty" where the rest of Maya expects "10:30".
- It can't say how sure it is, and writes neat sentences from a crowd or a film. Clear speech gives the same words
  when it's played a little faster and guesses don't, so a second listen tells them apart.
"""

import difflib
import re
from pathlib import Path

import numpy as np

REPO, FILE = "handy-computer/cohere-transcribe-2.0-nano-gguf", "cohere-transcribe-2.0-nano-Q8_0.gguf"
MODELS = Path(__file__).resolve().parent / "models"
RATE = 16000
HISS = 1e-5  # the noise added to every clip: 100 dB below full volume
CHECK_SECONDS = 4  # shorter clips aren't checked: the overlay only asks how sure it is from here on
AGREE = 0.7  # tested: clear speech 0.94 and up, five or more people talking at once 0.63 and below

HOURS = {w: i for i, w in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)}
TEENS = {w: i for i, w in enumerate("ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen "
                                    "nineteen".split(), 10)}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50}
_HOUR = "(" + "|".join(HOURS) + ")"
_ONES = "(?:" + "|".join(list(HOURS)[:9]) + ")"
_MINUTE = rf"((?:oh|o)[ -]{_ONES}|(?:{'|'.join(TENS)})(?:[ -]{_ONES})?|{'|'.join(TEENS)})"
_DAYS = "today|tonight|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday"
_AFTER = rf"\s*[ap]\.?\s?m\b|,? (?:{_DAYS}|(?:in the )?(?:morning|afternoon|evening|night)|on (?:{_DAYS}))\b"
_BEFORE = rf"(?:at|by|till|until|around|before|after|from|to|for|since|{_DAYS}),? "
# "for two fifty rupees" and "in ten fifteen minutes" aren't times
_AMOUNT = (r"(?! (?:rupees?|rs|dollars?|bucks|percent|degrees?|people|times|hundred|thousand|lakhs?|crores?|"
           r"seconds?|minutes?|mins?|hours?|days?|weeks?|months?|years?|kilometers?|km|kilos?|kg|grams?)\b)")
SPOKEN_TIME = re.compile(rf"\b({_BEFORE})?{_HOUR}[ -]{_MINUTE}\b{_AMOUNT}({_AFTER})?", re.I)
ONLY_TIME = re.compile(rf"\W*(?:(?:make it|say|maybe|um|uh)\W+)?{_HOUR}[ -]{_MINUTE}\W*", re.I)
PAST = re.compile(rf"\b(?:a )?(half|quarter|five|ten|twenty|twenty[ -]five)[ -](?:minutes )?past {_HOUR}\b", re.I)
QUARTER_TO = re.compile(rf"\b(?:a )?quarter to {_HOUR}\b", re.I)


def _minute(words: str) -> int:
    first, *rest = re.split(r"[ -]", words.lower())
    if first in TEENS:
        return TEENS[first]
    return TENS.get(first, 0) + (HOURS[rest[0]] if rest else 0)


FILLER = re.compile(r",?\s*\b(?:mm+[ -]?hmm*|mhm+|uh[ -]?huh|hmm+|mm+)\b[,.]?", re.I)


def no_fillers(text: str) -> str:
    """Without "mm-hmm", which even the clean transcript keeps, unless that's all you said."""
    if not FILLER.search(text):
        return text
    left = re.sub(r"\s+", " ", FILLER.sub(" ", text)).strip(" ,")
    return left[:1].upper() + left[1:] if re.search(r"\w", left) else text


def clock_times(text: str) -> str:
    """"at ten thirty" -> "at 10:30", "half past four" -> "4:30". Other numbers stay as they are."""
    def time(m):
        if not (m[1] or m[4]):
            return m[0]
        return f"{m[1] or ''}{HOURS[m[2].lower()]}:{_minute(m[3]):02d}{m[4] or ''}"

    if m := ONLY_TIME.fullmatch(text):  # the answer to "When?"
        return f"{text[:m.start(1)]}{HOURS[m[1].lower()]}:{_minute(m[2]):02d}{text[m.end(2):]}"
    past = {"half": 30, "quarter": 15}
    text = PAST.sub(lambda m: f"{HOURS[m[2].lower()]}:"
                              f"{past.get(m[1].lower()) or {'five': 5, 'ten': 10}.get(m[1].lower()) or _minute(m[1]):02d}",
                    text)
    text = QUARTER_TO.sub(lambda m: f"{(HOURS[m[1].lower()] - 2) % 12 + 1}:45", text)
    return SPOKEN_TIME.sub(time, text)


def alike(a: str, b: str) -> float:
    """How much of two transcripts is the same words, 0 to 1."""
    a, b = (re.findall(r"[a-z0-9']+", t.lower()) for t in (a, b))
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() if a or b else 1.0


class Nano:
    def __init__(self, threads: int = 4):
        import transcribe_cpp
        transcribe_cpp.set_log_callback(lambda *a: None)
        self.stuck = transcribe_cpp.OutputTruncated
        path = MODELS / FILE
        if not path.exists():
            from huggingface_hub import hf_hub_download
            print("Downloading the speech-to-text model, about 530 MB, once...", flush=True)
            path = hf_hub_download(REPO, FILE, local_dir=MODELS)
        self.session = transcribe_cpp.Model(str(path), backend="cpu").session(n_threads=threads)
        self.noise = np.random.default_rng(0)

    def _hear(self, audio: np.ndarray):
        """The words, or None when it got stuck repeating itself, which it does on noise and crowds."""
        audio = np.asarray(audio, dtype=np.float32)
        audio = np.ascontiguousarray(audio + self.noise.normal(0, HISS, len(audio)).astype(np.float32))
        try:
            return self.session.run(audio, language="en", timestamps="none", transcript_style="clean").text.strip()
        except self.stuck:
            return None

    def __call__(self, audio: np.ndarray, check: bool = False) -> tuple:
        """(words, how sure). Sure is on Whisper's scale: 0 is certain, below -0.8 is mostly guessing."""
        if len(audio) < RATE // 10:
            return "", 0.0
        text = self._hear(audio)
        if text is None:
            return "", -3.0
        sure = 0.0
        if check and text and len(audio) >= CHECK_SECONDS * RATE:
            from scipy.signal import resample_poly
            again = self._hear(resample_poly(audio, 15, 16))
            sure = 0.0 - 0.8 * (1 - alike(text, again or "")) / (1 - AGREE)
        return clock_times(no_fillers(text)), sure
