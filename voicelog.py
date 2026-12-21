"""Your last few spoken requests, kept on this computer so Maya's hearing can be tuned to your voice and mic.

Each one is a WAV file in heard/ plus a line in heard/index.jsonl: what Whisper heard, what it became after your
word list, and what Maya took it as. Only the newest KEEP are kept; older ones are deleted. Nothing leaves this
computer, and heard/ is never committed. Turn it off or delete everything from Maya's menu, or by voice.
"""

import json
import shutil
import threading
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
KEEP = 20


class VoiceLog:
    def __init__(self, folder: Path = None, keep: int = KEEP):
        self.folder, self.keep, self.lock = folder or ROOT / "heard", keep, threading.Lock()

    def add(self, audio: np.ndarray, heard: str, fixed: str, understood: str, rate: int = 16000):
        """Keep one request: the sound, and what became of it."""
        with self.lock:
            self.folder.mkdir(exist_ok=True)
            name = time.strftime("%Y-%m-%d %H-%M-%S") + f"-{int(time.time() * 1000) % 1000:03d}.wav"
            pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
            with wave.open(str(self.folder / name), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(rate)
                w.writeframes(pcm.tobytes())
            items = self.items() + [{"file": name, "heard": heard, "fixed": fixed, "understood": understood,
                                     "seconds": round(len(audio) / rate, 1)}]
            for old in items[:-self.keep]:
                (self.folder / old["file"]).unlink(missing_ok=True)
            items = items[-self.keep:]
            tmp = self.folder / "index.tmp"
            tmp.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items), encoding="utf-8")
            tmp.replace(self.folder / "index.jsonl")

    def items(self) -> list:
        try:
            lines = (self.folder / "index.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for line in lines:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if (self.folder / item.get("file", "")).exists():
                out.append(item)
        return out

    def clear(self) -> int:
        """Delete every kept recording. Returns how many there were."""
        with self.lock:
            n = len(self.items())
            shutil.rmtree(self.folder, ignore_errors=True)
            return n
