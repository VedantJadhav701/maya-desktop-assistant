"""What Maya knows about you, in about_me.md: written by her every night from your day, and yours to edit.

She reads the file as it is, so a line you change or delete is changed or forgotten at once.
"""

import difflib
import json
import re
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FILE = ROOT / "about_me.md"
SECTIONS = {"work": "Work and projects", "people": "People", "habits": "Habits and routine", "interests": "Interests"}

LEARN = """You keep a short profile of the user, from a summary of one day on their laptop.
Reply in JSON only: {"work": [], "people": [], "habits": [], "interests": []}
Each item is one short fact in plain words, like "Works on Maya, a voice assistant, in Antigravity",
"Talks often with Rahul on WhatsApp", "Usually starts work around 10 am", "Follows cricket news".
Only lasting facts that the day clearly shows: what they work on, who they talk to, what they like, their usual
routine. Not one day's details: no times of that day, no file or window names. Nothing private like passwords or
money, and nothing already in the profile. Two or three facts per list at most. Empty lists are fine."""


def header(name: str) -> str:
    return (f"# About {name}\n\nMaya writes this every night from what she saw on your laptop. Change or delete "
            "any line: she reads this file as it is.\n")


def read(path: Path = None) -> dict:
    path = path or FILE  # looked up each time, so it can be pointed elsewhere
    out = {k: [] for k in SECTIONS}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    titles = {v.lower(): k for k, v in SECTIONS.items()}
    current = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = titles.get(line[3:].strip().lower())
        elif current and line.startswith("- "):
            out[current].append(re.sub(r"\s*\(since [^)]*\)$", "", line[2:].strip()))
    return out


def write(profile: dict, name: str, path: Path = None):
    path = path or FILE
    parts = [header(name)]
    for k, title in SECTIONS.items():
        parts.append(f"\n## {title}\n")
        parts += [f"- {f}" for f in profile.get(k, [])]
    path.write_text("\n".join(parts) + "\n", encoding="utf-8")


def facts(path: Path = None, limit: int = 14) -> list:
    p = read(path)
    out = []
    for k in SECTIONS:
        out += p[k][:limit // len(SECTIONS) + 1]
    return out[:limit]


def merge(profile: dict, learned: dict, cap: int = 25) -> list:
    """Add what's new; a fact much like one already there is skipped. Returns what was added."""
    added = []
    for k in SECTIONS:
        have = profile.setdefault(k, [])
        for f in learned.get(k) or []:
            f = str(f).strip(" .-\u2022")
            if len(f) < 6 or len(f) > 160 or re.search(r"\b\d{1,2}:\d{2}\b.*\b\d{1,2}:\d{2}\b|\.(?:py|js|ts|md|txt|html)\b", f):
                continue  # one day's hours, or a file name: not a lasting fact
            if any(difflib.SequenceMatcher(None, f.lower(), h.lower()).ratio() > 0.72 for h in have):
                continue
            have.append(f)
            added.append(f)
        del have[:-cap]  # the newest stay
    return added


async def learn(think, day_summary: str, name: str, path: Path = None) -> list:
    """Learn from one day. think(messages, limit, fmt) yields the model's answer."""
    profile = read(path)
    known = "\n".join(f"- {f}" for k in SECTIONS for f in profile[k])[:1500]
    messages = [{"role": "system", "content": LEARN},
                {"role": "user", "content": f"Profile so far:\n{known or '(empty)'}\n\nThe day:\n{day_summary[:3500]}"}]
    out = "".join([p async for p in think(messages, 400, "json")])
    try:
        learned = json.loads(out)
    except ValueError:
        m = re.search(r"\{.*\}", out, re.S)
        learned = json.loads(m[0]) if m else {}
    added = merge(profile, learned if isinstance(learned, dict) else {})
    write(profile, name, path)
    return added


def forget(text: str, name: str, path: Path = None) -> list:
    """Remove the lines that best match what you said, and save. Returns them."""
    profile = read(path)
    def stems(s):
        return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]+", s.lower())}
    said = stems(text) - {"that", "i", "my", "me", "the", "a", "about", "forget", "you", "anything", "everything"}
    if not said:
        return []
    scored = [(len(said & stems(f)), k, f) for k in SECTIONS for f in profile[k]]
    best = max((s for s, _, _ in scored), default=0)
    if best < max(1, min(2, len(said))):
        return []
    gone = [(k, f) for s, k, f in scored if s == best]
    for k, f in gone:
        profile[k].remove(f)
    write(profile, name, path)
    return [f for _, f in gone]
