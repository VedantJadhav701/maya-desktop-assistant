"""Watch mode: Maya notices what you work on, so she can find it again, remind you, and suggest things.

What she keeps is text: the window's title, and the words on it, read by Windows' own text recognition
(WhatsApp is read through accessibility). Pictures aren't kept. Everything stays in seen/ on this computer.
She doesn't look at private things: password boxes and managers, banking and payment pages, private
browser windows, and any app or site you tell her not to watch. Passwords, keys and card numbers are
blanked out of anything she keeps.
"""

import base64
import json
import math
import os
import re
import threading
import time
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
SEEN = ROOT / "seen"

PRIVATE = re.compile(
    r"incognito|inprivate|private browsing|1password|bitwarden|keepass|lastpass|dashlane|nordpass|proton pass|"
    r"credential manager|windows security|\bpassword\b|\bpasscode\b|\bsign[ -]?in\b|\blog[ -]?in\b|\botp\b|\bcvv\b|"
    r"net ?banking|\bbank\b|\bbanking\b|hdfc|icici|onlinesbi|\bsbi\b|axis bank|kotak|yes bank|\bpnb\b|idfc|"
    r"paytm|phonepe|google pay|\bgpay\b|bhim|\bupi\b|razorpay|paypal|\bstripe\b|checkout|payment|credit card|"
    r"debit card|demat|zerodha|groww|upstox|angel one", re.I)
PRIVATE_EXE = {"keepass.exe", "keepassxc.exe", "1password.exe", "bitwarden.exe", "lastpass.exe", "dashlane.exe",
               "credentialuibroker.exe", "consent.exe", "lockapp.exe", "logonui.exe"}
SECRETS = [
    (re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{16,}"), "[key]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat|glpat|xox[abpr])[-_][A-Za-z0-9_\-]{16,}"), "[key]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[key]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), "[key]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"), "[token]"),
    (re.compile(r"\b(?:\d[ \-]?){13,19}\b"), "[number]"),  # card and account numbers
    (re.compile(r"(?i)\b(?:otp|one[- ]time password|verification code|passcode|pin)\b[^\n]{0,40}?\b\d{4,8}\b"), "[code]"),
    (re.compile(r"(?i)\b(?:password|passwd|pwd|secret|api[_ ]?key|token)\b\s*[:=]\s*\S+"), "[secret]"),
    (re.compile(r"\b[A-Za-z0-9_\-+/]{40,}={0,2}"), "[token]"),
]
IDE = re.compile(r"antigravity|vs ?code|visual studio|cursor|windsurf|pycharm|intellij|webstorm|android studio|"
                 r"terminal|powershell|command prompt|cmd\.exe|jupyter|spyder|sublime|notepad\+\+|zed", re.I)
ERROR = re.compile(r"Traceback \(most recent call last\)|^\s*\w*(?:Error|Exception)\b[:\s].{3,}|\berror(?:\[E\d+\]| TS\d+)?:"
                   r"|npm ERR!|\bFAILED\b|fatal: .{5,}|Segmentation fault|Cannot find module|command not found|"
                   r"is not recognized as (?:an internal|the name)", re.I | re.M)
WORD = re.compile(r"[a-z][a-z0-9+#.\-]{2,}")
STOP = set("""the and for that this with you your are was were have has had from not but all can will just they
them their there what when where which who why how about into than then also our out its it's i'm you're don't
can't won't one two get got make made like more most some such only other new use used using via per page tab
window chrome brave edge google search home menu file edit view help settings sign close open http https www com
org net html today yesterday maya""".split())


def redact(text: str) -> str:
    for pattern, put in SECRETS:
        text = pattern.sub(put, text)
    return text


def private(exe: str, title: str, site: str = "") -> str:
    """Why this window shouldn't be watched, or ""."""
    if exe in PRIVATE_EXE:
        return "a password app"
    if m := PRIVATE.search(f"{title} {site}"):
        return m[0].lower()
    return ""


def password_box() -> bool:
    """True while the cursor is in a password box. Run on computer.ui's thread."""
    import uiautomation as auto
    try:
        c = auto.GetFocusedControl()
        return bool(c and c.IsPassword)
    except Exception:
        return False


def words(text: str) -> list:
    return [w.strip(".-") for w in WORD.findall(text.lower()) if w.strip(".-") not in STOP]


# ---- Settings: on or off, paused, apps you don't want watched ------------------------------------

