"""What you did on the computer: which app was in front, and for browsers which site, for how long.

Maya looks every few seconds. Time away from the keyboard and mouse isn't counted, except while a video,
a call or music is in front. Everything stays on this computer, in activity/<date>.jsonl.
"""

import json
import os
import re
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
IDLE = 120  # seconds without a key or mouse move: you're away
WATCHING = re.compile(r"youtube|netflix|prime video|hotstar|jiocinema|vlc|media player|spotify|twitch|"
                      r"zoom meeting|zoom workplace|google meet|meet -|microsoft teams|teams meeting|webex|discord", re.I)
BROWSERS = {"chrome.exe": "Google Chrome", "msedge.exe": "Microsoft Edge", "firefox.exe": "Firefox",
            "brave.exe": "Brave", "opera.exe": "Opera", "vivaldi.exe": "Vivaldi", "arc.exe": "Arc"}
NICE = {"code.exe": "VS Code", "antigravity.exe": "Antigravity", "windowsterminal.exe": "Terminal",
        "explorer.exe": "File Explorer", "whatsapp.exe": "WhatsApp", "winword.exe": "Word", "excel.exe": "Excel",
        "powerpnt.exe": "PowerPoint", "notepad.exe": "Notepad", "spotify.exe": "Spotify", "zoom.exe": "Zoom",
        "ms-teams.exe": "Teams", "discord.exe": "Discord", "obsidian.exe": "Obsidian", "notion.exe": "Notion"}
SITES = ["YouTube", "GitHub", "LinkedIn", "Gmail", "Google Docs", "Google Sheets", "Google Drive", "WhatsApp",
         "ChatGPT", "Claude", "Gemini", "Stack Overflow", "Reddit", "Twitter", "X", "Instagram", "Facebook",
         "Netflix", "Prime Video", "Hotstar", "Amazon", "Flipkart", "Wikipedia", "Medium", "Notion", "Figma",
         "Hugging Face", "Kaggle", "Colab", "Google Meet", "Outlook", "Teams", "Perplexity", "Coursera", "Udemy"]
SITE_WORDS = {s.lower(): s for s in SITES}


def app_name(hwnd) -> tuple:
    """(app, exe) for a window: "VS Code", "code.exe"."""
    import psutil
    import win32process
    try:
        proc = psutil.Process(win32process.GetWindowThreadProcessId(hwnd)[1])
        exe = proc.name().lower()
    except Exception:
        return "", ""
    if exe in NICE:
        return NICE[exe], exe
    if exe in BROWSERS:
        return BROWSERS[exe], exe
    try:
        import tasks
        name = tasks.describe_exe(proc.exe())
    except Exception:
        name = ""
    return (name or exe.removesuffix(".exe").title()), exe


def site_of(title: str, browser: str) -> str:
    """The site a browser tab title is from: "Video name - YouTube - Brave" is YouTube."""
    title = re.sub(r"^\(\d+\)\s*", "", title)  # "(3) Feed | LinkedIn": unread counts
    title = re.sub(r"\s*[-\u2013\u2014]\s*(?:Personal\s*[-\u2013\u2014]\s*)?" + re.escape(browser).replace(r"\ ", r"\s") +
                   r"\s*$", "", title, flags=re.I)
    title = re.sub(r"\s*[-\u2013\u2014]\s*(?:Brave|Google Chrome|Microsoft\u200b? Edge|Mozilla Firefox|Opera)\s*$", "",
                   title, flags=re.I)
    parts = [p.strip() for p in re.split(r"\s[-\u2013\u2014|\u00b7:]\s", title) if p.strip()]
    for p in reversed(parts):  # a known site name anywhere, the last one first
        if p.lower() in SITE_WORDS:
            return SITE_WORDS[p.lower()]
    for p in parts:
        for word, site in SITE_WORDS.items():
            if len(word) > 2 and re.search(r"\b" + re.escape(word) + r"\b", p.lower()):
                return site
    if parts and len(parts) > 1 and len(parts[-1].split()) <= 3:
        return parts[-1]
    return "other sites"


