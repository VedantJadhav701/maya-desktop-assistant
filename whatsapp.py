"""WhatsApp for Windows, read through Windows' accessibility, the way a screen reader reads it.

Nothing is clicked or typed, and it works while WhatsApp is in the background. Maya reads the chat list
(who wrote last, when, how many unread) and the chat you have open, to remind you of replies you owe and of
meetings people mention. Everything stays on this computer.
"""

import hashlib
import json
import os
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CLOCK = re.compile(r"\b(\d{1,2}):(\d{2})\s?([ap]m)\b", re.I)
DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b")
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
WHEN_WORD = re.compile(r"\b(?:yesterday|today|" + "|".join(DAYS) + r")\b", re.I)
# Last messages that need no answer
CLOSER = re.compile(r"^(?:ok(?:ay)?|k+|kk|thanks?|thank you|thx|ty|cool|nice|great|done|sure|yes|ya+|yeah|haha+|lol|"
                    r"good ?night|gn|good morning|gm|bye|see you|welcome|np|no problem|alright|fine|hmm+|"
                    r"reacted .*|this message was deleted|you deleted this message|waiting for this message.*)\W*$", re.I)
# What WhatsApp itself writes in a chat: nobody is waiting for an answer to "Sam joined via an invite link"
_WHO = r"(?:you|(?!(?:i|we|he|she|they)\b)~?\s?[^\s.,!?][^.,!?]{0,40}?)"
NOTICE = re.compile(rf"(?:{_WHO} )?joined (?:via|using|from|with) .*(?:link|community|group)\W*$|"
                    rf"{_WHO} (?:requested|asked) to join\b|{_WHO} (?:created|changed|updated|deleted) (?:the |this )?(?:group|community|"
                    rf"subject|channel)\b|{_WHO} changed (?:the |this group's |their |to )(?:group |phone |a new |settings|icon|description|number)|"
                    rf"{_WHO} (?:turned (?:on|off) (?:disappearing|admin)|pinned a message|set messages to disappear)|"
                    rf"(?:\+\d[\d ()-]{{6,}}|you|~\s?\S.{{0,40}}?) (?:left|was added|were added|was removed|were removed|added .{{1,60}}|removed .{{1,60}})\W*$|"
                    r"your security code with |messages and calls are end-to-end encrypted|you're now an? (?:community )?admin|"
                    r"this (?:chat|business) (?:is|uses|works) ", re.I)
MEET = re.compile(r"\b(?:meet|meeting|call|calls|zoom|google meet|gmeet|teams|standup|stand-up|interview|catch ?up|sync|"
                  r"demo|appointment|session|class|lecture|webinar)\b", re.I)


def window():
    import win32gui
    h = win32gui.FindWindow("WinUIDesktopWin32WindowClass", "WhatsApp")
    return h or None


def _texts(control, depth=8) -> list:
    import uiautomation as auto
    return [c.Name.strip() for c, d in auto.WalkControl(control, maxDepth=depth)
            if c.ControlTypeName == "TextControl" and c.Name and c.Name.strip()]


def _find(root, aid: str):
    import uiautomation as auto
    for c, d in auto.WalkControl(root, includeTop=True, maxDepth=40):
        if c.AutomationId == aid:
            return c
    return None