class Settings:
    def __init__(self, path: Path = ROOT / "watch.json"):
        self.path, self.lock = path, threading.Lock()
        try:
            self.data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}
        self.data.setdefault("on", True)
        self.data.setdefault("suggest", True)
        self.data.setdefault("paused_until", 0)
        self.data.setdefault("skip", [])  # apps and sites you said not to watch
        self.data.setdefault("profile_day", "")
        self.data.setdefault("keep_voice", False)  # keep your last 20 spoken requests, to tune hearing: voicelog.py

    def save(self):
        with self.lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)

    def __getitem__(self, k):
        return self.data[k]

    def __setitem__(self, k, v):
        self.data[k] = v
        self.save()

    def watching(self) -> bool:
        return self.data["on"] and time.time() >= self.data["paused_until"]

    def skipped(self, app: str, site: str, title: str) -> str:
        hay = f"{app} {site} {title}".lower()
        return next((s for s in self.data["skip"] if re.search(r"\b" + re.escape(s) + r"\b", hay)), "")


# ---- What you saw: glimpses of windows, one file per day ------------------------------------------

class Glimpses:
    """{"t", "app", "site", "title", "url", "text"} per line in seen/<day>.jsonl. A window seen again
    only adds the lines that are new on it."""

    def __init__(self, folder: Path = SEEN):
        self.folder, self.lock = folder, threading.Lock()
        folder.mkdir(exist_ok=True)
        self.last = {}  # (app, title) -> set of lines already kept
        self.vectors = {}  # day -> {line number: vector}

    def path(self, day: date, kind: str = "jsonl") -> Path:
        return self.folder / f"{day.isoformat()}.{kind}"

    def add(self, app: str, site: str, title: str, text: str, url: str = "", now: float = None) -> dict:
        now = now or time.time()
        lines = [l.strip() for l in redact(text).splitlines() if len(l.strip()) > 2]
        key = (app, title)
        seen = self.last.get(key, set())
        new = [l for l in lines if l not in seen]
        self.last[key] = set(lines)
        if len(self.last) > 400:
            self.last = dict(list(self.last.items())[-200:])
        body = "\n".join(new)[:4000]
        if len(body) < 30 and seen:
            return None  # nothing new on a window already kept
        g = {"t": round(now), "app": app, "site": site, "title": redact(title)[:200], "url": url[:300], "text": body}
        with self.lock, open(self.path(date.fromtimestamp(now)), "a", encoding="utf-8") as f:
            f.write(json.dumps(g, ensure_ascii=False) + "\n")
        return g

    def day(self, day: date) -> list:
        try:
            with open(self.path(day), encoding="utf-8") as f:
                return [json.loads(l) for l in f if l.strip()]
        except (OSError, ValueError):
            return []

    def days(self, first: date, last: date) -> list:
        out, d = [], first
        while d <= last:
            out += [(d, i, g) for i, g in enumerate(self.day(d))]
            d += timedelta(days=1)
        return out

    # Meaning search: nomic-embed-text vectors, made in the background a few at a time

    def _load_vectors(self, day: date) -> dict:
        if day not in self.vectors:
            vecs = {}
            try:
                with open(self.path(day, "vec"), encoding="utf-8") as f:
                    for l in f:
                        i, v = l.split(" ", 1)
                        vecs[int(i)] = np.frombuffer(base64.b64decode(v), dtype=np.float16).astype(np.float32)
            except (OSError, ValueError):
                pass
            self.vectors[day] = vecs
        return self.vectors[day]

    def unembedded(self, day: date, limit: int = 32) -> list:
        have = self._load_vectors(day)
        return [(i, g) for i, g in enumerate(self.day(day)) if i not in have][:limit]

    def keep_vectors(self, day: date, pairs: list):
        have = self._load_vectors(day)
        with self.lock, open(self.path(day, "vec"), "a", encoding="utf-8") as f:
            for i, v in pairs:
                v = np.asarray(v, dtype=np.float32)
                v = v / (np.linalg.norm(v) or 1)
                have[i] = v
                f.write(f"{i} {base64.b64encode(v.astype(np.float16).tobytes()).decode()}\n")

    def search(self, query: str, first: date, last: date, qvec=None, app: str = "", limit: int = 5) -> list:
        """The glimpses that best match: by shared words, by meaning when vectors exist, newer first on ties."""
        items = self.days(first, last)
        if app:
            items = [x for x in items if app.lower() in f"{x[2]['app']} {x[2]['site']}".lower()]
        if not items:
            return []
        q = set(words(query))
        docs = [Counter(words(f"{g['title']} {g['title']} {g['site']} {g['text']}")) for _, _, g in items]
        df = Counter(w for d in docs for w in set(d))
        n, now = len(docs), time.time()
        scored = []
        for (day, i, g), d in zip(items, docs):
            kw = sum((1 + math.log(d[w])) * math.log(1 + n / df[w]) for w in q if d[w])
            sem = 0.0
            if qvec is not None and (v := self._load_vectors(day).get(i)) is not None:
                sem = float(np.dot(qvec, v))
            score = kw / (1 + len(q)) + 3 * max(0.0, sem - 0.45) - (now - g["t"]) / 86400 * 0.02
            if kw or sem > 0.6:
                scored.append((score, g))
        scored.sort(key=lambda x: -x[0])
        out, titles = [], set()
        for s, g in scored:  # one per window title
            if g["title"] in titles:
                continue
            titles.add(g["title"])
            out.append(g)
            if len(out) >= limit:
                break
        return out

    def at(self, moment: datetime, minutes: int = 20) -> list:
        """What was on screen around a time."""
        lo, hi = moment.timestamp() - minutes * 60, moment.timestamp() + minutes * 60
        return [g for g in self.day(moment.date()) if lo <= g["t"] <= hi]


