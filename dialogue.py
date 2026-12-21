"""Turn a script into one recording: python dialogue.py [script.txt] [output name]

Each script line is  voice | tone | text  where voice is f or m. A seed can follow the tone, like  f | happy 42 | text
"""

import subprocess
import sys
from pathlib import Path

from caramel import OUT_DIR, CaramelEngine

VOICE = {"f": "caramel-2-female", "m": "caramel-2-male"}


def main():
    script = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).with_name("first_call.txt"))
    out = OUT_DIR / f"{sys.argv[2] if len(sys.argv) > 2 else script.stem}.wav"
    folder = OUT_DIR / f"{out.stem}_lines"
    lines = [l for l in script.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]

    engine = CaramelEngine()
    clips = []
    for i, line in enumerate(lines, 1):
        voice, tone, text = (part.strip() for part in line.split("|", 2))
        tone, _, seed = tone.partition(" ")
        path, seconds, took = engine.generate(text, voice=VOICE[voice], style=tone, seed=int(seed or 697),
                                              output=folder.resolve() / f"{i:02d}.wav")
        clips.append(path)
        print(f"{i:02d} {seconds:.1f}s audio in {took:.1f}s  {text}", flush=True)

    # A quarter second of air after each line, then join.
    inputs = [arg for clip in clips for arg in ("-i", str(clip))]
    pads = "".join(f"[{i}:a]apad=pad_dur=0.25[a{i}];" for i in range(len(clips)))
    joined = "".join(f"[a{i}]" for i in range(len(clips)))
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", *inputs, "-filter_complex",
                    f"{pads}{joined}concat=n={len(clips)}:v=0:a=1[out]", "-map", "[out]",
                    "-c:a", "pcm_s24le", str(out)], check=True)
    print(f"Saved {out}")


if __name__ == "__main__":
    main()