class ActivityLog:
    """Spans of time: {"s": start, "e": end, "app", "site", "title"}, one file per day."""

    def __init__(self, folder: Path = ROOT / "activity"):
        self.folder, self.lock = folder, threading.Lock()
        folder.mkdir(exist_ok=True)
        self.day, self.spans, self.saved = date.today(), self._read(date.today()), time.time()

    def _path(self, day: date) -> Path:
        return self.folder / f"{day.isoformat()}.jsonl"

    def _read(self, day: date) -> list:
        try:
            return [json.loads(l) for l in self._path(day).read_text(encoding="utf-8").splitlines() if l.strip()]
        except (OSError, ValueError):
            return []

    def _save(self):
        tmp = self._path(self.day).with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in self.spans), encoding="utf-8")
        os.replace(tmp, self._path(self.day))
        self.saved = time.time()

    def note(self, app: str, site: str, title: str, now: float = None):
        """What is in front right now. Called every few seconds; a gap of more than 30 seconds starts a new span."""
        now = now or time.time()
        with self.lock:
            if date.fromtimestamp(now) != self.day:  # midnight: close yesterday's file
                self._save()
                self.day, self.spans = date.fromtimestamp(now), []
            last = self.spans[-1] if self.spans else None
            if last and last["app"] == app and last["site"] == site and now - last["e"] <= 30:
                last["e"] = now
                if title:
                    last["title"] = title[:120]
            else:
                self.spans.append({"s": now, "e": now, "app": app, "site": site, "title": title[:120]})
            if now - self.saved > 60:
                self._save()

    def flush(self):
        with self.lock:
            self._save()

    def spans_for(self, first: date, last: date) -> list:
        out = []
        day = first
        while day <= last:
            if day == self.day:
                with self.lock:
                    out += list(self.spans)
            else:
                out += self._read(day)
            day += timedelta(days=1)
        return out


def length(seconds: float) -> str:
    """"3 hours and 5 minutes", "45 minutes", "under a minute"."""
    minutes = int(round(seconds / 60))
    if minutes < 1:
        return "under a minute"
    h, m = divmod(minutes, 60)
    if not h:
        return f"{m} minute{'s' if m != 1 else ''}"
    hours = f"{h} hour{'s' if h != 1 else ''}"
    return f"{hours} and {m} minute{'s' if m != 1 else ''}" if m else hours


def short(seconds: float) -> str:
    minutes = int(round(seconds / 60))
    h, m = divmod(minutes, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def totals(spans: list) -> tuple:
    """({app: seconds}, {app: {site: seconds}}), biggest first."""
    apps, sites = {}, {}
    for s in spans:
        d = max(0.0, s["e"] - s["s"]) + 5  # each span lasts until the next look, 5 seconds on
        apps[s["app"]] = apps.get(s["app"], 0) + d
        if s.get("site"):
            sites.setdefault(s["app"], {})
            sites[s["app"]][s["site"]] = sites[s["app"]].get(s["site"], 0) + d
    apps = dict(sorted(apps.items(), key=lambda kv: -kv[1]))
    sites = {a: dict(sorted(v.items(), key=lambda kv: -kv[1])) for a, v in sites.items()}
    return apps, sites


def report(log: ActivityLog, day_offset: int = 0, what: str = "", week: bool = False) -> tuple:
    """(sentences to say, text to show) about a day, or the last seven days."""
    today = date.today()
    first = today - timedelta(days=6) if week else today - timedelta(days=day_offset)
    last = today if week else first
    when = "This week" if week else "Today" if day_offset == 0 else "Yesterday" if day_offset == 1 else \
        first.strftime("On %A")
    spans = log.spans_for(first, last)
    if not spans:
        return ([f"I don't have any activity for {when.lower()} yet. I only notice what you do while I'm running."],
                "No activity recorded.")
    apps, sites = totals(spans)
    if what:  # "how long was I on YouTube?"
        want = what.lower().strip()
        want = {"visual studio code": "vs code", "vscode": "vs code", "chrome": "google chrome", "edge": "microsoft edge",
                "you tube": "youtube", "whats app": "whatsapp", "the terminal": "terminal"}.get(want, want)
        found = 0.0
        names = []
        for app, secs in apps.items():
            if want in app.lower() or app.lower() in want:
                found += secs
                names.append(app)
                continue
            for site, ssecs in sites.get(app, {}).items():
                if want in site.lower() or (len(site) > 2 and site.lower() in want):
                    found += ssecs
                    names.append(site)
        label = names[0] if len(set(names)) == 1 else what
        if not found:
            return [f"{when}, I didn't see you use {what} at all."], f"{what}: none"
        return [f"{when} you spent {length(found)} on {label}."], f"{label}: {short(found)}"
    total = sum(apps.values())
    said = [f"{when} you've been active for {length(total)}." if not week else
            f"Over the last seven days you were active for {length(total)}."]
    parts, shown = [], [f"Active {short(total)}"]
    for app, secs in list(apps.items())[:4]:
        top = [s for s, v in sites.get(app, {}).items() if s != "other sites" and v >= 120][:2]
        bit = f"{app}, {length(secs)}"
        if top and app in BROWSERS.values():
            bit += ", mostly " + " and ".join(top)
        parts.append(bit)
        shown.append(f"{app}  {short(secs)}" + (f"  ({', '.join(top)})" if top else ""))
    said.append("Most of it in " + "; then ".join(parts) + ".")
    return said, "\n".join(shown)