async def embed(http, texts: list, kind: str = "search_document") -> list:
    """Vectors from nomic-embed-text in Ollama, on the CPU; it frees its memory a minute later."""
    body = {"model": "nomic-embed-text", "input": [f"{kind}: {t[:1500]}" for t in texts], "keep_alive": "1m",
            "options": {"num_gpu": 0, "num_thread": 4}}
    async with http.post("http://127.0.0.1:11434/api/embed", json=body) as res:
        data = await res.json()
    if "embeddings" not in data:
        raise RuntimeError(str(data)[:200])
    return data["embeddings"]


def snippet(g: dict, query: str = "", size: int = 260) -> str:
    """The part of a glimpse that matches, short enough to give the model."""
    text = g["text"]
    q = set(words(query))
    lines = text.splitlines()
    best = max(range(len(lines)), key=lambda i: len(q & set(words(lines[i]))), default=0) if lines else 0
    part = " ".join(lines[max(0, best - 1):best + 4])
    return part[:size]


# ---- Suggestions ------------------------------------------------------------------------------

def error_in(app: str, title: str, text: str) -> str:
    """The error line on an editor or terminal window, or ""."""
    if not IDE.search(f"{app} {title}"):
        return ""
    lines = [l for l in text.splitlines() if ERROR.search(l)]
    if not lines:
        return ""
    named = [l for l in lines if re.search(r"\w+(?:Error|Exception)\b", l)]
    return (named[-1] if named else lines[-1]).strip()[:160]


def task_match(tasks: list, title: str, text: str) -> dict:
    """The open task this window looks like work on: most of its words are on the window."""
    have = set(words(f"{title} {text[:2000]}"))
    best = None
    for item in tasks:
        want = [w for w in words(item["text"]) if len(w) >= 4]
        if not want:
            continue
        hit = sum(w in have for w in want)
        if hit >= 2 and hit / len(want) >= 0.6 or (len(want) == 1 and hit == 1 and len(want[0]) >= 6):
            if best is None or hit > best[0]:
                best = (hit, item)
    return best[1] if best else None


def is_fullscreen(hwnd) -> bool:
    import win32api
    import win32gui
    try:
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        ml, mt, mr, mb = win32api.GetMonitorInfo(win32api.MonitorFromWindow(hwnd))["Monitor"]
        return (l, t, r, b) == (ml, mt, mr, mb)
    except Exception:
        return False


def find_window(title: str):
    """An open window with this title, or one whose title starts with it."""
    import win32gui
    want, found = title.strip().lower(), []

    def each(h, _):
        if win32gui.IsWindowVisible(h):
            t = win32gui.GetWindowText(h).strip().lower()
            if t and (t == want or (len(want) >= 12 and (t.startswith(want[:40]) or want.startswith(t[:40])))):
                found.append((t != want, h))
    win32gui.EnumWindows(each, None)
    return min(found)[1] if found else None


def browser_url(hwnd) -> str:
    """The address of the tab in front, read from the browser's address bar. Run on computer.ui's thread."""
    import uiautomation as auto
    try:
        root = auto.ControlFromHandle(hwnd)
        for c, d in auto.WalkControl(root, maxDepth=12):
            if c.ControlTypeName == "EditControl" and re.search(r"address|search or enter|url", c.Name or "", re.I):
                value = c.GetValuePattern().Value
                if value and "." in value and " " not in value.strip():
                    return value if re.match(r"\w+://", value) else "https://" + value
                return ""
    except Exception:
        pass
    return ""