def when_of(stamp: str, now: datetime):
    """"7:28 pm" is today, "Yesterday", "Monday", "26/12/2026"."""
    if m := CLOCK.search(stamp):
        h = int(m[1]) % 12 + (12 if m[3].lower() == "pm" else 0)
        t = now.replace(hour=h, minute=int(m[2]), second=0, microsecond=0)
        return t - timedelta(days=1) if t > now + timedelta(minutes=5) else t
    s = stamp.lower()
    if "yesterday" in s:
        return (now - timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    for i, d in enumerate(DAYS):
        if d in s:
            back = (now.weekday() - i) % 7 or 7
            return (now - timedelta(days=back)).replace(hour=12, minute=0, second=0, microsecond=0)
    if m := DATE.search(stamp):
        y = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
        try:
            return datetime(y, int(m[2]), int(m[1]), 12)
        except ValueError:
            return None
    return None


def _chat_list(root, now: datetime) -> list:
    """The chats in the side list, newest first: name, when, unread, who wrote last, what it said."""
    import uiautomation as auto
    side = _find(root, "pane-side")
    if side is None:
        return []
    chats = []
    for row, d in auto.WalkControl(side, maxDepth=6):
        if row.ControlTypeName != "DataItemControl" or not row.ClassName.startswith("x10l6tqk"):
            continue
        whole = row.Name or ""
        texts = [t for t in _texts(row, 8)]
        at = next((i for i, t in enumerate(texts) if CLOCK.fullmatch(t.strip()) or WHEN_WORD.fullmatch(t.strip())
                   or DATE.fullmatch(t.strip())), None)
        junk = re.compile(r"^(?:\d+ unread messages?|Pinned chat|Muted chat|You|\(You\))$")
        before = texts[:at] if at is not None else texts[:1]
        names = [t for t in before if not junk.match(t)]
        name = names[0] if names else ""
        stamp = texts[at] if at is not None else ""
        head = before
        parts = [t for t in (texts[at + 1:] if at is not None else texts[1:]) if not junk.match(t) or t == "You"]
        parts = [t for t in parts if t != name]
        sender, preview = "", " ".join(parts)
        if len(parts) >= 2 and parts[1] == ":":
            sender, preview = parts[0], " ".join(parts[2:])
        elif parts and parts[0] == "You":
            sender, preview = "You", " ".join(parts[1:]).lstrip(": ")
        if not sender and (m := re.match(r"^([^:]{1,48}?)\s+:\s+(.+)", preview)):  # "Ashish : the message": a group
            sender, preview = m[1].strip(), m[2]
        unread = re.search(r"(\d+) unread messages?", whole)
        chats.append({"name": name.strip(), "when": when_of(stamp, now), "stamp": stamp,
                      "unread": int(unread[1]) if unread else 0, "mine": sender == "You",
                      "self": "(You)" in head, "group": bool(sender) and sender != "You", "sender": sender,
                      "preview": re.sub(r"\s+", " ", preview).strip()[:300], "muted": "Muted" in whole})
    return [c for c in chats if c["name"]]


STATUS = re.compile(r"^\s*(\d{1,2}:\d{2}\s?[ap]m)(?:\s+(?:Read|Delivered|Sent|Pending|Edited|Seen))+\s*$", re.I)


def _message(row):
    """One message row: (mine, "Sender: text", time), or None. A row has no name of its own: in it are the sender
    (a button, in groups), the text in pieces, the time, and on your own messages "You:" or a Read/Delivered tick."""
    import uiautomation as auto
    parts = []
    for c, d in auto.WalkControl(row, maxDepth=14):
        n = (c.Name or "").strip()
        if n and c.ControlTypeName in ("TextControl", "ButtonControl", "HyperlinkControl", "GroupControl"):
            parts.append((c.ControlTypeName, n))
    if not parts:
        return None
    mine = any(n == "You:" or (k == "ButtonControl" and STATUS.match(n)) for k, n in parts)
    at = next((m[0] if m.re is CLOCK else m[1] for k, n in reversed(parts)
               if (m := CLOCK.fullmatch(n) or STATUS.match(n))), "")
    if not at:
        return None  # a date line or a notice, not a message
    sender = ""
    if not mine and parts[0][0] == "ButtonControl" and not re.match(r"^(?:@|https?://|\d{1,2}:\d{2})", parts[0][1]):
        sender = parts[0][1]
        parts = parts[1:]
    body = []
    for k, n in parts:
        if k == "GroupControl" or CLOCK.fullmatch(n) or STATUS.match(n) or n in ("@", "You:"):
            continue
        if body and (n == body[-1] or n in body[-1]):
            continue  # a link is read out twice: as a link and as its text
        body.append(n)
    text = re.sub(r"\s+", " ", " ".join(body)).strip()
    if not text:
        return None
    return mine, (f"{sender}: {text}" if sender else text)[:400], at


def _open_chat(root) -> tuple:
    """The chat that is open: its name, and its last messages as (mine, text, time)."""
    import uiautomation as auto
    main = _find(root, "main")
    if main is None:
        return "", []
    name = next((t for t in _texts(main, 5)), "")
    out = []
    for c, d in auto.WalkControl(main, maxDepth=10):
        if c.ControlTypeName == "DataItemControl" and (m := _message(c)):
            out.append(m)
    if not out:  # the older layout: a message is a group whose name is the whole message
        end = re.compile(r"\s*(\d{1,2}:\d{2}\s?[ap]m)(?:\s+(?:Read|Delivered|Sent|Pending|Edited))*\s*$", re.I)
        for c, d in auto.WalkControl(main, maxDepth=20):
            n = (c.Name or "").strip()
            if c.ControlTypeName == "GroupControl" and (m := end.search(n)) and len(n) > len(m[0]) + 1:
                text = n[:m.start()].strip()
                out.append((text.startswith("You ") or text == "You", re.sub(r"^You\s+", "", text)[:400], m[1]))
    return name, out[-25:]


def read(now: datetime = None):
    """(chats, (open chat name, its messages)), or None when WhatsApp isn't running."""
    import uiautomation as auto
    h = window()
    if not h:
        return None
    now = now or datetime.now()
    root = auto.ControlFromHandle(h)
    return _chat_list(root, now), _open_chat(root)


def _flat(s: str) -> str:
    return re.sub(r"[\W_]", "", s.lower())  # letters of any alphabet: an empty name would match every chat


def _bones(word: str) -> str:
    """How a name sounds without its vowels, so "rekush" finds "Rakesh": both are "rks"."""
    w = re.sub(r"([bcdgjkpst])h", r"\1", re.sub(r"[^a-z]", "", word.lower()).replace("ph", "f"))
    return re.sub(r"(.)\1+", r"\1", w[:1] + re.sub(r"[aeiouyhw]", "", w[1:]))


def best_chat(chats: list, said: str):
    """The chat whose name is closest to what was said ("design team" finds "Design Team 2026"), or None."""
    import difflib
    if exact := next((c for c in chats if c["name"] == said), None):
        return exact
    asked = re.sub(r"\b(?:group|chat|the|my|on|whatsapp)\b", " ", said, flags=re.I)
    want = _flat(asked)
    if len(want) < 2:
        return None
    spoken = _flat(asked.split()[0])
    first = _bones(spoken)
    def score(c):
        have = _flat(c["name"])
        if not have:
            return 0
        if want == have:
            return 2
        s = difflib.SequenceMatcher(None, want, have).ratio()
        if want in have or (len(have) >= 4 and have in want):
            s = max(s, 0.85)
        if len(first) >= 3 and first in [_bones(w) for w in c["name"].split()]:
            s = max(s, 0.7)
        elif len(spoken) >= 4 and any(difflib.SequenceMatcher(None, spoken, _flat(w)).ratio() >= 0.8
                                      for w in c["name"].split()):
            s = max(s, 0.65)
        return s
    best = max(chats, key=score, default=None)
    return best if best and score(best) >= 0.62 else None


def clear_chat(chats: list, said: str):
    """The chat this can only mean, or None: every word of it is in the name, give or take a letter. Stricter than
    best_chat, for "open Sam Carter", which could be an app or a file as well."""
    import difflib
    want = re.findall(r"[^\W_]+", said.lower())
    if not want or len("".join(want)) < 4:
        return None
    def fits(c):
        have = re.findall(r"[^\W_]+", c["name"].lower())
        return bool(have) and all(any(w == h or (len(w) > 3 and difflib.SequenceMatcher(None, w, h).ratio() >= 0.8)
                                      for h in have) for w in want)
    hits = [c for c in chats if fits(c)]
    return hits[0] if len(hits) == 1 else None


def open_named(said: str, now: datetime = None):
    """Open the chat called roughly `said` and read it: (chat, [(mine, text, time)]), (None, []) when there's no such
    chat in the list, or None when WhatsApp isn't running.

    The click is posted to WhatsApp's window, so the mouse doesn't move and WhatsApp stays behind your other windows.
    Opening a chat marks its messages as read, the same as opening it yourself.
    """
    import time
    import uiautomation as auto
    import win32api
    import win32con
    import win32gui
    h = window()
    if not h:
        return None
    now = now or datetime.now()
    root = auto.ControlFromHandle(h)
    if _viewer(root):  # an open photo covers the chat list
        move_photo("close")
    chats = _chat_list(root, now)
    chat = best_chat(chats, said)
    if chat is None:
        return None, []
    name, messages = _open_chat(root)
    if messages and (_flat(name) == _flat(chat["name"]) or _flat(chat["name"]) in _flat(name)):
        return chat, messages  # it's open already
    shrunk = win32gui.IsIconic(h)
    if shrunk:  # a minimized window has no rows to click: show it without taking focus, and minimize it again after
        win32gui.ShowWindow(h, win32con.SW_SHOWNOACTIVATE)
        time.sleep(0.6)
    try:
        side = _find(root, "pane-side")
        row = None
        for r, d in auto.WalkControl(side, maxDepth=6) if side else []:
            if r.ControlTypeName == "DataItemControl" and r.ClassName.startswith("x10l6tqk"):
                names = [t for t in _texts(r, 8) if not re.match(r"^(?:\d+ unread messages?|Pinned chat|Muted chat)$", t)]
                if names and _flat(names[0]) == _flat(chat["name"]):
                    row = r
                    break
        web = []
        win32gui.EnumChildWindows(h, lambda c, _: web.append(c) if win32gui.GetClassName(c) == "Chrome_WidgetWin_0"
                                  else None, None)
        if row is None or not web:
            return chat, []
        b = row.BoundingRectangle
        x, y = win32gui.ScreenToClient(web[0], ((b.left + b.right) // 2, (b.top + b.bottom) // 2))
        spot = win32api.MAKELONG(x, y)
        win32gui.PostMessage(web[0], win32con.WM_MOUSEMOVE, 0, spot)
        win32gui.PostMessage(web[0], win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, spot)
        win32gui.PostMessage(web[0], win32con.WM_LBUTTONUP, 0, spot)
        want = _flat(chat["name"])
        def showing():
            main = _find(root, "main")
            head = _flat(next(iter(_texts(main, 5)), "")) if main is not None else ""
            return bool(head) and (head == want or want in head or (len(head) >= 4 and head in want))
        for _ in range(30):
            time.sleep(0.15)
            if showing():
                break
        else:
            return chat, []
        for _ in range(6):
            time.sleep(0.3)  # let the messages draw
            if (messages := _open_chat(root)[1]):
                return chat, messages
        return chat, []
    finally:
        if shrunk:
            win32gui.ShowWindow(h, win32con.SW_SHOWMINNOACTIVE)


def _viewer(root) -> dict:
    """The buttons of the photo viewer that move around in it, or {} when no photo is open. Its other buttons (Forward,
    Pin, React) are never returned, and nor is the window's own Close: that one isn't an "html-button"."""
    out, todo = {}, [(root, 0)]
    while todo:
        c, depth = todo.pop()
        if depth and c.AutomationId in ("main", "pane-side"):
            continue  # the messages and the chat list: most of the tree, and the viewer isn't in them
        if c.ControlTypeName == "ButtonControl":
            if c.Name in ("Zoom in", "Close", "Previous", "Next") and c.ClassName.startswith("html-button"):
                out.setdefault(c.Name, c)
        elif depth < 40:
            todo += [(k, depth + 1) for k in c.GetChildren()]
    return out if "Zoom in" in out and "Close" in out else {}


def move_photo(how: str) -> str:
    """"next", "previous" or "close" in the photo viewer. "" if it worked, "none" if no photo is open, "end" if there
    are no more photos that way."""
    import time
    import uiautomation as auto
    h = window()
    root = auto.ControlFromHandle(h) if h else None
    keys = _viewer(root) if root else {}
    if not keys:
        return "none"
    key = keys.get({"next": "Next", "previous": "Previous"}.get(how, "Close"))
    if key is None or not key.IsEnabled:
        return "end"
    key.GetInvokePattern().Invoke()
    if how == "close":
        for _ in range(8):
            time.sleep(0.2)
            if not _viewer(root):
                return ""
        return "stuck"
    return ""


def open_photo(back: int = 1, theirs: bool = False) -> tuple:
    """Open a photo in the open chat, the newest one with back=1: ("", photos there), ("none", photos there) if there
    aren't that many, or ("stuck", photos there). It's pressed the way a screen reader does, so the mouse stays put."""
    import time
    import uiautomation as auto
    h = window()
    root = auto.ControlFromHandle(h) if h else None
    if root is None:
        return "none", 0
    if _viewer(root):
        move_photo("close")
    main = _find(root, "main")
    photos = []
    for row, d in auto.WalkControl(main, maxDepth=10) if main else []:
        if row.ControlTypeName != "DataItemControl":
            continue
        mine, found = False, []
        for c, d in auto.WalkControl(row, maxDepth=16):
            name = (c.Name or "").strip()
            if c.ControlTypeName == "ButtonControl" and name == "Open picture":
                found.append(c)
            elif name == "You:" or (c.ControlTypeName == "ButtonControl" and STATUS.match(name)):
                mine = True
        photos += [] if theirs and mine else found
    if len(photos) < back:
        return "none", len(photos)
    photos[-back].GetInvokePattern().Invoke()
    for _ in range(10):
        time.sleep(0.25)
        if _viewer(root):
            return "", len(photos)
    return "stuck", len(photos)


def focus_box() -> bool:
    """Put the cursor in the open chat's message box. WhatsApp must be in front to type into it.

    Asking for the focus isn't always enough: the box can say it has the cursor while keys still go to the window's
    frame. So it's clicked too, with a posted click that doesn't move the mouse."""
    import uiautomation as auto
    import win32api
    import win32con
    import win32gui
    h = window()
    if not h:
        return False
    root = auto.ControlFromHandle(h)
    if _viewer(root):  # an open photo covers the message box
        move_photo("close")
    main = _find(root, "main")
    if main is None:
        return False
    for c, d in auto.WalkControl(main, maxDepth=25):
        if c.ControlTypeName == "EditControl" and (c.Name or "").startswith("Type a message"):
            c.SetFocus()
            web, b = [], c.BoundingRectangle
            win32gui.EnumChildWindows(h, lambda w, _: web.append(w) if win32gui.GetClassName(w) == "Chrome_WidgetWin_0"
                                      else None, None)
            if web and b.right > b.left and b.bottom > b.top:
                spot = win32api.MAKELONG(*win32gui.ScreenToClient(web[0], ((b.left + b.right) // 2, (b.top + b.bottom) // 2)))
                win32gui.PostMessage(web[0], win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, spot)
                win32gui.PostMessage(web[0], win32con.WM_LBUTTONUP, 0, spot)
            return True
    return False


def keys_go_to() -> str:
    """The kind of window that gets the keys you press, for the log."""
    import ctypes
    from ctypes import wintypes as w
    import win32gui

    class Info(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("active", w.HWND), ("focus", w.HWND), ("capture", w.HWND),
                    ("menu", w.HWND), ("move", w.HWND), ("caret", w.HWND), ("rect", w.RECT)]
    try:
        info = Info(size=ctypes.sizeof(Info))
        ctypes.windll.user32.GetGUIThreadInfo(0, ctypes.byref(info))  # 0: the thread of the window in front
        return win32gui.GetClassName(info.focus) if info.focus else "nothing"
    except Exception as exc:
        return f"unknown: {exc!r}"


def in_front() -> bool:
    """Is WhatsApp the window in front? Its web view (msedgewebview2, a child process) counts: it takes the front
    when the cursor is in the message box."""
    import psutil
    import win32gui
    import win32process
    h = window()
    front = win32gui.GetForegroundWindow()
    if not h or not front:
        return False
    if front == h:
        return True
    try:
        mine = win32process.GetWindowThreadProcessId(h)[1]
        proc = psutil.Process(win32process.GetWindowThreadProcessId(front)[1])
        return any(p.pid == mine for p in [proc] + proc.parents())
    except Exception:
        return False


def _box():
    import uiautomation as auto
    h = window()
    main = _find(auto.ControlFromHandle(h), "main") if h else None
    if main is None:
        return None
    for c, d in auto.WalkControl(main, maxDepth=25):
        if c.ControlTypeName == "EditControl" and (c.Name or "").startswith("Type a message"):
            return c
    return None


def box_state() -> tuple:
    """(the cursor is in the message box, what the box holds)."""
    import uiautomation as auto
    box = _box()
    if box is None:
        return False, ""
    try:
        text = box.GetValuePattern().Value or ""
    except Exception:
        text = ""
    focused = auto.GetFocusedControl()
    here = bool(focused) and focused.ControlTypeName == "EditControl" and \
        (focused.Name or "").startswith("Type a message")
    return here, text


def last_sent() -> str:
    """The text of the newest message in the open chat, if it's yours: to check a send went through."""
    got = read()
    if not got or not got[1][1]:
        return ""
    mine, text, at = got[1][1][-1]
    return text if mine else ""


def open_chat_text() -> str:
    """The open chat, as text: for "save this for later" and for the day's memory."""
    got = read()
    if not got:
        return ""
    name, messages = got[1]
    lines = [f"{'Me' if mine else name}: {text} ({at})" for mine, text, at in messages]
    return f"WhatsApp chat with {name}\n" + "\n".join(lines) if lines else ""


def _key(chat: dict) -> str:
    return hashlib.sha1(f"{chat['name']}|{chat['preview'][:80]}".encode()).hexdigest()[:12]


class Replies:
    """Which chats wait for your reply, and which of them Maya already mentioned (whatsapp.json)."""
    WAIT = timedelta(hours=2)  # give yourself time to answer before a reminder
    OLD = timedelta(days=3)  # older than this, it's not "forgot to reply" any more

    def __init__(self, path: Path = ROOT / "whatsapp.json"):
        self.path, self.lock = path, threading.Lock()
        try:
            self.told = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.told = {}

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.told, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def waiting(self, chats: list, now: datetime, names=()) -> list:
        """Chats where someone wrote to you last, a while ago, and it isn't just "ok". In groups only when
        they mention you by name."""
        mine = [n.lower() for n in names if n]
        out = []
        for c in chats:
            if c["mine"] or c["self"] or not c["when"] or CLOSER.match(c["preview"] or "ok") or \
                    (not c.get("sender") and NOTICE.match(c["preview"])):
                continue
            age = now - c["when"]
            if not (self.WAIT <= age <= self.OLD):
                continue
            if c["group"] and not any(re.search(r"@?\b" + re.escape(n) + r"\b", c["preview"].lower()) for n in mine):
                continue
            out.append(c)
        return out

    def new(self, chats: list) -> list:
        """The ones Maya hasn't mentioned yet."""
        with self.lock:
            return [c for c in chats if _key(c) not in self.told]

    def mark(self, chats: list, now: datetime):
        with self.lock:
            for c in chats:
                self.told[_key(c)] = now.isoformat(timespec="seconds")
            cutoff = (now - timedelta(days=7)).isoformat()
            self.told = {k: v for k, v in self.told.items() if v >= cutoff}
            self._save()


def meetings(chats: list, opened: tuple, now: datetime, when) -> list:
    """Messages that mention a meeting or call with a time still ahead: (who, text, due).
    when(text, now) is tasks.when, which understands "at 5 tomorrow"."""
    found = []
    seen = set()
    texts = [(c["name"], c["preview"], c["when"]) for c in chats if not c["mine"]]
    name, messages = opened
    texts += [(name, text, now) for mine, text, at in messages[-8:] if not mine]
    for who, text, sent in texts:
        if not text or not MEET.search(text) or (who, text) in seen:
            continue
        seen.add((who, text))
        t = text.lower().replace("a.m.", "am").replace("p.m.", "pm")
        due, _ = when(t, sent or now)
        if due and now < due < now + timedelta(days=7):
            found.append((who, text, due))
    return found
