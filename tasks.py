"""What the overlay can do: open apps, and keep reminders.

Requests are matched by rules, not by the local model: it is instant, and "in 10 minutes" always means
ten minutes. Only what isn't a request goes to the model, as conversation.
"""

import difflib
import json
import os
import re
import subprocess
import threading
import time
import uuid
import webbrowser
from datetime import date, datetime, timedelta, timezone
from datetime import time as clock
from pathlib import Path

from num2words import num2words

ROOT = Path(__file__).resolve().parent

# ---- Understanding a request ------------------------------------------------

WAKE_WORDS = r"^(?:(?:hey|hi|ok|okay|so|um|uh|and)[\s,]+)*(?:(?:caramel|maya|mia|maia)[\s,.!]+)?"
POLITE = r"(?:(?:can|could|would|will) you(?: please)?\s+|please\s+|go ahead and\s+|i (?:want|need|would like) (?:you )?to\s+|i'd like (?:you )?to\s+|just\s+)*"
OPEN = re.compile(WAKE_WORDS + POLITE + r"(open|launch|start|run|bring up|fire up|pull up|show me)\s+(?:up\s+)?(.+)$")
# "open" anywhere, as Whisper can mishear the start: "we'll open the calculator"
OPEN_ANYWHERE = re.compile(r"\b(open|launch)\s+(?:up\s+)?(.+)$")
CLOSE = re.compile(WAKE_WORDS + POLITE + r"(close|quit|exit|shut down|kill)\s*(.*)$")
BYE = re.compile(r"^(?:no,? )?(?:that's all|that is all|that's it|nothing|never ?mind|no thanks?|nope|(?:ok(?:ay)? )?bye(?:[ -]?bye)?|goodbye|good ?night|"
                 r"(?:(?:get lost|go away|leave me alone|shut up)(?: (?:from here|now|please|maya))?[\s,.!]*)+|"
                 r"go to sleep|stop|thanks?,? that's all|thank you,? that's all|i'm good|all good|cancel)\W*$")
SNOOZE = re.compile(r"\b(snooze|later|remind me again|again in)\b")
DONE = re.compile(r"^(?:ok(?:ay)?|got it|done|thanks?|thank you|cool|alright|all right|i did|i'm on it)\b")


# What Whisper tends to write when it hears only noise.
PHANTOMS = {"thank you", "thanks", "thank you very much", "thanks for watching", "thank you for watching", "you",
            "bye", "i'm sorry", "so", "okay", "oh", "hmm"}


def clean(text: str) -> str:
    text = text.lower().replace("\u2019", "'").replace("a.m.", "am").replace("p.m.", "pm")
    text = re.sub(r"\b([ap])\.?\s?m\b\.?", r"\1m", text)
    return re.sub(r"\s+", " ", re.sub(WAKE_WORDS, "", text.strip())).strip(" .!?,")


def understand(text: str) -> dict:
    """What kind of request this is: open, remind, list, cancel or chat."""
    t = clean(text)
    if a := agent_request(t):
        return a
    if y := youtube_request(t):
        return y
    if c := companion_request(t, text):
        return c
    if re.fullmatch(r"remind me (?:of |about )?(?:my|the|all my|all the) (?:pending )?" + LIST, t):
        return {"do": "todo_list"}
    if (m := re.search(r"\bwake me(?: up)?\b(.*)", t)) and not re.search(r"\b(?:cancel|delete|remove|stop|turn off)\b", t):
        rest = re.sub(r"\b(?:please|alarm)\b", " ", m[1]).strip(" ,.")
        if not re.search(r"\b(?:am|pm|a\.m|p\.m|evening|night|afternoon|noon)\b", rest):
            rest = re.sub(r"\b(at \d{1,2}(?:[:.]\d{2})?)\b", r"\1 am", rest)  # waking up is in the morning
        return {"do": "remind", "text": f"remind me {rest} to wake up".replace("  ", " ")}  # "wake me up at 6:30"
    if re.search(r"\b(remind|reminders?|timers?|alarms?)\b", t):
        if re.search(r"\b(cancel|delete|remove|clear|stop|forget|turn off|get rid of)\b", t):
            return {"do": "cancel", "text": t}
        if not re.search(r"\b(remind me|set|create|add|make|start|put|keep|schedule|give me|need|want)\b", t) or \
                re.search(r"\b(what|which|list|show|any|how many|do i have|left)\b", t) or \
                re.match(r"(?:have|did|has) you (?:set|made|added|created|put)\b", t):
            return {"do": "list"}
        return {"do": "remind", "text": t}
    if re.search(r"\b(?:i|we) (?:can |will |'ll |am going to |'ve got |have got )?(?:have|got) (?:an?|another|one|1|my) "
                 r"(?:interview|meeting|call|class|exam|test|appointment|flight|train|bus|session|presentation|demo|"
                 r"lecture|match|party|event)\b", t) and when(digits(t), datetime.now())[0]:
        return {"do": "remind", "text": t}
    if w := words_request(t, text):
        return w
    if m := meeting_request(t):
        return m
    if a := activity_request(t):
        return a
    if mem := memory_request(t, text):
        return mem
    if todo := todo_request(t, text):
        return todo
    if v := volume_request(t):
        return v
    if re.match(r"(?:(?:can you |could you )?(?:tell me |show me )?(?:where(?:'s| is| are)|which|what colou?r|what does))"
                r" .*\b(?:button|icon|tab|menu|link|toggle|switch|checkbox)s?\b", t):
        return {"do": "look", "request": text}  # "where is the settings icon?": about the screen, not a file
    if f := file_request(t):
        return f
    if w := web_request(t, text):
        return w
    if c := computer_request(t, text):
        return c
    if m := CLOSE.match(t):
        name = re.sub(r"^(?:the|my|a|an|all(?: the)?|all of)\s+", "", m[2])
        name = re.sub(r"\s+(?:for me|please|now|right now|app|application|program|windows?)$", "", name).strip(" .,!?")
        if re.fullmatch(r"(?:this|that|it|this one|current)(?: window| app)?|(?:the |this )?window", name) or not name:
            return {"do": "close", "name": "", "this": True}
        if re.fullmatch(r"(?:the )?(?:computer|laptop|pc|windows|system|machine)", name):
            return {"do": "chat"}  # never shut the computer down
        return {"do": "close", "name": name, "this": False}
    m, sure = OPEN.match(t), True
    if not m and (m := OPEN_ANYWHERE.search(t)):
        sure = False  # if no app has that name, it is conversation: "how do I open a PDF?"
    if m:
        name = re.sub(r"^(?:the|my|a|an)\s+", "", m[2])
        name = re.sub(r"\s+(?:for me|please|now|right now|real quick|app|application|program|window)$", "", name)
        name = re.sub(r"\s+(?:for me|please|now|app|application)$", "", name).strip(" .,!?")
        if re.fullmatch(r"(?:it|that|this|them|this one|that one)", name):
            return {"do": "chat"}  # "open it": about something just said or shown, left to the conversation
        return {"do": "open", "name": name,
                "sure": sure and m[1] in ("open", "launch", "fire up", "pull up", "bring up")}
    return {"do": "chat"}


# ---- Apps -------------------------------------------------------------------

ALIASES = {"chrome": "google chrome", "vs code": "visual studio code", "vscode": "visual studio code",
           "visual studio code": "visual studio code", "edge": "microsoft edge", "explorer": "file explorer",
           "files": "file explorer", "file manager": "file explorer", "my files": "file explorer",
           "store": "microsoft store", "windows store": "microsoft store", "cmd": "command prompt",
           "calc": "calculator", "windows terminal": "terminal", "powershell": "windows powershell",
           "settings": "settings", "teams": "microsoft teams", "whatsapp": "whatsapp", "photos": "photos"}
COMMANDS = {"task manager": "taskmgr", "control panel": "control", "notepad": "notepad", "paint": "mspaint",
            "settings": "ms-settings:", "file explorer": "explorer", "command prompt": "cmd",
            "calculator": "calc", "registry editor": "regedit", "snipping tool": "snippingtool"}
FOLDERS = {"downloads": "Downloads", "downloads folder": "Downloads", "my downloads": "Downloads",
           "documents": "Personal", "my documents": "Personal", "documents folder": "Personal",
           "desktop": "Desktop", "desktop folder": "Desktop", "pictures": "My Pictures",
           "photos folder": "My Pictures", "music": "My Music", "videos": "My Video",
           "recycle bin": "RecycleBinFolder", "trash": "RecycleBinFolder"}
SITES = {"youtube": "https://www.youtube.com", "gmail": "https://mail.google.com", "google": "https://www.google.com",
         "github": "https://github.com", "google maps": "https://maps.google.com", "maps": "https://maps.google.com",
         "google drive": "https://drive.google.com", "wikipedia": "https://www.wikipedia.org"}
NOT_APPS = re.compile(r"\b(uninstall|readme|read me|help|documentation|release notes|website|license|manual)\b")


def norm(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", name.lower().replace("&", " and "))).strip()


def sound_bones(name: str) -> str:
    """How a name sounds without its vowels, with sound-alike letters made the same: Whisper writes "Notepad" as
    "not bad" or "NotFad", and all three are "ntpt"."""
    s = re.sub(r"[^a-z]", "", name.lower()).translate(str.maketrans("bfvdgcqzm", "ppptkkksn"))
    return re.sub(r"(.)\1+", r"\1", s[:1] + re.sub(r"[aeiouyhw]", "", s[1:]))


class Apps:
    """Everything in the Start menu, found by the name you say."""

    def __init__(self):
        self.apps, self.loaded = [], 0.0
        self.lock = threading.Lock()

    def load(self):
        script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"
        out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True,
                             encoding="utf-8", errors="replace", timeout=60,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        items = json.loads(out or "[]")
        apps = [(norm(a["Name"]), a["Name"], a["AppID"]) for a in (items if isinstance(items, list) else [items])]
        with self.lock:
            self.apps, self.loaded = [a for a in apps if a[0] and not NOT_APPS.search(a[0])], time.time()

    def find(self, said: str):
        """(kind, name to say, target) or None. Kinds: app, command, folder, site."""
        if time.time() - self.loaded > 600:  # pick up apps installed since
            try:
                self.load()
            except Exception:
                pass
        q = norm(said)
        if not q:
            return None
        target = ALIASES.get(q, q)
        with self.lock:
            apps = list(self.apps)
        for n, name, appid in apps:
            if n == target or n.replace(" ", "") == q.replace(" ", ""):
                return "app", name, appid
        if target in COMMANDS:
            return "command", said.strip().title() if target == q else target.title(), COMMANDS[target]
        if q in FOLDERS:
            return "folder", f"your {FOLDERS[q].replace('My ', '').replace('Personal', 'Documents').lower()}".replace(
                "recyclebinfolder", "recycle bin"), FOLDERS[q]
        if q in SITES:
            return "site", said.strip().title() if q != "youtube" else "YouTube", SITES[q]
        words = set(target.split())
        best = None
        for n, name, appid in apps:  # every word you said is in the name: "studio" finds Android Studio
            nw = n.split()
            if words <= set(nw) or n.startswith(target + " "):
                score = (len(nw) - len(words), len(n))
                if best is None or score < best[0]:
                    best = (score, name, appid)
        if best:
            return "app", best[1], best[2]
        close = difflib.get_close_matches(target, [a[0] for a in apps], n=1, cutoff=0.78)
        if close:  # a mishearing: "spotty fly" is still Spotify
            n, name, appid = next(a for a in apps if a[0] == close[0])
            return "app", name, appid
        squashed = {a[0].replace(" ", ""): a for a in apps}
        close = difflib.get_close_matches(target.replace(" ", ""), list(squashed), n=1, cutoff=0.8)
        if close:
            return "app", squashed[close[0]][1], squashed[close[0]][2]
        bones = sound_bones(q)
        if len(bones) >= 4:  # "not bad" is Notepad
            for n, name, appid in apps:
                if sound_bones(n) == bones:
                    return "app", name, appid
        return None

    def heard_in(self, text: str) -> bool:
        """Do some words sound like an everyday app, without being its name? ("but not bad")"""
        words = norm(text).split()
        names = {sound_bones(n): n for n in COMMANDS if len(sound_bones(n)) >= 4}
        spans = [" ".join(words[i:i + k]) for k in (1, 2) for i in range(len(words) - k + 1)]
        return any((n := names.get(sound_bones(s))) and n.replace(" ", "") != s.replace(" ", "") for s in spans)

    @staticmethod
    def launch(kind: str, target: str):
        if kind == "app":
            try:
                os.startfile(f"shell:AppsFolder\\{target}")
            except OSError:  # another way in
                subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{target}"])
        elif kind == "command":
            os.startfile(target)
        elif kind == "folder":
            os.startfile(f"shell:{target}")
        elif kind == "site":
            import computer
            computer.open_url(target)


def sure_app(said: str, found: tuple) -> bool:
    """Is what Apps.find found really what was said, not a sound-alike? For opening it before the sentence is over."""
    q = norm(said)
    return q in ALIASES or q in COMMANDS or set(q.split()) <= set(norm(found[1]).split()) or \
        (len(sound_bones(q)) >= 4 and sound_bones(q) == sound_bones(found[1]))


VAGUE_PLACE = re.compile(r"(?:(?:that|this|the|a) (?:way|place|city|area|one|town|day)|there|here|it|that|this|way)$")
START_TYPING = re.compile(r"^\W*(?:(?:so|now|okay|ok|and|then|please|can you|you can)\W+)*(?:start|begin) typing (?:on|in|into|inside)"
                          r" (?:the |my )?(.+)$", re.I | re.S)
CLEAR_TEXT = re.compile(
    r"^(?:(?:uh|um|so|now|okay|ok|and|please|can you|you can)[, ]+)*(?:delete|remove|erase|clear)(?:,? (?:uh|um))*,? "
    r"(?=(?:.*\b(?:all|everything|whole|text|contents?)\b))(?:(?:all|everything|whole|of|the|that|this|uh|um|things?|text|words|"
    r"stuff|contents?|writing|written|is)\b[, ]*)+(?:(?:on|in|from|inside) (?:the |my )?([\w ]{2,25}))?$")
NOT_TEXT = re.compile(r"\b(?:downloads?|desktop|folders?|files?|documents|pictures|recycle|trash|bin|lists?|tasks?|reminders?|"
                      r"memory|chats?|inbox|e?mails?|recordings?|history|saved|drive|laptop|computer|pc|whatsapp)\b")


def clear_text_request(t: str):
    """"delete all the things on Notepad", "clear the text": empty the box you're writing in. Never files or lists."""
    m = CLEAR_TEXT.match(t.strip(" .!?"))
    if not m or NOT_TEXT.search(t) or (not m[1] and not re.search(r"\b(?:text|contents?|writing|written|words)\b", t)):
        return None  # "delete everything" could be anything
    return {"do": "clear_text", "name": (m[1] or "").strip()}


def typing_in(text: str, apps: "Apps"):
    """"start typing on Notepad. We'll meet at ten" -> ("notepad", "We'll meet at ten"), or None."""
    m = START_TYPING.match(text)
    words = m[1].split() if m else []
    for k in range(min(3, len(words)), 0, -1):
        said = " ".join(words[:k]).strip(" .,!?:;")
        found = apps.find(said)
        if found and found[0] in ("app", "command") and sure_app(said, found):
            while k > 1 and norm(words[k - 1]) not in norm(found[1]).split() and \
                    (less := apps.find(" ".join(words[:k - 1]).strip(" .,!?:;"))) and less[2] == found[2]:
                k -= 1  # "Notepad. We": the "We" is what to type
            return norm(found[1]), " ".join(words[k:]).strip()
    return None


# ---- Time ---------------------------------------------------------------------

NUMBERS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty".split())}
NUMBERS.update(thirty=30, forty=40, fifty=50, sixty=60, ninety=90)
TENS = r"(twenty|thirty|forty|fifty)[- ](one|two|three|four|five|six|seven|eight|nine)"
UNIT = r"(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?)"
SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
RELATIVE = re.compile(r"\b(?:in|after|for|within)\s+(?:about\s+|another\s+)?(\d+(?:\.\d+)?)\s*" + UNIT +
                      r"(?:\s*(?:and\s+)?(\d+)\s*" + UNIT + r")?(?:\s+from now)?\b")
FROM_NOW = re.compile(r"\b(\d+(?:\.\d+)?)\s*" + UNIT + r"\s+from now\b")
CLOCK = re.compile(r"\b(?:(?:at|by|around|before)\s+(\d{1,2})(?:[:.](\d{2}))?(?:\s*(am|pm|o'clock))?"
                   r"|(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm))\b|\b(?:at\s+)?(noon|midday|midnight)\b")
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DAY = re.compile(r"\b(?:(tomorrow|today|tonight)|(?:on\s+|next\s+|this\s+)?(" + "|".join(WEEKDAYS) + r"))\b")
PERIOD = re.compile(r"\b(?:this|in the|tomorrow|tonight)?\s*(morning|afternoon|evening|night)\b|\btonight\b")


def digits(t: str) -> str:
    # "at 6 30 am", "6 30 in the morning": Whisper sometimes writes a time with a space instead of a colon
    t = re.sub(r"\b(\d{1,2}) ([0-5]\d)(?=\s*(?:am|pm|o'clock)\b|\s+(?:in the )?(?:morning|afternoon|evening|night|"
               r"tonight|today|tomorrow)\b)", r"\1:\2", t)
    t = re.sub(r"\b(at|by|till|until) (\d{1,2}) ([0-5]\d)\b(?! (?:minutes?|hours?|seconds?|mins?))", r"\1 \2:\3", t)
    t = re.sub(r"\bfor (?=\d{1,2}:\d{2}\b|\d{1,2}\s*(?:am|pm)\b)", "at ", t)  # "an alarm for 6:30" is a time
    t = re.sub(r"\b" + TENS + r"\b", lambda m: str(NUMBERS[m[1]] + NUMBERS[m[2]]), t)
    t = re.sub(r"\b(" + "|".join(NUMBERS) + r")\b", lambda m: str(NUMBERS[m[1]]), t)
    t = re.sub(r"\b(?:half an hour|a half hour|half hour|30 mins)\b", "30 minutes", t)
    t = re.sub(r"\ba quarter (?:of an )?hour\b", "15 minutes", t)
    t = re.sub(r"\b(in|after|for|within) a couple (?:of )?(?=" + UNIT + ")", r"\1 2 ", t)
    t = re.sub(r"\b(in|after|for|within) a few (?=" + UNIT + ")", r"\1 3 ", t)
    t = re.sub(r"\b(in|after|for|within) (?:an?|another)\s+(?=(?:second|minute|hour|day|week)s?\b)", r"\1 1 ", t)
    t = re.sub(r"\b(\d+) and a half (hours?|minutes?)\b", lambda m: f"{int(m[1]) + 0.5:g} {m[2]}", t)
    t = re.sub(r"\b(\d+) (hours?|minutes?) and a half\b", lambda m: f"{int(m[1]) + 0.5:g} {m[2]}", t)
    return t


def when(t: str, now: datetime):
    """When a request means, and the parts of the text that said it. (None, []) if it gives no time."""
    if m := RELATIVE.search(t) or FROM_NOW.search(t):
        seconds = float(m[1]) * SECONDS[m[2][0]]
        if m.lastindex and m.lastindex >= 4 and m[3]:
            seconds += float(m[3]) * SECONDS[m[4][0]]
        return now + timedelta(seconds=seconds), [m.span()]
    spans, day, period, hour, minute, half = [], None, None, None, 0, None
    if m := CLOCK.search(t):
        spans.append(m.span())
        if m[7]:
            hour, half = (0, "am") if m[7] == "midnight" else (12, "pm")
        else:
            hour, minute = int(m[1] or m[4]), int(m[2] or m[5] or 0)
            half = m[3] if m[3] in ("am", "pm") else m[6]
            if hour > 23 or minute > 59:
                return None, []
    if m := DAY.search(t):
        spans.append(m.span())
        day = m[1] or m[2]
    if m := PERIOD.search(t):
        spans.append(m.span())
        period = m[1] or "night"
    if day == "tonight":
        period = period or "night"
    if hour is None and day is None and period is None:
        return None, []

    base = now.date()
    if day == "tomorrow" and now.hour >= 4:  # after midnight, before sleep, "tomorrow" is the coming day
        base += timedelta(days=1)
    elif day in WEEKDAYS:
        base += timedelta(days=(WEEKDAYS.index(day) - now.weekday() - 1) % 7 + 1)
    if hour is None:
        hour = {"morning": 9, "afternoon": 15, "evening": 18, "night": 20}.get(period, 9)
    elif half == "pm" and hour < 12:
        hour += 12
    elif half == "am" and hour == 12:
        hour = 0
    elif half is None and hour <= 12:
        if period in ("afternoon", "evening", "night") and hour < 12:
            hour += 12
        elif period is None and day not in (None, "today") and 1 <= hour <= 6:
            hour += 12  # "tomorrow at 3" is the afternoon
        elif period is None and day in (None, "today"):  # "at 5" is the next five o'clock
            if datetime.combine(base, clock(hour % 12, minute)) <= now and hour < 12:
                hour += 12
    due = datetime.combine(base, clock(hour % 24, minute))
    if due <= now and day in (None, "today", "tonight"):
        due += timedelta(days=1)
    return due, spans


def clock_words(at: datetime) -> str:
    if (at.hour, at.minute) == (12, 0):
        return "noon"
    if (at.hour, at.minute) == (0, 0):
        return "midnight"
    words = num2words(at.hour % 12 or 12)
    if at.minute:
        words += (" oh " if at.minute < 10 else " ") + num2words(at.minute)
    part = ("in the morning" if 4 <= at.hour < 12 else "in the afternoon" if 12 <= at.hour < 17
            else "in the evening" if 17 <= at.hour < 21 else "at night")
    return f"{words} {part}"


def say_when(due: datetime, now: datetime) -> str:
    """How to say a time out loud, in words, so the voice reads it right."""
    left = (due - now).total_seconds()
    if left < 90:
        return f"in {num2words(max(1, round(left)))} seconds" if left < 59.5 else "in a minute"
    if left < 3600:
        return f"in {num2words(round(left / 60))} minutes"
    at = clock_words(due)
    on = f"at {at}" if at not in ("noon", "midnight") else f"at {at}"
    if due.date() == now.date():
        return f"today {on}" if left > 6 * 3600 else on
    if due.date() == now.date() + timedelta(days=1):
        return f"tomorrow {on}"
    if (due.date() - now.date()).days < 7:
        return f"on {due.strftime('%A')} {on}"
    return f"on {due.strftime('%B')} {num2words(due.day, to='ordinal')} {on}"


def show_when(due: datetime, now: datetime) -> str:
    """The same time, written for the screen."""
    hm = due.strftime("%I:%M %p").lstrip("0")
    if due.date() == now.date():
        return f"today at {hm}"
    if due.date() == now.date() + timedelta(days=1):
        return f"tomorrow at {hm}"
    return f"{due.strftime('%a %b')} {due.day} at {hm}"


# ---- Reminders ------------------------------------------------------------------

YOURS = {"me": "you", "my": "your", "mine": "yours", "myself": "yourself", "i": "you", "i'm": "you're",
         "i've": "you've", "i'll": "you'll", "am": "are", "we": "we", "our": "our"}
LEAD = re.compile(r"^.*?\b(?:remind me|(?:set|create|add|make|start|put|keep|schedule)(?: me| up)?(?: a| an| the)?(?: new)?"
                  r"(?: quick)? (?:reminder|timer|alarm))\b")


def yours(text: str) -> str:
    return re.sub(r"\b(?:me|my|mine|myself|i|i'm|i've|i'll)\b", lambda m: YOURS[m[0]], text)


TO_TASKS = re.compile(r"\b(?:put|add|save|keep|write)(?: it| that| this| them)? (?:in|into|to|on|in to) (?:my |the )?"
                      r"(?:tasks?|task list|to-?dos?|to-?do list|list)\b")
REMIND_THAT = re.compile(r"(?:,? ?\b(?:and|so|also|then|please)\b)*,? ?(?:remind me(?: of| about)? (?:that|this|it|of it|"
                         r"about it)\b|" + TO_TASKS.pattern + r")")
CORRECTION = re.compile(r"\b(?:at )?\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm)?,? (?:no|sorry|i mean|actually|not|no no|"
                        r"(?:but |so |and )?(?:i (?:have|want|need|would like) to |let's |please |can you |you can )?"
                        r"(?:modify|change|move|shift|update|edit|make)(?: it| that| this| the time| the alarm)?"
                        r"(?:,? (?:and|to))?(?: (?:do|make it|set it|keep it|put it))?(?: (?:to|for|at))?)"
                        r"(?:,? (?:like|sorry|i mean|actually))?,? (?=(?:at |like )?\d)")


def tidy_request(t: str) -> tuple:
    """A spoken reminder as people say it: "tomorrow I have an interview at 10:30, remind me that and put it in
    tasks" -> ("tomorrow i have an interview at 10:30", True: also a task). Self-corrections keep the last time:
    "at 2, no like 1:30" -> "at 1:30"."""
    also_task = bool(TO_TASKS.search(t))
    if REMIND_THAT.search(t) and not re.match(r"\s*(?:please )?remind me (?:of |about )?(?:that|this|it)\b\s*$", t):
        t = REMIND_THAT.sub(" ", t)
    t = CORRECTION.sub(lambda m: "at " if m[0].startswith("at ") else "", t)  # keep the "at" for the new time
    t = re.sub(r"\blike (?=\d)", "", t)
    return re.sub(r"\s+", " ", t).strip(" ,."), also_task


def plan_reminder(text: str, now: datetime, same_day_as: datetime = None) -> dict:
    """{"due", "task", "link"}: what to remind you of and when. due is None when no time was given.
    same_day_as: for "and also at 1:30 I have another one" right after a reminder for tomorrow."""
    t, also_task = tidy_request(digits(clean(text)))
    due, spans = when(t, now)
    if due and same_day_as and not DAY.search(t):
        due = datetime.combine(same_day_as.date(), due.time())
    keep = [True] * len(t)
    for a, b in spans:  # the parts can overlap: "tomorrow" and "tomorrow morning"
        keep[a:b] = [False] * (b - a)
    t = "".join(c if k else " " for c, k in zip(t, keep))
    timer = bool(re.search(r"\b(timer|alarm)\b", t))
    t = LEAD.sub("", t)
    t = re.sub(r"\b(please|thanks|thank you)\b", "", t)
    t = re.sub(r"\s+", " ", t).strip(" ,.!?")
    t = re.sub(r"\s+(?:at|in|on|by|for|from now)$", "", t)
    t = re.sub(r"^(?:at|in|on|by|for|from now)$", "", t)  # "set an alarm for 6:30": no task, just the alarm
    link = ""
    if m := re.match(r"(to|that|about|of|for|so that|so)\s+", t):
        link, t = {"of": "about", "for": "about", "so that": "that", "so": "that"}.get(m[1], m[1]), t[m.end():]
    t = re.sub(r"^(?:(?:so|and|also|okay|ok|well|like|then|um|uh)\b,? ?)+", "", t)
    # "I (can/will) have an interview with X" -> about your interview with X
    if m := re.match(r"(?:i|we) (?:can |will |'ll |am going to |have got |got |'ve got )?(?:have|has|got) "
                     r"(?:1|one|an?|another|my|the|our) (.+)", t):
        t, link = "your " + m[1], "about"
    t = yours(t.strip(" ,.!?"))
    if t and not link:
        link = "about" if re.match(r"(the|your|a|an|our|this|that)\b", t) else "to"
    return {"due": due, "task": t, "link": link, "timer": timer and not t, "also_task": also_task, "said": text}


TIME_SAID = re.compile(r"\b\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm)\b|\b(?:at|by) \d{1,2}(?:[:.]\d{2})?\b|\b\d{1,2}:\d{2}\b")


def unsure(plan: dict, now: datetime) -> str:
    """Why this reminder should be read back before it's saved, or "" if it's clear. A wrong alarm is worse
    than one extra question: "Just to check: wake up, at seven in the morning. Shall I set it?"."""
    said = digits(clean(plan.get("said") or ""))
    task = plan.get("task") or ""
    if re.search(r"\btomorrow\b", said) and now.hour < 4:
        return "late"  # "tomorrow" after midnight: the day after you wake up, or the day after that?
    if len({m[0].replace(".", ":") for m in TIME_SAID.finditer(said)}) > 1:
        return "times"  # two times in one breath: "at 6:30 but make it 7"
    if len(task.split()) > 8:
        return "long"  # a long label is often a whole sentence that wasn't meant for the reminder
    if re.search(r"\d|\b(?:am|pm|o'clock|alarm|reminder|remind)\b", task):
        return "leftover"  # a time or a request left in the label: something wasn't understood
    return ""


def is_noise(text: str, seconds: float) -> bool:
    """What Whisper writes when it hears only noise: "Thank you.", or "Thank you. Thank you. Thank you."."""
    parts = {clean(p) for p in re.split(r"[.!?,]+", text) if p.strip()}
    if not parts or not parts <= PHANTOMS:
        return bool(re.search(r"enjoyed this video|thanks for watching|like and subscribe", text, re.I))
    return seconds < 2.5 or (len(parts) == 1 and len(text) > 12)


def describe(r: dict) -> str:
    """"to call your mom", "about the meeting", or "" for a plain timer."""
    return f"{r['link']} {r['task']}".strip() if r.get("task") else ""


class Reminders:
    """Reminders, kept in reminders.json so they survive a restart."""

    def __init__(self, path: Path = ROOT / "reminders.json"):
        self.path, self.lock = path, threading.Lock()
        try:
            self.items = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.items = []

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def add(self, plan: dict, now: datetime) -> dict:
        r = {"id": uuid.uuid4().hex[:8], "due": plan["due"].isoformat(timespec="seconds"), "task": plan["task"],
             "link": plan["link"], "made": now.isoformat(timespec="seconds")}
        if plan.get("timer") or not plan["task"]:
            r["timer"] = round((plan["due"] - now).total_seconds())
        with self.lock:
            self.items.append(r)
            self.items.sort(key=lambda x: x["due"])
            self._save()
        return r

    def remove(self, ids):
        with self.lock:
            self.items = [r for r in self.items if r["id"] not in set(ids)]
            self._save()

    def upcoming(self) -> list:
        with self.lock:
            return list(self.items)

    def due(self, now: datetime) -> list:
        with self.lock:
            return [r for r in self.items if datetime.fromisoformat(r["due"]) <= now]

    def pick(self, text: str) -> list:
        """The reminders a cancel request is about."""
        items = self.upcoming()
        t = clean(text)
        if re.search(r"\b(all|every|everything)\b", t) or (re.search(r"\breminders\b", t) and
                                                           not re.search(r"\b(to|about|for)\b", t)):
            return items
        if re.search(r"\b(timer|alarm)s?\b", t):
            timers = [r for r in items if "timer" in r]
            if timers:
                return timers if re.search(r"\b(timers|alarms)\b", t) else timers[-1:]
        if re.search(r"\b(last|latest|that|this|it)\b", t) and len(t.split()) <= 6 and items:
            return [max(items, key=lambda r: r["made"])]
        said = set(yours(re.sub(r"\b(cancel|delete|remove|clear|stop|forget|the|my|a|reminder|reminders|to|about|for"
                                r"|please|that|turn off|get rid of|of|caramel|maya)\b", " ", t)).split())
        scored = [(len(said & set(r["task"].split())), r) for r in items]
        scored = [s for s in scored if s[0]]
        if scored:
            return [max(scored, key=lambda s: s[0])[1]]
        return items if len(items) == 1 else []


def reminder_words(r: dict, missed_by: float = 0) -> tuple:
    """(what to say, what to show) when a reminder goes off."""
    if "timer" in r and not r.get("task"):
        length = r["timer"]
        spoken = (f"{num2words(round(length / 60))} minute" if length >= 60 else f"{num2words(length)} second")
        say, show = f"Time's up. Your {spoken} timer is done.", "Time's up"
    elif r["link"] == "to":
        say, show = f"It's time to {r['task']}.", r["task"][:1].upper() + r["task"][1:]
    else:
        say = f"Here's your reminder {describe(r)}." if r["link"] == "about" else f"A reminder {describe(r)}."
        show = r["task"][:1].upper() + r["task"][1:]
    if missed_by > 120:
        say = f"While I was off, you missed a reminder. {say}"
    return say, show


def welcome_words(name: str, now: datetime, items: list, back: bool = False, todo: list = (),
                  say_name: str = None) -> tuple:
    """(sentences to say, text to show) for the hello after you sign in, or come back to the laptop."""
    hello = "Good morning" if 4 <= now.hour < 12 else "Good afternoon" if now.hour < 17 else "Good evening"
    if now.hour < 4:
        hello = "Hi"
    if back:
        hello = "Welcome back"
    who = f", {name}" if name else ""
    spoken_who = f", {say_name or name}" if name else ""  # spelled so the voice says it right
    day = f"{now.strftime('%A')}, {now.strftime('%B')} {num2words(now.day, to='ordinal')}"
    said = [f"{hello}{spoken_who}! It's {day}, and the time is {clock_words(now)}."]
    shown = [f"{hello}{who}!", f"{now.strftime('%A, %B')} {now.day}, {now.strftime('%I:%M %p').lstrip('0')}"]
    today = [r for r in items if datetime.fromisoformat(r["due"]).date() == now.date()
             and datetime.fromisoformat(r["due"]) > now]
    if today:
        parts = [f"{describe(r) or 'a timer'} {say_when(datetime.fromisoformat(r['due']), now)}" for r in today[:4]]
        listed = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + ", and " + parts[-1]
        count = "one reminder" if len(today) == 1 else f"{num2words(len(today))} reminders"
        said.append(f"You have {count} today: {listed}.")
        shown += [f"{(r['task'] or 'Timer')[:1].upper()}{(r['task'] or 'Timer')[1:]}, "
                  f"{datetime.fromisoformat(r['due']).strftime('%I:%M %p').lstrip('0')}" for r in today[:4]]
    elif not todo:
        said.append("Your day is clear, no reminders yet.")
    if todo:
        names = [i["text"] for i in todo[:5]]
        count = "one task" if len(todo) == 1 else f"{num2words(len(todo))} tasks"
        more = f", and {num2words(len(todo) - 5)} more" if len(todo) > 5 else ""
        said.append(f"You still have {count} left: {spoken_list(names)}{more}.")
        shown += ["Tasks left:"] + [f"• {n[:1].upper()}{n[1:]}" for n in names]
    said.append("I'm right here whenever you need me.")
    return said, "\n".join(shown)


# ---- Volume ---------------------------------------------------------------------

def volume_request(t: str):
    """{"do": "volume", "how": up, down, set, mute, unmute or get, "amount": points} or None."""
    t = digits(t)
    if re.search(r"\bunmute\b|\bturn (?:the )?(?:sound|volume|audio) (?:back )?on\b|\bsound (?:back )?on\b", t):
        return {"do": "volume", "how": "unmute"}
    if re.fullmatch(r"(?:please )?mute(?: (?:the|my|all)?\s*(?:sound|volume|audio|speakers?|it|everything|computer|laptop))?"
                    r"(?: please)?|(?:turn|switch) off (?:the )?(?:sound|audio)", t):
        return {"do": "volume", "how": "mute"}
    loud = r"(volume|sound|audio|louder|quieter|softer|turn it (?:up|down)|turn (?:the )?(?:sound|volume) (?:up|down))"
    if not re.search(r"\b" + loud + r"\b", t):
        return None
    if re.search(r"\b(?:what(?:'s| is) (?:the |my )?(?:volume|sound level)|how (?:loud|high) is|volume level|current volume)\b", t):
        return {"do": "volume", "how": "get"}
    if re.search(r"\b(max|maximum|full|all the way up|100)\b", t):
        return {"do": "volume", "how": "set", "amount": 100}
    if re.search(r"\b(half|halfway)\b", t):
        return {"do": "volume", "how": "set", "amount": 50}
    if re.search(r"\b(zero|minimum|all the way down)\b", t):
        return {"do": "volume", "how": "set", "amount": 0}
    by = re.search(r"\bby (\d{1,3})\b", t)
    step = int(by[1]) if by else 5 if re.search(r"\b(little|bit|slightly|tad)\b", t) else \
        20 if re.search(r"\b(lot|much|way)\b", t) else 10
    down = re.search(r"\b(down|lower|decrease|reduce|quieter|softer|less)\b", t)
    up = re.search(r"\b(up|raise|increase|louder|more|higher|turn it up)\b", t)
    if not by and (m := re.search(r"\b(\d{1,3})\s*(?:percent|%)?", t)) and int(m[1]) <= 100:
        return {"do": "volume", "how": "set", "amount": int(m[1])}
    if down:
        return {"do": "volume", "how": "down", "amount": step}
    if up:
        return {"do": "volume", "how": "up", "amount": step}
    return None  # "what's a good sound system?" is conversation


class Volume:
    """The Windows volume. Sound devices are COM objects, so every call runs on one thread that set COM up."""

    def __init__(self):
        from concurrent.futures import ThreadPoolExecutor
        self.thread = ThreadPoolExecutor(max_workers=1, initializer=lambda: __import__("comtypes").CoInitialize())

    @staticmethod
    def _speakers():
        from pycaw.pycaw import AudioUtilities
        return AudioUtilities.GetSpeakers().EndpointVolume  # the default device now: it may have changed

    def _get(self):
        v = self._speakers()
        return round(v.GetMasterVolumeLevelScalar() * 100), bool(v.GetMute())

    def _set(self, percent: int):
        v = self._speakers()
        v.SetMasterVolumeLevelScalar(max(0, min(100, percent)) / 100, None)
        if percent > 0:
            v.SetMute(0, None)
        return self._get()

    def _mute(self, on: bool):
        self._speakers().SetMute(1 if on else 0, None)
        return self._get()

    def run(self, name: str, *args):
        """A future, for asyncio's wrap_future."""
        return self.thread.submit(getattr(self, "_" + name), *args)


# ---- Closing apps ----------------------------------------------------------------

_descriptions = {}


def describe_exe(path: str) -> str:
    """The name a program gives itself, like "Google Chrome" for chrome.exe."""
    if path not in _descriptions:
        try:
            import win32api
            lang, page = win32api.GetFileVersionInfo(path, "\\VarFileInfo\\Translation")[0]
            _descriptions[path] = win32api.GetFileVersionInfo(
                path, f"\\StringFileInfo\\{lang:04x}{page:04x}\\FileDescription") or ""
        except Exception:
            _descriptions[path] = ""
    return _descriptions[path]


def open_windows() -> list:
    """The app windows you can see: (hwnd, title, exe name, description, window class)."""
    import ctypes
    import psutil
    import win32con
    import win32gui
    import win32process
    found = []

    def each(h, _):
        if not win32gui.IsWindowVisible(h) or win32gui.GetWindow(h, win32con.GW_OWNER):
            return True
        title = win32gui.GetWindowText(h)
        if not title or win32gui.GetWindowLong(h, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOOLWINDOW:
            return True
        cloaked = ctypes.c_int(0)  # hidden by Windows: suspended store apps, other desktops
        ctypes.windll.dwmapi.DwmGetWindowAttribute(h, 14, ctypes.byref(cloaked), 4)
        cls = win32gui.GetClassName(h)
        if cloaked.value or cls in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            return True
        _, pid = win32process.GetWindowThreadProcessId(h)
        if pid == os.getpid():
            return True
        try:
            proc = psutil.Process(pid)
            exe, path = proc.name(), proc.exe()
        except Exception:
            return True
        found.append((h, title, exe, describe_exe(path), cls))
        return True

    win32gui.EnumWindows(each, None)
    return found


BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe"}


def close_tab(said: str) -> str:
    """Close a browser tab by what it shows: "close YouTube". Returns the tab's title, or "" if none matches.
    Runs on the accessibility thread. The tab is picked without moving the mouse, then closed with Ctrl+W."""
    import uiautomation as auto
    import computer
    want = norm(said)
    if len(want) < 3:
        return ""
    for h, title, exe, desc, cls in open_windows():
        if exe.lower() not in BROWSERS:
            continue
        tab = None
        for c, _ in auto.WalkControl(auto.ControlFromHandle(h), maxDepth=12):
            if c.ControlTypeName == "TabItemControl" and want in norm(c.Name or ""):
                tab = c
                break
        if tab is None:
            continue
        name = tab.Name
        try:
            tab.GetSelectionItemPattern().Select()
        except Exception:
            try:
                tab.GetLegacyIAccessiblePattern().DoDefaultAction()
            except Exception:
                continue
        time.sleep(0.3)
        if not computer.bring(h) or want not in norm(computer.title(h)):
            continue  # never press Ctrl+W unless that tab is the one in front
        computer.press(["ctrl", "w"])
        return name
    return ""


def find_windows(said: str, apps: "Apps" = None) -> tuple:
    """(windows to close, the name to say). Matches the program's name, never words inside a page title,
    so "close Notepad" leaves a browser tab about Notepad alone."""
    q = norm(said)
    names = {q, ALIASES.get(q, q)}
    nice = None
    if apps and (hit := apps.find(said)) and hit[0] == "app":
        names.add(norm(hit[1]))
        nice = hit[1]
    hits = []
    for h, title, exe, desc, cls in open_windows():
        if exe.lower() == "explorer.exe" and cls != "CabinetWClass":
            continue
        tail = re.split(r"\s[-\u2013\u2014]\s", title)[-1]
        options = {norm(exe.rsplit(".", 1)[0]), norm(desc), norm(tail)}
        if cls == "ApplicationFrameWindow":  # store apps: the title is the app's name
            options.add(norm(title))
        if cls == "CabinetWClass":
            options.add("file explorer")
        options.discard("")
        if any(n == o or (len(n) > 2 and set(n.split()) <= set(o.split())) for n in names for o in options):
            hits.append(h)
            nice = nice or desc or tail
    return hits, nice or said.strip().title()


def near_window(said: str) -> str:
    """The open app whose name is closest to a misheard one: "Braille" is Brave. "" if none is close."""
    q, best = norm(said), (0.6, "")
    for h, title, exe, desc, cls in open_windows():
        if exe.lower() == "explorer.exe" and cls != "CabinetWClass":
            continue
        for name in {norm(exe.rsplit(".", 1)[0]), norm(desc)} - {""}:
            near = difflib.SequenceMatcher(None, q, name).ratio()
            if q[:1] == name[:1] and near > best[0]:
                best = (near, name.title())
    return best[1]


def close_windows(hwnds: list):
    import win32con
    import win32gui
    for h in hwnds:
        win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)  # the same as clicking X: apps can still ask to save


def window_name(h) -> str:
    """What to call one window when closing it."""
    for w in open_windows():
        if w[0] == h:
            return w[3] or re.split(r"\s[-\u2013\u2014]\s", w[1])[-1]
    return ""


# ---- The task list ---------------------------------------------------------------

LIST = r"(?:tasks?|to-?dos?|to do(?: list)?|todo list|task list|things to do|work list)"
FINISHED_DICTATING = re.compile(r"^(?:no,? )?(?:that's all|that is all|that's it|that is it|that's everything|nothing else|"
                                r"no more|nope|no|done|i'm done|i am done|finished|i'm finished|that's about it|"
                                r"that'll be all|all done|stop|bye|good ?night|thanks?|thank you)\b.{0,30}$"
                                # "that's all" misheard: "that's awesome". No task starts with "that's".
                                r"|^that(?:'s| is)\b.{0,15}$")
LEADS = re.compile(r"^(?:and |so |also |okay |like |such as |(?:the )?(?:first|second|third|fourth|fifth|next|last|"
                   r"another|one more)(?: one| task)?(?: is| that| which is)? |(?:add|put) (?:the )?(?:first|second|third|"
                   r"fourth|fifth|next|another|one more)(?: one| task)?(?: is| that| which is)? |"
                   r"we (?:have|need|want|should|must|gotta) to |we've got to |first(?:ly)?,? |second(?:ly)?,? |third(?:ly)?,? |next,? |then,? |finally,? |"
                   r"lastly,? |number \d+,? |task \d+,? |one more,? |another one,? |tomorrow,? |"
                   r"i (?:need|have|want|should|must|gotta|got|ought) to |i've got to |i'll |i will |to |"
                   r"(?:please )?(?:add|remember|note|write down)(?: that)? )+")


def todo_request(t: str, original: str = ""):
    """Task-list requests: add one, start dictating several, list, cross off, or clear."""
    has_list = re.search(r"\b" + LIST + r"\b", t)
    if m := re.match(r"(?:please )?(?:remove|delete|take|cross|scratch) (.+?) (?:off|out of|from) (?:my |the )?(?:" + LIST +
                     r"|list)\b", t):
        if not re.fullmatch(r"(?:all|everything|every ?thing|all of (?:them|it)|all (?:the )?(?:tasks|items|things))", m[1]):
            return {"do": "todo_done", "text": m[1]}  # "remove buy milk from my tasks": that one task, never all
    if has_list and re.search(r"\b(clear|delete|remove|erase|empty|wipe)\b", t) and \
            re.search(r"\b(all|every|whole|entire|my|the)\b", t) and not re.search(r"\b(?:to|about|called)\b", t):
        return {"do": "todo_clear"}
    if (has_list and re.search(r"\b(what|which|read|tell me|list|show|go over|go through|any|how many|left)\b", t)
            and not re.search(r"\b(add|note|save|write|put|new)\b", t)) or \
            re.search(r"\bwhat (?:do|else do|did) i (?:have|need|still have) to do\b|\bwhat(?:'s| is) left to do\b|"
                      r"\bwhat(?:'s| is| all is)? (?:still )?pending\b|\bpending (?:work|tasks?|things|items)\b|"
                      r"\bwhat work\b.*\b(?:pending|left)\b", t):
        return {"do": "todo_list"}
    generic = re.search(r"\b(?:add|put|save|note|write|jot)(?: down)? (?:some|a few|few|these|the following|"
                        r"a couple of|couple of|my|two|three|four|five|\d+)? ?(?:new |more )?(?:tasks?|things|items|"
                        r"to-?dos?)(?: (?:to|on|in|into) (?:my |the )?(?:task list|to-?do list|todo list|" + LIST +
                        r"|list))?"
                        r"(?:[\s,:.]+(?:like|such as|which are|that are|namely|for example|:)?\s*(.*))?$", t)
    if generic:
        rest = generic[1] or ""
        words = [re.escape(w) for w in re.findall(r"[\w']+", rest)]
        if original and words and (k := re.search(r"\b" + r"\W+".join(words) + r"\b", original, re.I)):
            rest = original[k.start():]  # keep the capitals you said: "Raj"
        items = split_tasks(rest)
        if items:
            return {"do": "todo_add", "items": items}
        return {"do": "todo_dictate"}
    for pattern in (r"\badd (.+?) to (?:my |the )?(?:" + LIST + r"|list)\b",
                    r"\b(?:put|write down|note down|jot down|write|note) (.+?) (?:on|in|to) (?:my |the )?(?:" + LIST +
                    r"|list)\b",
                    r"\b(?:add|new|save|note|create|make) (?:a |another |one more )?(?:task|to-?do)(?: to| that| for| about|:)?\s+(.+)$",
                    r"^(?:remember|don't let me forget|do not let me forget) to (.+)$",
                    r"^(?:and )?(?:one more|another one)(?: (?:you can|can you|please))? add(?: that)? (.+?)"
                    r"(?:,? so (?:that )?you can (?:add|put) (?:it )?(?:in|to) (?:my |the )?(?:tasks?|list))?$"):
        if m := re.search(pattern, t):
            item = clean_task(m[1], original)
            if item:
                return {"do": "todo_add", "items": [item]}
    if has_list and re.search(r"\b(note|write|take|jot|save|add|remember|record|log|tell you|share|give you|"
                              r"list|make|plan|set up)\b", t):
        return {"do": "todo_dictate"}
    if m := re.match(r"^(?:i(?:'ve| have)? (?:just )?(?:finished|completed|done|did)|i'm (?:done|finished) with|"
                     r"(?:done|finished) with|mark|cross off|tick off|check off|scratch|remove|delete)\b\s*(.*)$", t):
        if not re.fullmatch(r"(?:that|it|this|them|those|these)?", m[1]):  # "scratch that" undoes, it names no task
            return {"do": "todo_done", "text": m[1]}
    return None


FILLER = {"first", "firstly", "second", "secondly", "third", "next", "then", "finally", "lastly", "okay", "so", "and",
          "also", "tomorrow", "today", "um", "uh"}


def clean_task(text: str, original: str = "") -> str:
    text = LEADS.sub("", text.strip(" ,.!?"))
    text = re.sub(r"\s+(?:like|and|so|um|uh)$", "", text)
    text = re.sub(r"\s+(?:to|on|in) (?:my |the )?" + LIST + r"$|\s+please$", "", text).strip(" ,.!?")
    if text in FILLER:
        return ""
    words = [re.escape(w) for w in re.findall(r"[\w']+", text)]
    if original and words and (m := re.search(r"\b" + r"\W+".join(words) + r"\b", original, re.I)):
        text = original[m.start():m.end()]  # keep the capitals you said: "Raj", not "raj"
    text = re.sub(r"\b(?:me|my|mine|myself|i|i'm|i've|i'll)\b", lambda m: YOURS[m[0].lower()], text, flags=re.I)
    return text[:1].lower() + text[1:] if text[:2] != "I " else text


def split_tasks(text: str) -> list:
    """One spoken breath can hold several tasks: "call the bank, then finish the report and also buy milk"."""
    t = clean(text)
    parts = re.split(r"[.;!?]\s+|,?\s+(?:and )?(?:the )?(?:first|second|third|fourth|fifth|next|last|another|"
                     r"number (?:one|two|three|four|five|\d))(?: one| task| thing)?(?: is| would be| will be)?(?: to)?"
                     r"[:,]?\s+|"
                     r",?\s+(?:and then|and also|also|then|after that|plus|and after that)\s+|"
                     r",\s+(?:and\s+)?(?=(?:i (?:need|have|want|should|must)|call|buy|finish|send|email|pay|book|"
                     r"clean|go|get|write|study|fix|check|reply|make|meet|pick|submit|prepare|read|watch|order|"
                     r"text|message|cook|wash|visit|start|complete|review|update|learn|practice|do)\b)", t)
    return [p for p in (clean_task(p, text) for p in parts) if len(p) > 2]


def spoken_list(items: list) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + ", and " + items[-1]


STOP = {"the", "a", "an", "to", "my", "your", "of", "for", "and", "with", "on", "in", "at", "task", "tasks", "it",
        "that", "this", "one", "done", "as", "from", "list", "i", "is", "about"}


class TodoList:
    """Tasks you tell Maya, kept in todo.json until you say they are done."""

    def __init__(self, path: Path = ROOT / "todo.json"):
        self.path, self.lock = path, threading.Lock()
        try:
            self.items = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.items = []

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def add(self, texts: list, now: datetime) -> list:
        with self.lock:
            have = {norm(i["text"]) for i in self.items}
            new = [{"id": uuid.uuid4().hex[:8], "text": x, "added": now.isoformat(timespec="seconds")}
                   for x in texts if norm(x) not in have]
            self.items += new
            self._save()
        return new

    def remove(self, ids):
        with self.lock:
            self.items = [i for i in self.items if i["id"] not in set(ids)]
            self._save()

    def open_items(self) -> list:
        with self.lock:
            return list(self.items)

    def pick(self, said: str):
        """The task you mean by "the report one", or None."""
        words = {w for w in norm(yours(said)).split() if w not in STOP and len(w) > 2}
        best = None
        for item in self.open_items():
            have = {w for w in norm(item["text"]).split() if w not in STOP}
            # "report" also matches "reports", and "bank" matches "banking"
            score = sum(any(h.startswith(w) or w.startswith(h) for h in have if len(h) > 2) for w in words)
            if score and (best is None or score > best[0]):
                best = (score, item)
        return best[1] if best else None


# ---- The app in front: shortcuts, typing, reading, clicking ------------------------------

THIS = r"(?:this|that|it|the screen|my screen|this page|the page|this window|this error|the error|this email|" \
       r"this message|this document|this article|this code|this text|the selected text|the selection|what's on " \
       r"(?:my|the) screen|what i copied|what i've copied|my clipboard|the clipboard|the copied text)"
CLIP = re.compile(r"\b(?:what i copied|what i've copied|what i just copied|my clipboard|the clipboard|copied text)\b")
SHORTCUTS = [  # (what you say, keys, what the panel shows)
    (r"(?:now )?(?:minimi[sz]e|hide) (?:all|every|everything|all the|all my)(?: the)?(?: (?:screens?|windows?|apps?|tabs?))?"
     r"|show (?:me )?(?:the |my )?desktop|go to (?:the |my )?desktop|clear (?:the |my )?screen", ["win", "d"], "Showed the desktop"),
    (r"(?:open |make |start )?(?:a )?new tab", ["ctrl", "t"], "New tab"),
    (r"close (?:this |the |that )?tab", ["ctrl", "w"], "Closed the tab"),
    (r"(?:reopen|bring back|restore|undo close) (?:the |that |my )?(?:last |closed )*tab", ["ctrl", "shift", "t"],
     "Reopened the tab"),
    (r"(?:next|switch) tab|go to the next tab", ["ctrl", "tab"], "Next tab"),
    (r"(?:previous|last) tab|go to the previous tab", ["ctrl", "shift", "tab"], "Previous tab"),
    (r"(?:open )?(?:a )?new window", ["ctrl", "n"], "New window"),
    (r"(?:open )?(?:a )?(?:new )?(?:private|incognito) window", ["ctrl", "shift", "n"], "Private window"),
    (r"save(?: this| it| that| the file| my work| everything)?", ["ctrl", "s"], "Saved"),
    (r"undo(?: that| it| the last thing)?", ["ctrl", "z"], "Undone"),
    (r"redo(?: that| it)?", ["ctrl", "y"], "Redone"),
    (r"select (?:all|everything)(?: of it)?", ["ctrl", "a"], "Selected everything"),
    (r"copy(?: this| that| it)?", ["ctrl", "c"], "Copied"),
    (r"paste(?: it| that| this| here)?", ["ctrl", "v"], "Pasted"),
    (r"cut(?: this| that| it)", ["ctrl", "x"], "Cut"),
    (r"refresh(?: (?:the|this) page)?|reload(?: (?:the|this) page)?", ["f5"], "Refreshed"),
    (r"go back(?: a page)?|previous page", ["alt", "left"], "Back"),
    (r"go forward(?: a page)?|next page", ["alt", "right"], "Forward"),
    (r"scroll down(?: a bit)?|page down", ["pagedown"], "Scrolled down"),
    (r"scroll up(?: a bit)?|page up", ["pageup"], "Scrolled up"),
    (r"(?:go to |scroll to )?(?:the )?top(?: of the page)?", ["ctrl", "home"], "Top"),
    (r"(?:go to |scroll to )?(?:the )?bottom(?: of the page)?", ["ctrl", "end"], "Bottom"),
    (r"zoom in", ["ctrl", "="], "Zoomed in"),
    (r"zoom out", ["ctrl", "-"], "Zoomed out"),
    (r"reset (?:the )?zoom|normal size|actual size", ["ctrl", "0"], "Zoom reset"),
    (r"(?:go |make it |make this )?full ?screen|exit full ?screen", ["f11"], "Full screen"),
    (r"print(?: this| it| the page)?", ["ctrl", "p"], "Print"),
    (r"(?:take a |take )?screenshot|snip(?: the screen)?|screen ?shot", ["win", "shift", "s"], "Screenshot"),
    (r"show (?:me )?(?:the |my )?desktop|minimi[sz]e (?:everything|all(?: (?:the )?windows)?)|hide (?:everything|all windows)",
     ["win", "d"], "Desktop"),
    (r"snap (?:this |it |the window )?(?:to (?:the )?)?left|move (?:this|it) (?:to the )?left", ["win", "left"],
     "Snapped left"),
    (r"snap (?:this |it |the window )?(?:to (?:the )?)?right|move (?:this|it) (?:to the )?right", ["win", "right"],
     "Snapped right"),
    (r"(?:show |open )?(?:all (?:my )?windows|task view)", ["win", "tab"], "Task view"),
    (r"lock (?:the |my )?(?:computer|screen|laptop|pc)", ["win", "l"], "Locked"),
    (r"(?:open )?(?:the )?emoji(?: picker| panel| keyboard)?", ["win", "."], "Emoji"),
]
KEY_NAMES = {"enter": "enter", "return": "enter", "tab": "tab", "escape": "escape", "esc": "escape",
             "space": "space", "spacebar": "space", "backspace": "backspace", "delete": "delete", "up": "up",
             "down": "down", "left": "left", "right": "right", "home": "home", "end": "end",
             "page up": "pageup", "page down": "pagedown", "up arrow": "up", "down arrow": "down",
             "left arrow": "left", "right arrow": "right"}
KEY_NAMES.update({f"f{i}": f"f{i}" for i in range(1, 13)})
MEDIA = [(r"(?:play|resume|pause|unpause)(?: the| my)?(?: music| song| video| track| playback| it| this| that)?|"
          r"(?:play|start) (?:some |my )?music|(?:stop|pause|unpause|resume) (?:(?:the|this|that|my) )?(?:music|song|video|youtube)(?: (?:on|in) (?:youtube|spotify|chrome|brave))?|"
          r"(?:let's |i'm going to |now )?(?:start|restart|continue) (?:the |my |this )?(?:video|song|music)",
          "play_pause", "Play / pause"),
         (r"(?:next|skip)(?: this| the)?(?: song| track| video)?|skip it|play the next (?:song|track|video)",
          "next", "Next track"),
         (r"(?:previous|last|go back a) (?:song|track|video)|play the (?:previous|last) (?:song|track|video)",
          "previous", "Previous track")]
REWRITE = re.compile(r"^(make|rewrite|rephrase|reword|fix|correct|improve|shorten|lengthen|polish|proofread|"
                     r"simplify|convert|turn|clean up|tidy up|format)\s+(?:the (?:grammar|spelling) (?:in|of) )?" + THIS +
                     r"\b")
ASK = re.compile(r"^(?:summari[sz]e|explain|describe|translate|what(?:'s| does| is| do| are)|"
                 r"tell me (?:about|what)|help me (?:with|understand)|how (?:do|can|should) i|why|is there|"
                 r"are there|can you (?:explain|summari[sz]e|tell me|read)|give me|who|when|where|which|check)\b")
READ = re.compile(r"^(?:read|read out|read aloud|read me)(?: out)?\s*(?:" + THIS + r")?(?: out| aloud| to me| for me)?$")


def _from_original(original: str, after: str) -> str:
    """The words after a command word, with the capitals and punctuation you said."""
    m = re.search(r"\b" + after + r"\b[\s:,.-]*", original, re.I)
    return original[m.end():].strip() if m else ""


# "summarize" and how Whisper mishears it
SUMMARY = re.compile(r"\b(?:summari[sz]e|summeri[sz]e|sumari[sz]e|tumori[sz]e|summary|sum (?:it |this |that )?up)\b")
SEEN = re.compile(r"\b(?:this|that|it|screen|page|window|tab|article|email|document|text|selection|seeing|looking at)\b")


# Questions only eyes can answer: pictures, charts, colours, icons. These go to the vision model.
VISUAL = re.compile(r"\b(?:pictures?|images?|photos?|pics?|charts?|graphs?|diagrams?|plots?|maps?|colou?rs?|icons?|"
                    r"logos?|drawings?|screenshots?|looks? like|design|layout|font|picture of|thumbnail)\b")
LOOK = re.compile(r"^(?:look at|have a look at|take a look at|check out|see|look) (?:at )?(?:my |the |this |that )?"
                  r"(?:screen|window|page|picture|image|photo|chart|graph|diagram|this|that|it)\b"
                  r"|^what (?:do|can) you see\b|^(?:can|do) you see (?:my screen|this|that|the screen|it)\b"
                  r"|^describe (?:my|the|this) screen\b")
SCREEN_REF = re.compile(r"\b(?:this|that|these|those|here|screen|window|page|button|icon|on the left|on the right|"
                        r"at the top|at the bottom)\b")


# "type some essay about AI" asks for new writing; "type hello" gives the words themselves
COMPOSE = re.compile(r"(type|write|draft|compose)(?: me| down| out| up)?\s+((?:an?|some)\s+(?:[\w-]+\s+){0,2}?"
                     r"(?:essay|paragraph|article|story|poem|letter|e-?mail|speech|application|introduction|report|"
                     r"caption|blog|post|review|script|lines|sentences|points)s?\s+(?:about|on|for|to|describing|"
                     r"explaining|saying|asking|of)\s+.+)")
COMPOSE_IN = re.compile(r"\s+(?:in|into|on)\s+(?:my |the |a |ms |microsoft )?(notepad|word|wordpad|google docs)$")


def open_and_type(text: str):
    """ "open notepad and type hello" -> ["open notepad", "type hello"], or None. """
    m = re.search(r"\b(?:open|launch|start)\s+(?:up\s+)?([\w ]{2,30}?),?\s+(?:and|then)\s+(?:then\s+)?(?:type|write)[\s,:]+(.+)",
                  text, re.I | re.S)
    return [f"open {m[1]}", f"type {m[2].strip()}"] if m else None


def computer_request(t: str, original: str = ""):
    core = re.sub(r"^(?:(?:so|okay|ok|and|now|hey|well|um|uh|i will|i'll|let's|lets|then)[, ]+)*", "", t)
    core = re.sub(r"^" + POLITE, "", core)
    core = re.sub(r"\s+(?:please|for me|now|right now|real quick|quickly)$", "", core).strip(" .,!?")
    if m := re.fullmatch(r"(?:start |begin |turn on )?(?:dictation|dictating|voice typing|typing mode)|"
                         r"(?:start|begin) typing(?: for me| here| now| in here)*|take dictation|type (?:what|everything) i say", core):
        return {"do": "type_mode"}
    if m := COMPOSE.fullmatch(core):
        app = COMPOSE_IN.search(m[2])
        return {"do": "compose", "what": COMPOSE_IN.sub("", m[2]), "app": app[1] if app else "", "typed": m[1] == "type"}
    if re.match(r"type\b", core):
        text = _from_original(original, "type")
        text = re.sub(r"^(?:out|in|this|the following|that)\b[\s:,]*", "", text, flags=re.I)
        if text:
            return {"do": "type", "text": text}
    if m := re.fullmatch(r"press (?:the )?(.+?)(?: key| button)?", core):
        if m[1] in KEY_NAMES:
            return {"do": "keys", "keys": [KEY_NAMES[m[1]]], "label": f"Pressed {m[1]}"}
        # "press ctrl+t", "press control shift t", "press alt tab": a shortcut said key by key
        parts = re.split(r"\s*(?:\+|\bplus\b|\s)\s*", m[1].strip())
        mods = {"ctrl": "ctrl", "control": "ctrl", "alt": "alt", "shift": "shift", "win": "win", "windows": "win"}
        if 2 <= len(parts) <= 4 and all(p in mods for p in parts[:-1]) and \
                (parts[-1] in KEY_NAMES or re.fullmatch(r"[a-z0-9]", parts[-1])):
            keys = [mods[p] for p in parts[:-1]] + [KEY_NAMES.get(parts[-1], parts[-1])]
            return {"do": "keys", "keys": keys, "label": "Pressed " + "+".join(keys)}
    for pattern, keys, label in SHORTCUTS:
        if re.fullmatch(pattern, core):
            return {"do": "keys", "keys": keys, "label": label}
    for pattern, key, label in MEDIA:
        if re.fullmatch(pattern, core):
            return {"do": "media", "key": key, "label": label}
    if m := re.fullmatch(r"(minimi[sz]e|maximi[sz]e|restore)(?: (?:this|it|that|the|this) ?(?:window|app)?)?", core):
        return {"do": "window", "how": "minimize" if m[1].startswith("mini") else
                "maximize" if m[1].startswith("maxi") else "restore"}
    if m := re.fullmatch(r"(?:switch|go|change) (?:to|over to|back to) (.+?)(?: window| app)?", core):
        if not re.fullmatch(r"(?:the )?(?:top|bottom|next tab|previous tab|sleep)", m[1]):
            return {"do": "switch", "name": re.sub(r"^(?:the|my)\s+", "", m[1])}
    if m := re.fullmatch(r"(?:search|google|look up|search the web for|search google for|google search) (?:for )?(.+)",
                         core):
        return {"do": "web", "query": _from_original(original, r"(?:for|google|up)") or m[1]}
    if m := re.fullmatch(r"find (.+?)(?: on (?:this|the) page| in (?:this|the) (?:page|document|file))", core) or \
            re.fullmatch(r"(?:find|search) (?:on|in) (?:this|the) page for (.+)", core):
        return {"do": "find", "text": m[1]}
    if CLIP.search(core) and re.search(r"^(?:read|what(?:'s| is) (?:on|in)|what did i copy|tell me)", core) \
            and not ASK.match(core.replace("what is on", "").replace("what's on", "")):
        return {"do": "screen", "how": "read", "source": "clipboard", "request": original}
    if re.search(r"\bwhat (?:am i|i am|i'm) (?:doing|looking at|working on)(?: (?:right )?now)?\b", core) and \
            re.search(r"\b(?:can you see|do you see|see and tell|look and tell|look at|on (?:my|the) screen)\b", core):
        return {"do": "look", "request": original}
    if LOOK.match(core) or (VISUAL.search(core) and SCREEN_REF.search(core) and (
            ASK.match(core) or re.match(r"(?:is there|are there|how many|which|where|does|do you|can you|tell me|"
                                        r"what colou?r|what kind)\b", core))):
        return {"do": "look", "request": original}
    if READ.fullmatch(core):
        return {"do": "screen", "how": "read", "source": "clipboard" if CLIP.search(core) else "auto",
                "request": original}
    if SUMMARY.search(core) and (SEEN.search(core) or CLIP.search(core) or len(core.split()) <= 3):
        return {"do": "screen", "how": "ask", "source": "clipboard" if CLIP.search(core) else "auto",
                "request": original if re.search(r"summar|sum up", core) else "Summarize this."}
    if REWRITE.match(core):
        return {"do": "screen", "how": "rewrite", "source": "clipboard" if CLIP.search(core) else "auto",
                "request": original}
    if re.fullmatch(r"what am i (?:looking at|seeing)|what(?:'s| is) (?:on|in front of me)", core):
        return {"do": "screen", "how": "ask", "source": "auto", "request": original}
    refs = re.findall(r"\b" + THIS + r"\b", core)  # a bare "it" ("why does it rain") isn't about the screen
    about = any(r != "it" for r in refs) or (refs and re.match(r"(?:summari[sz]e|explain|describe|translate|check)\b",
                                                                core))
    if ASK.match(core) and about and not re.search(r"\b(?:it's|it is)\b", core):
        return {"do": "screen", "how": "translate" if core.startswith("translate") else "ask", "source": "clipboard" if CLIP.search(core) else "auto",
                "request": original}
    if m := re.fullmatch(r"(click|tap|hit|press|push|select|choose) (?:on )?(?:the )?(.+?)"
                         r"(?: button| link| tab| option| menu| item| box| icon)?", core):
        m = [m[0], m[2], m[1]]
        if re.search(r",|\bthen\b|\band (?:press|type|copy|paste|make|click|open|send)\b", m[1]):
            return None  # "press end, then type see you soon": several steps, not one button
        if m[1] not in KEY_NAMES or m[2] in ("click", "tap"):  # "press delete" is the key, "click delete" the button
            what = re.sub(r"^(?:click|tap|hit|press|push|select|choose) (?:on )?", "", core)
            return {"do": "click", "name": m[1], "what": what}
    return None


# ---- Steps in a row: "open Chrome and search for flights to Goa" -------------------------------

STEP_SPLIT = re.compile(r"\s*[,.;]\s*(?:and\s+)?(?:then\s+)?|\s+and then\s+|\s+then\s+|\s+after that\s+|\s+and\s+",
                        re.I)
NO_SPLIT = {"remind", "list", "cancel", "todo_add", "todo_dictate", "todo_done", "todo_clear", "todo_list",
            "remember", "forget", "type", "type_mode", "web"}


def steps(text: str):
    """The steps of a request that asks for several things, or None. Each step must be a request Maya
    knows on its own, so "search for salt and pepper" stays one search."""
    if understand(text)["do"] in NO_SPLIT or "mail" in understand(text):
        return None
    parts = [p.strip() for p in STEP_SPLIT.split(text.strip(" .!?")) if p and p.strip(" ,.")]
    while parts and re.fullmatch(r"(?:okay|ok|so|yeah|yes|now|and|then|well|please|um+|uh+)(?: (?:okay|so|now|then))?", parts[0], re.I):
        parts = parts[1:]  # "Okay, close Files and close Chrome"
    if len(parts) < 2 or len(parts) > 6:
        return None
    if any(understand(p)["do"] == "chat" for p in parts):
        return None
    if re.search(r"whatsapp$", parts[0], re.I) and understand(text)["do"] == "wa_send":
        return None  # "open WhatsApp and message Sam that...": sending does the opening
    return parts


# ---- Finding files, with the Windows search index ---------------------------------------------

KINDS = {"pdf": [".pdf"], "word": [".doc", ".docx"], "doc": [".doc", ".docx"], "excel": [".xls", ".xlsx", ".csv"],
         "spreadsheet": [".xls", ".xlsx", ".csv"], "sheet": [".xls", ".xlsx", ".csv"],
         "powerpoint": [".ppt", ".pptx"], "presentation": [".ppt", ".pptx"], "slides": [".ppt", ".pptx"],
         "deck": [".ppt", ".pptx"], "photo": [".png", ".jpg", ".jpeg", ".heic", ".webp"],
         "picture": [".png", ".jpg", ".jpeg", ".heic", ".webp"], "image": [".png", ".jpg", ".jpeg", ".heic", ".webp"],
         "screenshot": [".png", ".jpg"], "video": [".mp4", ".mov", ".mkv", ".avi", ".webm"],
         "recording": [".mp4", ".m4a", ".wav", ".mp3", ".webm"], "song": [".mp3", ".m4a", ".wav", ".flac"],
         "music": [".mp3", ".m4a", ".wav", ".flac"], "zip": [".zip", ".rar", ".7z"], "text": [".txt", ".md"],
         "note": [".txt", ".md"], "notebook": [".ipynb"]}
FILE_CUE = re.compile(r"\b(?:files?|documents?|docs?|folders?|" + "|".join(k + "s?" for k in KINDS) +
                      r"|i (?:edited|saved|downloaded|wrote|made|created|modified|worked on|opened|got|sent)|"
                      r"downloaded|yesterday|last (?:week|month)|this week|today)\b")
FILE_VERB = re.compile(r"^" + POLITE + r"(find|locate|look for|search (?:for|my (?:computer|laptop|files) for)|"
                       r"where(?:'s| is| are| did i (?:put|save|keep))|show me|get me|pull up|open|bring up)\s+(.+)$")
FILE_STOP = set("""my the a an that this which i you me it its of in on from for to with by and or called named
    edited saved downloaded wrote made created modified worked opened got sent file files document documents doc docs
    yesterday today last week month this recent latest newest new old please computer laptop all some any
    folder folders put keep is are was were""".split())


def file_request(t: str):
    m = FILE_VERB.match(t)
    if not m or re.search(r"\b(?:on|in) (?:this|the) (?:page|tab|site|website|window)\b", m[2]):
        return None
    verb, rest = m[1], m[2].strip(" .?!")
    finder = verb.startswith(("find", "locate", "look", "search", "where"))
    if not FILE_CUE.search(rest) and not (finder and re.match(r"(?:my|the) ", rest)):
        return None
    exts = sorted({e for k, v in KINDS.items() if re.search(r"\b" + k + r"s?\b", rest) for e in v})
    since = until = None
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    if re.search(r"\byesterday\b", rest):
        since, until = today - timedelta(days=1), today
    elif re.search(r"\btoday\b", rest):
        since = today
    elif re.search(r"\b(?:last|this) week\b", rest):
        since = today - timedelta(days=7)
    elif re.search(r"\blast month\b", rest):
        since = today - timedelta(days=31)
    words = [w for w in re.findall(r"[a-z0-9][a-z0-9'_-]*", rest) if w not in FILE_STOP and
             not any(re.fullmatch(k + "s?", w) for k in KINDS)]
    words = [w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w for w in words]
    if not words and not exts and not since:
        return None
    return {"do": "file", "words": words[:4], "exts": exts, "since": since, "until": until,
            "open": verb in ("open", "pull up", "bring up"), "label": rest}


SKIP_PATHS = ["\\AppData\\", "\\miniconda3\\", "\\anaconda3\\", "\\site-packages\\", "\\node_modules\\",
              "\\.git\\", "\\__pycache__\\", "\\.cache\\", "\\.vscode\\", "\\.claude\\", "\\.antigravity",
              "\\.conda\\", "\\.ollama\\", "\\$Recycle.Bin\\"]
SKIP_EXTS = {".pyc", ".dll", ".lnk", ".tmp", ".log", ".json", ".py", ".js", ".ts", ".map", ".lock", ".ini", ".dat",
             ".db", ".sys", ".bin", ".pak", ".manifest", ".cache", ".etl", ".h", ".c", ".cpp", ".pyi", ".toml"}


def search_files(words: list, exts: list = (), since=None, until=None, limit: int = 5,
                 contents: bool = True) -> list:
    """[(path, modified)] newest first, from the Windows search index: instant and offline."""
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()
    try:
        conn = win32com.client.Dispatch("ADODB.Connection")
        conn.Open("Provider=Search.CollatorDSO;Extended Properties='Application=Windows';")
        q = lambda v: v.replace("'", "''")  # noqa: E731
        where = [f"SCOPE='file:{Path.home().as_posix()}'"]
        where += [f"NOT System.ItemPathDisplay LIKE '%{q(p)}%'" for p in SKIP_PATHS]
        if exts:
            where.append("(" + " OR ".join(f"System.FileExtension = '{e}'" for e in exts) + ")")
        if since:
            where.append(f"System.DateModified >= '{since.astimezone(timezone.utc):%Y/%m/%d %H:%M:%S}'")
        if until:
            where.append(f"System.DateModified < '{until.astimezone(timezone.utc):%Y/%m/%d %H:%M:%S}'")

        def run(extra):
            rs = win32com.client.Dispatch("ADODB.Recordset")
            rs.Open("SELECT TOP 60 System.ItemPathDisplay, System.DateModified FROM SystemIndex WHERE " +
                    " AND ".join(where + extra) + " ORDER BY System.DateModified DESC", conn)
            found = []
            while not rs.EOF:
                path, when = rs.Fields.Item(0).Value, rs.Fields.Item(1).Value
                if path and Path(path).suffix.lower() not in SKIP_EXTS:
                    found.append((path, when.astimezone().replace(tzinfo=None) if when else None))
                rs.MoveNext()
            rs.Close()
            return found

        found = run([f"System.FileName LIKE '%{q(w)}%'" for w in words])
        if not found and words and contents:  # not in the name: look inside the files
            found = run(["CONTAINS(*, '" + " AND ".join(f'"{q(w)}*"' for w in words) + "')"])
        conn.Close()
        # a name that is just the words ("resume.pdf") beats one that merely contains them
        # files on this laptop before ones synced from the phone; newest first within each (sort is stable)
        return sorted(found, key=lambda f: "\\CrossDevice\\" in f[0])[:limit]
    finally:
        pythoncom.CoUninitialize()


def file_title(path: str, spoken: bool = False) -> str:
    """How to say a file's name: "Shreya Singh Resume ATS". Spoken, long numbers and codes are left out:
    "Screenshot 2026-12-20 171839" is just "Screenshot"."""
    stem = re.sub(r"[_\-.]+", " ", Path(path).stem)
    if spoken and re.search(r"\d{4}", stem):  # a date or a code: drop the numbers, keep the words
        stem = re.sub(r"\b(?=\w*\d)\w{4,}\b|\b\d+\b", " ", stem)
    stem = re.sub(r"\s+", " ", stem).strip()
    if not stem:
        kind = next((k for k, v in KINDS.items() if Path(path).suffix.lower() in v), "file")
        stem = f"a {kind}"
    return stem


def file_when(at, now: datetime = None) -> str:
    now = now or datetime.now()
    if not at:
        return ""
    days = (now.date() - at.date()).days
    if days == 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 7:
        return f"on {at.strftime('%A')}"
    return f"on {at.strftime('%B')} {num2words(at.day, to='ordinal')}"


NTH = {"first": 0, "1st": 0, "one": 0, "second": 1, "2nd": 1, "two": 1, "third": 2, "3rd": 2, "three": 2,
       "fourth": 3, "4th": 3, "four": 3, "fifth": 4, "5th": 4, "five": 4, "last": -1, "newest": 0, "latest": 0,
       "top": 0}
PICK_FILE = re.compile(r"^(?: (?:yes|yeah|yep|sure|ok(?:ay)?|please|do it),?)?(?: please)?(?: (open|show|reveal))?"
                       r"(?: it| that| that one| this one| the file)?(?: the)?(?: (" + "|".join(NTH) +
                       r")(?: one| file)?)?( in (?:the )?(?:folder|explorer|file explorer)| where it is)?$")


def pick_file(t: str):
    """("open"|"folder", index) for a follow-up like "open the second one", or None."""
    m = PICK_FILE.match(" " + t)
    if not m or not t or not (m[1] or m[2] or re.match(r"(?:yes|yeah|yep|sure|ok|okay|please|do it)\b", t)):
        return None
    return ("folder" if m[3] or m[1] in ("show", "reveal") else "open", NTH.get(m[2] or "first", 0))


# ---- Things you ask Maya to remember -----------------------------------------------------------

REMEMBER = re.compile(r"^" + POLITE + r"(?:remember|don't forget|do not forget|keep in mind|make a note|note|save)"
                      r"(?: (?:that|this))?(?:[:,])? (.+)$")
FORGET = re.compile(r"^" + POLITE + r"(?:forget|delete|remove|erase)(?: (?:that|about|what i (?:said|told you) about))?"
                    r" (.+)$")
RECALL = re.compile(r"^(?:what (?:do you|did i ask you to|have i told you to|else do you) (?:remember|know)"
                    r"(?: about me)?|what do you know about me|what have you remembered|what's in your memory|"
                    r"(?:list|show|read) (?:me )?(?:your|my) (?:memories|memory|notes about me))$")


def memory_request(t: str, original: str = ""):
    if RECALL.match(t):
        return {"do": "recall"}
    if m := REMEMBER.match(t):
        fact = m[1].strip(" .!?")
        if re.match(r"(?:down|it down|my tasks?|these tasks|a task|this task)\b", fact) or \
                (not re.search(r"\bthat\b", t[:m.start(1)]) and re.search(r"\b(?:to my|on my) (?:list|tasks?|to-?do)", fact)):
            return None  # the task list's words
        if re.match(r"to\b", fact):  # "remember to call mom at 5" is a reminder; without a time, a task
            due, _ = when(digits(fact), datetime.now())
            return {"do": "remind", "text": "remind me " + fact} if due else None
        words = [re.escape(w) for w in re.findall(r"[\w']+", fact)]
        if original and words and (k := re.search(r"\b" + r"\W+".join(words) + r"\b", original, re.I)):
            fact = original[k.start():k.end()]  # keep your capitals: "Riya", not "riya"
        return {"do": "remember", "fact": fact}
    if clear := clear_text_request(t):
        return clear
    if m := FORGET.match(t):
        what = m[1].strip(" .!?")
        if re.search(r"\b(?:tasks?|list|to-?do|reminders?|timers?|alarms?)\b", what):
            return None
        return {"do": "forget", "text": what, "all": bool(re.fullmatch(
            r"(?:it all|all of it|everything(?: i (?:told|said to) you)?|all (?:that|my memories|of that))", what))}
    return None


class Memory:
    """Facts you asked Maya to keep, in memory.json, in your own words: "my standup is at 10"."""

    def __init__(self, path: Path = ROOT / "memory.json"):
        self.path, self.lock = path, threading.Lock()
        try:
            self.items = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.items = []

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def add(self, fact: str, now: datetime) -> dict:
        with self.lock:
            # a newer fact about the same thing replaces the old one: "my standup is at 11 now"
            head = lambda f: " ".join(re.findall(r"[a-z']+", f.lower())[:3])  # noqa: E731
            self.items = [i for i in self.items if i["text"].lower() != fact.lower() and
                          not (len(head(fact).split()) == 3 and head(i["text"]) == head(fact))]
            item = {"id": uuid.uuid4().hex[:8], "text": fact, "made": now.isoformat(timespec="seconds")}
            self.items.append(item)
            self._save()
        return item

    def remove(self, ids):
        with self.lock:
            self.items = [i for i in self.items if i["id"] not in set(ids)]
            self._save()

    def all(self) -> list:
        with self.lock:
            return list(self.items)

    def pick(self, text: str) -> list:
        said = set(re.findall(r"[a-z0-9']+", text.lower())) - FILE_STOP - {"about", "what", "said", "told"}
        scored = [(len(said & set(re.findall(r"[a-z0-9']+", i["text"].lower()))), i) for i in self.all()]
        best = max((s for s, _ in scored), default=0)
        return [i for s, i in scored if s == best] if best else []

    def for_today(self, now: datetime) -> list:
        """Facts worth saying in the morning hello: ones with a time of day, or about today."""
        day, out = now.strftime("%A").lower(), []
        days = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
        for i in self.all():
            t = i["text"].lower()
            other_day = any(d in t for d in days if d != day) and day not in t
            timed = re.search(r"\b\d{1,2}(?::\d\d)?\s*(?:am|pm|a\.m\.|p\.m\.)?\b|\bnoon\b|o'clock", t) and \
                re.search(r"\b(?:at|by|from|around|every|daily)\b", t)
            if not other_day and (timed or day in t or re.search(r"\b(?:every ?day|daily|today|every morning)\b", t)):
                out.append(i)
        return out[:2]


# ---- Questions for the web ------------------------------------------------------------------------

WEATHER = re.compile(r"\b(?:weather|temperature|forecast|raining|rain|umbrella|humid|humidity|sunny|how hot|how cold|"
                     r"degrees outside)\b")
LOOKUP = re.compile(r"^" + POLITE + r"(?:look up|find out|check online|check the (?:web|internet)|"
                    r"search (?:the web|online|the internet)(?: for)?|ask (?:the )?(?:web|internet)(?: about)?|"
                    r"what does the internet say about)\s+(.+?)(?:\s+(?:and|then) tell me(?: about it)?)?$")
TELL_ME = re.compile(r"^" + POLITE + r"(?:search for|look for|google|search)\s+(.+?)\s+(?:and|then) tell me(.*)$")
LIVE = re.compile(r"\b(?:today|tonight|tomorrow|yesterday|right now|currently|current|latest|recent|recently|news|"
                  r"this week|this month|this year|price|prices|cost|costs|cheapest|deal|deals|score|scores|stock|"
                  r"share price|released?|launch(?:ed|es)?|open now|exchange rate|who won|winner|won the|election|"
                  r"results?|live|20[2-3]\d)\b")
ASKING = re.compile(r"^(?:what|what's|who|who's|whom|when|where|which|how|is|are|did|does|do|will|has|have|"
                    r"tell me|give me|any)\b")
MINE = re.compile(r"\b(?:time is it|what time|the time|the date|what day|date today|my |remind|tasks?|timers?|alarms?|"
                  r"screen|this|that|clipboard|you|your)\b")


MAIL = re.compile(r"(?:(?:so|now|okay|ok|and|please|can you|could you|just) )*(?:(?:go on|go to|open) (?:google )?(?:chrome|brave|edge)"
                  r" (?:and |then )+)?(?:open|check|read|show(?: me)?|see|go to) (?:my |the |all )*(?:(?:new|unread|pending) )?"
                  r"(?:e?mails?|mail ?box|inbox)(?: e?mails?| ?mail ?box| inbox)?(?: (?:and|then|to) .+)?")
MEANING = re.compile(r"(?:(?:so|now|okay|ok|and|please|hey|can you|do you know|tell me|what(?:'s| is)|i want to know) )*(?:the )?"
                     r"(?:meaning|definition) of (?:(?:the|a|word|name) )*([a-z][a-z'-]*(?: [a-z'-]+)?)")


def web_request(t: str, original: str = ""):
    """Questions only the web can answer: the weather, the news, prices, results, what a word means."""
    plain = re.sub(r"\s*,\s*", " ", t)
    if MAIL.fullmatch(plain):
        return {"do": "open", "name": "gmail", "sure": True, "mail": bool(re.search(r"\b(?:check|read|see|show|tell)\b", plain))}
    if (m := MEANING.fullmatch(plain)) and not re.match(r"(?:this|that|it|these|those|life|my|your|his|her)\b", m[1]):
        return {"do": "web_answer", "query": f"meaning of {m[1]}", "request": f"What does {m[1]} mean?"}
    if WEATHER.search(t) and (ASKING.match(t) or re.match(r"(?:weather|forecast|temperature)\b", t)) and \
            not re.search(r"\b(?:what is weather|why|how does|how do|temperature of|weather on)\b", t):
        place = ""
        if m := re.search(r"\b(?:in|at|for)\s+([a-z][a-z .'-]*?)(?:\s+(?:today|tomorrow|right now|now|tonight|"
                          r"this week|this morning|this evening))?$", t):
            if not re.fullmatch(r"(?:the )?(?:morning|evening|afternoon|night|weekend|week|moment|today|tomorrow|"
                                r"general|summer|winter|monsoon)", m[1].strip()):
                place = m[1].strip()
        return {"do": "weather", "place": place, "day": 1 if "tomorrow" in t else 0, "asked": t}
    if m := TELL_ME.match(t):  # "search for flights to Goa and tell me the cheapest"
        extra = re.sub(r"^\s*(?:about it|about|which|what|the|is)\b", "", m[2]).strip()
        return {"do": "web_answer", "query": f"{m[1]} {extra}".strip(), "request": original or t}
    if m := LOOKUP.match(t):
        return {"do": "web_answer", "query": m[1], "request": original or t}
    if ASKING.match(t) and LIVE.search(t) and not MINE.search(t):
        return {"do": "web_answer", "query": original.strip(" ?.!") or t, "request": original or t}
    return None


# ---- Your own words: names Whisper doesn't know ---------------------------------------------------

def sound(s: str) -> str:
    """A rough key for how a word sounds, so "homo granite" and "Pomegranate" come out close."""
    s = re.sub(r"[^a-z]", "", s.lower())
    for a, b in (("ph", "f"), ("ck", "k"), ("qu", "k"), ("q", "k"), ("x", "ks"), ("wh", "w"), ("gh", "g"),
                 ("kn", "n"), ("c(?=[eiy])", "s"), ("c", "k"), ("z", "s"), ("v", "f"), ("dg", "j"), ("th", "t"),
                 ("y", "i"), ("w", "")):
        s = re.sub(a, b, s)
    s = s[:1] + re.sub(r"[aeiouh]", "", s[1:])
    return re.sub(r"(.)\1+", r"\1", s)


KNOWN_NAMES = {"chrome", "youtube", "whatsapp", "google", "gmail", "edge", "notepad", "spotify", "excel", "outlook",
               "firefox", "github", "telegram", "instagram", "facebook", "twitter", "linkedin", "netflix", "teams", "zoom",
               "slack", "discord", "calculator", "settings", "explorer", "photos", "vscode", "terminal", "powershell"}
GLUE = {"of", "the", "a", "an", "to", "in", "on", "at", "for", "and", "or", "is", "my", "your", "with", "from",
        # command words: "check Rahul" is not "Caramel"
        "check", "open", "close", "read", "show", "call", "play", "find", "search", "send", "tell", "ask", "save",
        "are", "was", "were", "do", "does", "did", "have", "has",  # "Bikes are" is not "Kesariya"
        "start", "stop", "type", "click", "go", "message", "text", "reply", "write", "look", "see", "remind"}
COMMON = set("""a an the and or but so of to in on at by for with from as is are was were be been am i you he she it we
    they me my your our their this that these those what which who how why when where there here then than not no yes
    do does did have has had can could will would should may might must just like okay well also very really about
    up down out over into some any all one two three new now get got go going make made take put say said see""".split())


class Words:
    """Your own words, one per line in words.txt: names of people, projects and products. After Whisper writes
    what you said, close misses are swapped for your spelling. Edit the file any time; Maya rereads it."""
    HEADER = ("# Maya's word list: names of people, projects and products she should hear right.\n"
              "# One per line. Lines starting with # are ignored.\n"
              "# Add what she mishears after a colon: Kubernetes: cooper netties, cube or nettie\n")

    def __init__(self, path: Path = ROOT / "words.txt"):
        self.path, self.lock, self.stamp, self.items, self.heard = path, threading.Lock(), None, [], {}
        if not path.exists():
            path.write_text(self.HEADER, encoding="utf-8")
        self._load()

    def _load(self):
        try:
            stamp = self.path.stat().st_mtime
        except OSError:
            return
        if stamp != self.stamp:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
            lines = [l.strip() for l in lines if l.strip() and not l.lstrip().startswith("#")]
            self.items = list(dict.fromkeys(l.split(":", 1)[0].strip() for l in lines if l.split(":", 1)[0].strip()))
            self.heard = {}  # mishearing -> the word: "cooper netties" -> "Kubernetes"
            for l in lines:
                if ":" in l:
                    word, said = l.split(":", 1)
                    for x in said.split(","):
                        if x.strip():
                            self.heard[re.sub(r"\s+", " ", x.strip().lower())] = word.strip()
            self.stamp = stamp

    def all(self) -> list:
        with self.lock:
            self._load()
            return list(self.items)

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        said = {}
        for x, w in self.heard.items():
            said.setdefault(w, []).append(x)
        tmp.write_text(self.HEADER + "".join(w + (": " + ", ".join(said[w]) if w in said else "") + "\n"
                                             for w in self.items), encoding="utf-8")
        os.replace(tmp, self.path)
        self.stamp = self.path.stat().st_mtime

    def add(self, words: list) -> list:
        with self.lock:
            self._load()
            have = {w.lower() for w in self.items}
            new = [w for w in dict.fromkeys(words) if w and w.lower() not in have]
            self.items += new
            self._save()
            return new

    def remove(self, words: list) -> list:
        with self.lock:
            self._load()
            gone = [w for w in self.items if any(w.lower() == x.lower() or sound(w) == sound(x) for x in words)]
            self.items = [w for w in self.items if w not in gone]
            self._save()
            return gone

    def fix(self, text: str) -> tuple:
        """(text with your words spelled right, [(heard, word)])."""
        items = self.all()
        if not items or not text:
            return text, []
        known = []
        for said, word in sorted(self.heard.items(), key=lambda kv: -len(kv[0])):  # mishearings you listed
            pattern = r"(?<![\w'])" + r"[\s,.-]+".join(re.escape(p) for p in said.split()) + r"(?![\w'])"
            if re.search(pattern, text, re.I):
                known += [(m[0], word) for m in re.finditer(pattern, text, re.I)]
                text = re.sub(pattern, word, text, flags=re.I)
        tokens = list(re.finditer(r"[A-Za-z][A-Za-z']*", text))
        found = []
        for word in items:
            target = re.sub(r"[^a-z]", "", word.lower())
            if len(target) < 3:
                continue
            key, k = sound(word), len(word.split())
            for size in range(max(1, k - 1), k + 3):
                for i in range(len(tokens) - size + 1):
                    span = tokens[i:i + size]
                    heard = "".join(re.sub(r"[^a-z]", "", m[0].lower()) for m in span)
                    if not 0.6 <= len(heard) / len(target) <= 1.6:
                        continue
                    if heard == target:
                        score = 2.0  # already right; maybe the capitals are not
                    else:
                        spelled = difflib.SequenceMatcher(None, heard, target).ratio()
                        sounded = difflib.SequenceMatcher(None, sound(heard), key).ratio() if key else 0
                        score = max(spelled, sounded * 0.97)
                        if all(m[0].lower() in COMMON for m in span):
                            continue  # "as your" stays "as your": everyday words are never changed
                        if size > 1 and any(m[0].lower() in GLUE for m in span):
                            continue  # "pulse of AI" and "check Rahul" are phrases, not a misheard name
                        if size > 1 and any(re.search(r"[^\s-]", text[x.end():y.start()]) for x, y in zip(span, span[1:])):
                            continue  # "Chrome, like": a comma or full stop is between them, so they aren't one name
                        if any(m[0].lower() in KNOWN_NAMES for m in span):
                            continue  # "Chrome" is Chrome, never a sound-alike of one of your words
                        if score < (0.84 if size == 1 else 0.8):
                            continue
                    found.append((score, span[0].start(), span[-1].end(), word))
        found.sort(key=lambda f: (-f[0], f[1]))
        taken, changes = [], []
        for score, a, b, word in found:
            if any(a < y and x < b for x, y in taken):
                continue
            taken.append((a, b))
            if text[a:b] != word:
                changes.append((a, b, word))
        out = text
        for a, b, word in sorted(changes, reverse=True):
            out = out[:a] + word + out[b:]
        for word in {w for _, w in known} | {w for _, _, w in changes}:
            if (end := re.search(r"[A-Z]{2,}$", word)) and word != end[0]:  # "Ackmi AI" for AcmeAI: it has its AI
                out = re.sub(rf"\b{re.escape(word)}[ -]+{end[0]}\b", word, out)
        return out, known + [(text[a:b], w) for a, b, w in sorted(changes)]


WORDS_LIST = r"(?:my |your )?(?:words|word list|vocabulary|dictionary|custom words|names list)"


def words_request(t: str, original: str = ""):
    if re.fullmatch(r"(?:what|which) (?:words|names) do you know|(?:show|list|read|tell)(?: me)? " + WORDS_LIST +
                    r"|what(?:'s| is| are) (?:in )?" + WORDS_LIST, t):
        return {"do": "words_list"}
    if re.fullmatch(r"(?:edit|open|change) " + WORDS_LIST, t):
        return {"do": "words_edit"}
    m = re.fullmatch(r"(?:add|learn|save|teach you|remember)(?: the)?(?: new)? (?:words?|names?|terms?)[,:]? (.+)", t) or \
        re.fullmatch(r"(?:add|put|save) (.+?) (?:to|in|into) " + WORDS_LIST, t)
    if m:
        return {"do": "words_add", "words": _said_words(m[1], original)}
    m = re.fullmatch(r"(?:remove|delete|forget)(?: the)? (?:words?|names?|terms?) (.+)", t) or \
        re.fullmatch(r"(?:remove|delete|take) (.+?) (?:from|out of) " + WORDS_LIST, t)
    if m:
        return {"do": "words_remove", "words": _said_words(m[1], original)}
    return None


def _said_words(part: str, original: str) -> list:
    """The words as you said or typed them, with your capitals: "Pomegranate, Kokoro and Azure"."""
    words = [re.escape(w) for w in re.findall(r"[\w']+", part)]
    if original and words and (k := re.search(r"\b" + r"\W+".join(words) + r"\b", original, re.I)):
        part = original[k.start():k.end()]
    items = re.split(r"\s*(?:,|;|\band\b|\bplus\b)\s*", part)
    return [w.strip(" .!?\"'") for w in items if w.strip(" .!?\"'")]


# ---- Meeting notes and what you did today ---------------------------------------------------------

MEETING_KIND = r"(?:meeting|call|lecture|class|session|discussion|interview|conversation|standup|stand-up)"
NOTES_START = re.compile(
    r"^(?:(?:please|can you|could you|will you|let's|lets|okay|ok|so|now|maya)\s+)*(?:start |begin )?"
    r"(?:take|taking|make|making|write|writing|keep|keeping)(?: down)? (?:some |the |my |our |meeting |call |lecture |"
    r"class )*(?:notes|minutes)\b(?: (?:of|for|on|in|during|from) .{0,40})?(?: (?:please|for me|now))*$"
    r"|^(?:(?:please|can you|could you|let's|lets|okay|ok|so|now)\s+)*(?:start |begin )?(?:record|recording|transcribe|"
    r"transcribing|note|noting) (?:this|the|my|our|a|down this|down the) " + MEETING_KIND + r"\b.{0,20}$"
    r"|^start (?:the |a )?(?:meeting notes|note taking|notes|meeting recording)\b.{0,15}$")
NOTES_STOP = re.compile(
    r"^(?:(?:okay|ok|so|now|maya|please|you can)\s+)*(?:stop|end|finish|quit|pause|done) (?:taking |the |recording |"
    r"writing |with the |with )?(?:notes|minutes|recording|meeting|note taking|note-taking|transcri\w*|" + MEETING_KIND +
    r")\b.{0,20}$"
    r"|^(?:the |this |our )?" + MEETING_KIND + r" (?:is|has|'s) (?:over|done|finished|ended)\b.{0,20}$"
    r"|^(?:(?:okay|ok|so)\s+)*(?:that's|that is) the end of the " + MEETING_KIND + r"\b")
NOTES_READ = re.compile(
    r"\b(?:read|show|tell|give|summari[sz]e|sum up|recap|what(?:'s| is| are| was| were)?)\b.*\b(?:" + MEETING_KIND +
    r"|notes|minutes)\b|\baction items\b|\bwhat (?:was|were|did we|have we) (?:said|decided|discussed|agree|"
    r"talked about|talk about|cover)\b")


def meeting_request(t: str):
    """Start or stop taking meeting notes, or hear the last ones."""
    if NOTES_START.match(t) and not re.search(r"\b(?:read|show|open|last|previous|yesterday)\b", t):
        return {"do": "notes_start", "kind": (re.search(MEETING_KIND, t) or ["meeting"])[0].replace("stand-up", "standup")}
    if NOTES_STOP.match(t):
        return {"do": "notes_stop"}
    if re.search(r"\bopen (?:my |the )?(?:last |latest )?(?:meeting |lecture |call |class )?notes\b", t):
        return {"do": "notes_read", "open": True, "so_far": False}
    if NOTES_READ.search(t) and (re.search(r"\b(?:" + MEETING_KIND + r"|minutes|action items)\b", t) or
                                 re.search(r"\bmy notes\b|\bthe notes\b", t) or "so far" in t):
        if re.search(r"\b(?:screen|page|email|document|article|window)\b", t):
            return None
        return {"do": "notes_read", "open": False, "so_far": bool(re.search(r"\bso far\b|\buntil now\b", t)),
                "actions": "action item" in t}
    return None


ACTIVITY_DAY = r"(?: (?:today|yesterday|this week|in the last week|over the last week|the last seven days|this morning))?"
ALL_OF_IT = re.compile(r"(?:the |my |this )?(?:computer|laptop|pc|screen|system|work|working|"
                       r"(?:on )?(?:the |my )?(?:computer|laptop|pc))$")


def activity_request(t: str):
    """What you did on the computer: "what did I do today", "how long was I on YouTube"."""
    day = 1 if "yesterday" in t else 0
    week = bool(re.search(r"\b(?:this week|last week|last seven days|past week)\b", t))
    m = re.match(r"^(?:(?:so|okay|ok|hey)\s+)?how (?:long|much time|many hours|many minutes) (?:did|have|do|was|were) i "
                 r"(?:spend|spent|been|be|waste|wasted|use|used|been using|been on|been in|been watching|watch|watched|"
                 r"work|worked|been working)(?: (?:on|in|using|watching|with|at))? ?(.*?)" + ACTIVITY_DAY + r"\??$", t)
    if m:
        what = re.sub(r"^(?:the |my )", "", m[1].strip())
        what = "" if not what or ALL_OF_IT.fullmatch(what) or what in ("today", "yesterday") else what
        return {"do": "activity", "day": day, "week": week, "what": what}
    if re.match(r"^(?:(?:so|okay|ok|hey|maya)\s+)?(?:what (?:did|have) i (?:do|done|doing|been doing|work on|worked on|"
                r"been working on|been up to)|(?:show|tell|give|read)(?: me)? (?:my |today's |yesterday's )?"
                r"(?:activity|screen time|daily report|day|activity log|usage)|(?:what's|what is|how much is) my screen time"
                r"|my (?:screen time|activity(?: log)?)|where did my (?:day|time) go|how (?:was|did) my day go)\b", t):
        if re.search(r"\bwhat (?:did|have) i (?:do|done)\b", t) and not re.search(
                r"\b(?:today|yesterday|this week|so far|all day|on the computer|on my laptop)\b", t):
            return None  # "what did I do wrong?" is a question for chat
        return {"do": "activity", "day": day, "week": week, "what": ""}
    return None


# ---- Your companion: save for later, watching, what you saw, WhatsApp, what Maya knows about you ----------

CORE_LEAD = r"^(?:(?:so|okay|ok|hey|maya|please|now|and|um|uh|can you|could you|will you|would you|just|i want you to)[, ]+)*"
HERE = r"(?:this|that|it|this page|this tab|this chat|this message|this error|this one|this email|this video|" \
       r"this article|this window|this screen|what i'm (?:doing|looking at|reading|watching|working on))"
SKIP_WORDS = r"(?:my screen|the screen|me|anything|anymore|now)"


WA_LOOK = r"(?:check|read|open|see|show(?: me)?|look (?:at|in|into)|go through|summari[sz]e|catch me up on|scan)"
WA_WHERE = r"(?: (?:on|in|from) (?:my )?whatsapp)?"
WA_ASK = r"(?:,? (?:and |like |to see |to find out |for |tell me |then tell me )*(.+))?"
WA_NOT = r"(?:my|me|it|this|that|whatsapp|messages|chats|everything|all|them|the|a)"


SAYING = r"(?:,? (?:like(?: that)?|saying|that says|to say|and say|and tell (?:him|her|them)(?: that)?|telling (?:him|her|them)(?: that)?|that|:)) (.+)"


def _as_said(text: str, original: str) -> str:
    """The same words as you said them, with your capitals, from the original transcript."""
    words = [re.escape(w) for w in re.findall(r"[\w']+", text)]
    if words and original and (o := re.search(r"\W+".join(words), original, re.I)):
        return original[o.start():o.end()].strip()
    return text


# What people say on the way to the request: "you should message...", "go on WhatsApp and message...",
# "say to him like, message...", "you can see this chat and you can message to him"
SEND_LEAD = re.compile(
    r"^(?:(?:yeah|yes|yep|sure|okay|ok|so|and|then|now|please|also|just|like|um|uh|maya)|(?:it )*(?:it's|it is) (?:on|in) whatsapp|you (?:can|should|could|must|have to|need to)"
    r"(?= (?:just |also |please )?(?:message|msg|text|reply|respond|send|write|type|go|open|see))|"
    r"i (?:want|need|would like) (?:you )?to|say (?:to )?(?:him|her|them)(?: like)?(?= (?:message|msg|text|reply)\b)|"
    r"(?:go (?:on|to|in|into)|get on|open|use) (?:the |my )?whatsapp(?: app)?(?: and)?(?: then)?|"
    r"see (?:the |this |my )?(?:screen|chat)(?: and)?) ")
THEM = ("him", "her", "them", "here")  # who that is, only the chat on screen or the conversation can say
NOT_A_CHAT = r"\b(?:e?mails?|comments?|posts?|tweets?|reviews?|questions?|errors?|tickets?|threads?|issues?|page|document|" \
             r"pull request|messages|chats|whatsapp)\b"


# A chat named first, then what to write in it: "open Sam Carter and message him like, we'll be late", "in the design
# group, type okay". Without "him" or "group" it could be any app: "open Notepad and type hello"
_WHOM = r"(?:him|her|them)"
_TELL = rf"(?:(?:send|write|drop|type) (?:to )?{_WHOM}(?: a (?:message|msg|text))?|(?:send|write|drop|type) (?:a |the )?(?:message|msg|text)" \
        rf" to {_WHOM}|(?:message|msg|text|tell|reply|ask) (?:to )?{_WHOM})"
_WRITE = r"(?:(?:say|type|write|send|message|text|reply|post|put)(?: (?:to )?(?:him|her|them|there|here))?" \
         r"(?: (?:a |the )?(?:message|msg|text))?)(?! (?:me|my|what|who|if|down)\b)"
_LIKE = r"(?:(?: (?:like|that|saying|just))* (.+))?"
CHAT_THEN_TELL = re.compile(rf"(?:open|go to|go in|find|search for|search|look for|check|see) (?:the |my |our )?(.+?)"
                            rf"(?: (?:group|chat))?(?: (?:on|in) whatsapp)? (?:and |then )+(?:just |also )?{_TELL}{_LIKE}")
GROUP_THEN_WRITE = re.compile(rf"(?:open|go to|go in|find|search for|search|look for) (?:the |my |our )?(.+?) (?:group|chat)"
                              rf"(?: (?:on|in) whatsapp)? (?:and |then )+(?:just )?{_WRITE}{_LIKE}")
IN_GROUP_WRITE = re.compile(rf"(?:in|on|to) (?:the |my |our )?(.+?) (?:group|chat)(?: (?:on|in) whatsapp)? (?:just )?{_WRITE}{_LIKE}")
OTHER_APPS = re.compile(r"\b(?:gmail|outlook|instagram|insta|telegram|slack|discord|teams|facebook|messenger|linkedin|twitter|"
                        r"notepad|word|chatgpt|gemini|claude)\b")


def chat_then_tell(core: str, original: str):
    """A message for a chat you name first, or None."""
    m = CHAT_THEN_TELL.fullmatch(core) or GROUP_THEN_WRITE.fullmatch(core) or IN_GROUP_WRITE.fullmatch(core)
    if not m or OTHER_APPS.search(m[1]) or re.search(NOT_A_CHAT, m[1]) or len(m[1].split()) > 6 or \
            re.search(r"\b(?:and|then)\b", m[1]):
        return None
    text = re.sub(r"(?:^| )and send(?: it)?$", "", m[2] or "").strip()
    return {"do": "wa_send", "name": m[1].strip(" ,."), "text": say_time(_we_will(_as_said(text, original).rstrip(".")))}


def _we_will(text: str) -> str:
    return "We'll" + text[4:] if re.match(r"will (?!you\b|he\b|she\b|they\b|it\b)", text, re.I) else text


def say_time(text: str) -> str:
    """Times as you'd write them: "10 30 p.m." -> "10:30 pm", "at 10 30 a 10 30 p.m." (a slip) -> "at 10:30 pm"."""
    text = re.sub(r"\b(\d{1,2})[ :.]([0-5]\d)(?: ?[ap]\.?(?:m\.?)?)?,? (?=\1[ :.]\2\b)", "", text, flags=re.I)
    return re.sub(r"\b(1[0-2]|[1-9]) ([0-5]\d) ?([ap])\.? ?m\b\.?", lambda m: f"{m[1]}:{m[2]} {m[3].lower()}m", text,
                  flags=re.I)


def whatsapp_send(core: str, original: str = ""):
    """"message Sam on WhatsApp saying I'll be late", "send a WhatsApp message to Mom", "text Sam that I'm here",
    "message on WhatsApp to Sam to wake me up at 6:30" (a request: "Please wake me up at 6:30")."""
    core = re.sub(r"\s*,\s*|\.\s+", " ", core)
    lead = ""
    while m := SEND_LEAD.match(core):
        lead, core = lead + m[0], core[m.end():]
    if told := chat_then_tell(core, original):
        return told
    core = re.sub(r"^((?:message|msg|text) .+?) and send(?: it)?$", r"\1", core)  # "message him and send"
    if re.fullmatch(r"(?:(?:press|hit|check(?: it)? and) )?send(?: (?:it|this|that|(?:the |this |that |my )?(?:message|msg|text)))?(?: now)?", core):
        return {"do": "wa_send", "name": "", "text": "", "typed": True}  # what's already in the message box
    # "type a message on the design group that...", "message on design team group that..."
    core = re.sub(r"^(?:(?:send|write|drop|type|put|post)(?: a| an| the)? )?(message|msg|text) (?:on|in|to|into)(?: the| my| our)? "
                  r"(?=(?!whatsapp)[\w' .-]+? (?:group|chat)\b)", r"\1 ", core)
    on_wa = "whatsapp" in lead or \
        bool(re.search(r"\b(?:on|in|via|over|through|using) whatsapp\b|\bwhatsapp (?:message|msg)\b", core))
    core = re.sub(r"\s*\b(?:on|in|via|over|through|using) whatsapp\b", "", core).strip()
    core = re.sub(r"^(?:send|write|drop)(?: a| an)?(?: whatsapp)? (?=message|msg|text)", "", core)
    core = re.sub(r"^(?:a |an )?whatsapp (?=message|msg)", "", core)
    core = re.sub(r"^(?:send|write|drop) (?!an? |the |my |this |that |it )([\w' .-]{2,40}?) an? (?:whatsapp )?"
                  r"(?:message|msg|text)\b", r"message \1", core)  # "send Sam a message saying..."
    core = re.sub(r"^(?:reply|respond)(?: back)?(?= (?:that|saying)\b)", "message here", core)  # "reply that I'm late"
    core = re.sub(r"^(?:reply|respond)(?: back)?(?: to)? (?=\w)", "message ", core)
    core = re.sub(r"^(message|msg) (?:to |in |on )?(?:in here|this (?:chat|group|person|guy|one))\b", r"\1 here", core)
    if re.fullmatch(r"(?:message|msg|text)(?: someone| somebody)?", core):
        return {"do": "wa_send", "name": "", "text": ""} if on_wa or core else None
    name_ = r"((?!to\b|that\b|saying\b)[a-z][\w'.-]*(?: (?!to\b|that\b|saying\b|and\b)[a-z][\w'.-]*){0,2}?" \
            r"(?:(?: (?!to\b|that\b|saying\b|and\b)[a-z][\w'.-]*){0,2} (?:group|chat))?)"
    if (m := re.fullmatch(  # "message Sam, will connect at 10": no "that" between the name and the message
            r"(?:message|msg|text) (?:to )?((?!a\b|an\b|the\b|my\b|from\b|to\b|that\b|here\b)[a-z][\w'.-]*(?: (?!that\b|to\b|saying\b|like\b|and\b|the\b)[a-z][\w'.-]*)??) "
            r"((?:will (?!you\b|he\b|she\b|they\b|it\b|be\b)|(?:i|we)(?:'m|'ll|'re|'ve| am| will| are| have| can)\b|(?:can|could|are|did) you\b|"
            r"please\b|hi\b|hello\b|good (?:morning|night|evening)\b).*)", core)):
        if not re.search(NOT_A_CHAT, m[1]):
            return {"do": "wa_send", "name": m[1], "text": say_time(_we_will(_as_said(m[2], original).rstrip(".")))}
    m = re.fullmatch(r"(?:message|msg|text|ping|whatsapp) (?:to )?" + name_ + r"(?:" + SAYING + r"| to (.+))?", core)
    if not m and on_wa:
        m = re.fullmatch(r"(?:tell|ask) " + name_ + r"(?:" + SAYING + r"| (?=to |if |whether )(.+))", core)
    if not m:
        return None
    name = re.sub(r"^(?:the|my|our)\s+|\s+(?:group|chat)$", "", m[1]).strip(" ,.")
    if re.fullmatch(r"(?:this|that|it|these|those|something|me|someone|somebody|what|who|why|how|where|when|"
                    r"which|is|are|us)", name) or re.search(NOT_A_CHAT, name):
        return None
    if m[2]:
        text = _as_said(m[2], original).rstrip(".")
        if " that will " in f" {core} " and re.match(r"will\b", text, re.I):
            text = "We'll" + text[4:]  # "that we'll connect" is heard as "that will connect"
    elif m[3]:  # "to wake me up at 6:30": what you want them to do, so ask them
        ask = re.sub(r"\bwake up me\b", "wake me up", m[3])
        said = _as_said(m[3], original).rstrip(".")
        if said.lower() != m[3].lower():
            said = ask
        said = re.sub(r"\bwake up me\b", "wake me up", said, flags=re.I)
        text = "Please " + said[:1].lower() + said[1:] if not re.match(r"(?:if|whether)\b", said, re.I) else \
            "Can you tell me " + said
    else:
        text = ""
    return {"do": "wa_send", "name": name, "text": say_time(text)}


_PIC = r"(?:photo|picture|image|pic)s?"
_THE = r"(?:(?:the|that|this|his|her|their|a) )?(?:(second last|second latest|third last|last|latest|newest|recent) )?" + _PIC
_FROM = r"(?: (?:(he|she|they)|(\w[\w' .-]*?)) (?:has |have )?(?:just )?(?:sent|shared|posted)(?: (?:me|us|here|today|now|just now))*)?" \
        r"(?:,? (?:from|by|of|in|on) (?:the |my |our )?((?!whatsapp\b|this\b|here\b)\w[\w' .-]*?)(?:'s)?(?: (?:group|chat))?)?" \
        r"(?: (?:in|on) (?:this|the) chat)?( (?:on|in|from) whatsapp)?"
_SEE = r"(?:open|show(?: me)?|see|view|look at|check)"
PHOTO = re.compile(rf"{_SEE} {_THE}{_FROM}")
CHAT_THEN_PHOTO = re.compile(rf"(?:open|go to|check) (?:the |my |our )?(.+?)(?:'s)?(?: (?:group|chat))?( (?:on|in) whatsapp)?"
                             rf" (?:and |then )+{_SEE} {_THE}")
PHOTO_MOVE = re.compile(rf"(?:(?:show(?: me)?|go to|open|see) )?(?:the )?(next|previous|close|exit)(?: (?:the|this|that))? {_PIC}")


def photo_request(t: str):
    """"open the photo", "show me the last picture from Sam", "open the design group and see the photo". Whether that's a
    WhatsApp photo or a file is up to the chats and what's in front: {"name", "back" (1 is the newest), "theirs", "sure"}."""
    core = re.sub(CORE_LEAD, "", re.sub(r"\s*,\s*|\.\s+", " ", t)).strip(" .!?")
    while m := re.match(r"(?:open|go (?:on|to)) (?:the |my )?whatsapp (?:and |then )+", core):
        core = core[m.end():]
    if m := PHOTO_MOVE.fullmatch(core):
        return {"move": "close" if m[1] == "exit" else m[1]}
    far = {"second last": 2, "second latest": 2, "third last": 3}
    if m := PHOTO.fullmatch(core):
        if re.fullmatch(rf"{_SEE} {_PIC}", core) and core.endswith("s"):
            return None  # "open Photos": the app
        name = (m[4] or m[3] or "").strip()
        if name in ("him", "her", "them", "you", "i"):
            name = ""
        return {"name": name, "back": far.get(m[1], 1), "theirs": bool(m[2] or m[3] or (m[4] and " from " in core)), "sure": bool(m[5])}
    if (m := CHAT_THEN_PHOTO.fullmatch(core)) and not re.search(r"\b(?:and|then)\b", m[1]):
        return {"name": m[1].strip(), "back": far.get(m[3], 1), "theirs": False, "sure": bool(m[2])}
    return None


def spoken_name(said: str) -> str:
    """"his name is S-A-M" -> "sam"; "it's Rahul" -> "rahul"."""
    t = re.sub(r"^(?:(?:his|her|their|the) name is|it's|it is|its|name is|to|the)\s+", "", clean(said)).strip(" .")
    if re.fullmatch(r"(?:[a-z][\s.-]+)+[a-z]", t):  # spelled out letter by letter
        t = re.sub(r"[\s.-]", "", t)
    return t


def whatsapp_chat(core: str):
    """One chat or group, by name: "check the design team group, what's the remaining task"."""
    def asked(q):
        return (q or "").strip(" ,.?") or ""
    rules = [  # (pattern, name group, question group)
        (WA_LOOK + r" (?:my |the )?(?:whatsapp )?(?:chat|messages|conversation)s? (?:with|from|of|in) (?:the )?(.+?)"
         r"(?: (?:group|chat))?" + WA_WHERE + WA_ASK, 1, 2),
        (WA_LOOK + r" (?:my |the |our )?(?:whatsapp )?(.+?) (?:group|chat|whatsapp group)" + WA_WHERE + WA_ASK, 1, 2),
        (r"((?:what|who|when|where|which|how|is|are|did|any|anything)\b.+?) (?:in|on|from) (?:the |my |our )?(.+?) "
         r"(?:group|chat)" + WA_WHERE, 2, 1),
        (WA_LOOK + r" (.+?) on whatsapp" + WA_ASK, 1, 2),
    ]
    for pattern, n, q in rules:
        if (m := re.fullmatch(pattern, core)) and not re.fullmatch(WA_NOT + r"(?: \w+)?", m[n]) and len(m[n]) <= 40:
            if re.search(r"\b(?:whatsapp|messages|chats|unread)\b", m[n]):
                continue
            return {"do": "whatsapp_chat", "name": m[n].strip(), "ask": asked(m[q])}
    return None


AGENT_START = (r"(?:agent(?: mode)?|autopilot|(?:start |use |switch to |go into )?agent mode|take (?:over|control)"
               r"(?: of (?:the |my )?(?:computer|laptop|mouse|screen))?|use (?:the )?(?:mouse|keyboard)(?: and (?:the )?"
               r"(?:mouse|keyboard))?|(?:do|handle) (?:it|this|that) (?:yourself|on your own|for me)|on your own|by yourself)")
AGENT_END = r"(?:,? (?:on your own|by yourself|yourself|using (?:the )?mouse(?: and keyboard)?|in agent mode))"


GENERIC_PLAY = r"(?:a |some |any |the |me )*(?:song|songs|music|something|video|videos|a video|anything|good songs?)"


def youtube_request(t: str):
    """"play Arijit Singh on YouTube", "open YouTube and play lofi", "play the song Kesariya"."""
    core = re.sub(CORE_LEAD, "", t).strip(" .,!?")
    core = re.sub(r"^(?:now|then|okay|ok|so)\b,? ", "", core)
    nth = {"first": 1, "1st": 1, "top": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "fifth": 5}
    if m := re.fullmatch(r"(?:play|open|click|start|watch)(?: on)? (?:the )?(first|1st|top|second|2nd|third|3rd|fourth|fifth)"
                         r"(?: one| video| result| song| link)?(?: on (?:the |my )?(?:screen|page|youtube|list))?", core):
        return {"do": "youtube", "query": "", "pick": nth[m[1]]}
    m = re.fullmatch(r"(?:(?:open|go to) youtube,?(?: and| then)? |on youtube,? )?(?:play|put on|start playing|search and "
                     r"play) (?:me )?(.+?)(?: (?:on|in|from|using) youtube)?", core)
    if not m:
        return None
    what = m[1].strip(" ,.")
    if "youtube" not in core and not re.search(r"\b(?:song|songs|video|track|by|album|playlist|lofi|lo-fi|bhajan|"
                                                 r"podcast|trailer|music video)\b", what):
        return None  # "play" alone, "play music": the media keys
    if re.fullmatch(r"(?:it|this|that|the next one|next|previous)", what) or \
            re.match(r"(?:the )?(?:next|previous|last) (?:song|track|video|one)$", what):
        return None
    if re.fullmatch(GENERIC_PLAY, what):
        what = ""
    what = re.sub(r"^(?:the |a )?(?:song|video|track) ", "", what)
    return {"do": "youtube", "query": what}


def agent_request(t: str):
    """Agent mode: "agent, search YouTube for lofi music", "take over and ...", "... on your own"."""
    core = re.sub(CORE_LEAD, "", t).strip(" .,!?")
    if (m := re.fullmatch(AGENT_START + r"(?:,|:| and| to| then)? (.{4,})", core)) and \
            not re.fullmatch(r"(?:do|handle|finish) (?:it|this|that)(?: for me)?", m[1].strip(" ,.")):
        return {"do": "agent", "goal": m[1].strip(" ,.")}
    if m := re.fullmatch(r"(.{4,}?)" + AGENT_END, core):
        if not re.match(r"(?:i|i'm|i am|we|you|it|he|she|they)\b|(?:do|handle|finish) (?:it|this|that)$", m[1]):  # "I did it by myself" isn't a request
            return {"do": "agent", "goal": m[1].strip(" ,.")}
    return None


def companion_request(t: str, original: str = ""):
    core = re.sub(CORE_LEAD, "", t).strip(" .,!?")
    # Saving what's in front of you
    if m := re.fullmatch(r"remind me (?:about|of|to (?:look at|read|check|finish|reply to|come back to|go back to)) "
                         + HERE + r"(?: again)? ?(.*)", core):
        return {"do": "save_later", "task": False, "when": m[1]}
    if re.fullmatch(r"(?:add|put|save|make|turn) " + HERE + r" (?:to|on|in|into|as) (?:a |my )?(?:task|to-?do|" + LIST + r")"
                    r"(?: list)?(?: for later)?", core):
        return {"do": "save_later", "task": True, "when": ""}
    if re.fullmatch(r"(?:save|keep|bookmark|park|stash|note|mark) " + HERE + r"(?: (?:for later|for me|to read later|to "
                    r"look at later|to (?:check|read|watch|finish) later|so i can come back(?: to it)?|for tomorrow|"
                    r"as a task))?|save (?:it )?for later|(?:read|watch|check|finish) " + HERE + r" later", core):
        return {"do": "save_later", "task": " as a task" in core, "when": "tomorrow" if "tomorrow" in core else ""}
    # What you saved
    if re.fullmatch(r"what (?:did|have) i save[d]?(?: for later)?|what(?:'s| is| are)(?: in)? (?:my )?saved(?: items| things| "
                    r"stuff| list| for later)?|(?:show|read|list|tell)(?: me)? (?:my |the )?saved(?: items| things| stuff| "
                    r"list| pages)?|(?:show|read|list|tell)(?: me)? (?:what|everything) i saved(?: for later)?|my saved "
                    r"(?:items|things|stuff|list)", core):
        return {"do": "saved_list"}
    if m := re.fullmatch(r"open (?:the |my )?(?:saved (?:item|thing|page|one|link)|(?:thing|item|page|link|one|tab|"
                         r"chat) i saved)(?: (?:about|on|for|from) (.+))?|open (?:the )?(.+?) (?:i|that i) saved"
                         r"|open saved (?:number )?(.+)", core) or \
            re.fullmatch(r"open (?:the |my )?((?:first|second|third|fourth|fifth|last|latest|newest) (?:saved|one i saved)|"
                         r"saved (?:item|thing|page|one) (?:number )?\w+)(?: item| thing| page| one)?", core):
        return {"do": "saved_open", "text": m[1] or (m[2] if m.lastindex and m.lastindex >= 2 else None) or
                (m[3] if m.lastindex and m.lastindex >= 3 else None) or "last"}
    if m := re.fullmatch(r"(?:delete|remove|clear|forget) (?:all )?(?:the |my )?saved(?: items?| things?| stuff| list| pages?)?"
                         r"(?: (?:about|on|for) (.+))?|clear (?:all )?(?:my )?saved(?: items)?", core):
        return {"do": "saved_remove", "text": m[1] or "", "all": not m[1] and bool(re.search(r"\ball\b|clear", core))}
    # Watching
    if re.fullmatch(r"(?:are|r) you (?:watching|still watching|looking at my screen)(?: my screen)?|is watching (?:on|off)|"
                    r"what are you watching|are you recording my screen", core):
        return {"do": "watch", "how": "status"}
    if m := re.fullmatch(r"(?:pause|stop) watching(?: my screen)? for (.+)|(?:don't|do not) watch(?: my screen)? for (.+)"
                         r"|pause watching(?: my screen)?", core):
        return {"do": "watch", "how": "pause", "for": m[1] or m[2] or "an hour"}
    if re.fullmatch(r"(?:stop|quit|turn off|switch off) (?:watching|looking at)(?: my screen| the screen)?(?: please)?"
                    r"|(?:don't|do not) watch(?: my screen)?(?: anymore)?|stop watching me", core):
        return {"do": "watch", "how": "off"}
    if re.fullmatch(r"(?:start|turn on|switch on|resume|keep) watching(?: my screen)?(?: again)?|watch my screen(?: again)?|"
                    r"you can watch(?: my screen)?(?: again)?", core):
        return {"do": "watch", "how": "on"}
    if m := re.fullmatch(r"(?:don't|do not|never|stop) (?:watch|watching|look at|looking at|read|reading) (?:my )?(.+?)"
                         r"(?: anymore| please)?", core):
        if not re.fullmatch(SKIP_WORDS, m[1]):
            return {"do": "watch", "how": "skip", "what": re.sub(r"^(?:the|my)\s+", "", m[1])}
    if m := re.fullmatch(r"(?:you can |please )?(?:watch|look at|read) (?:my )?(.+?) again", core):
        if not re.fullmatch(SKIP_WORDS, m[1]):
            return {"do": "watch", "how": "unskip", "what": re.sub(r"^(?:the|my)\s+", "", m[1])}
    if re.fullmatch(r"(?:stop|turn off|no more|disable|pause) (?:the )?suggest(?:ing|ions)(?: (?:things|for now))?|"
                    r"(?:don't|do not) suggest(?: anything| things)?(?: anymore)?", core):
        return {"do": "watch", "how": "suggest_off"}
    if re.fullmatch(r"(?:start|turn on|resume|enable) (?:the )?suggest(?:ing|ions)(?: again)?|you can suggest(?: things)?"
                    r"(?: again)?", core):
        return {"do": "watch", "how": "suggest_on"}
    # Your kept recordings (voicelog.py)
    if re.fullmatch(r"(?:delete|clear|erase|remove|wipe)(?: all)? (?:of )?(?:my|the|your)? ?(?:voice )?(?:recordings|"
                    r"voice recordings|voice clips|recorded voice)(?: you (?:have|kept|saved))?", core):
        return {"do": "voice_log", "how": "clear"}
    if re.fullmatch(r"(?:stop|don't|do not|no more) (?:keeping|saving|recording|keep|save|record) my (?:voice|recordings|"
                    r"voice recordings)(?: anymore| any more)?", core):
        return {"do": "voice_log", "how": "off"}
    if re.fullmatch(r"(?:start |you can )?(?:keep|keeping|save|saving|record|recording) my (?:voice|recordings|voice "
                    r"recordings)(?: again)?(?: to (?:tune|improve) .*)?", core):
        return {"do": "voice_log", "how": "on"}
    # WhatsApp
    if (send := whatsapp_send(core, original)):
        return send
    if (chat := whatsapp_chat(core)):
        return chat
    if (m := re.fullmatch(r"(?:check|read|look (?:at|in|on)|see|open)(?: on| in| at)?(?: my| the)? whatsapp" + WA_ASK, core)) \
            and m[1] and len(m[1].split()) > 1:
        return {"do": "whatsapp", "ask": m[1].strip(" ,.?")}  # "check WhatsApp, what meetings do I have"
    if re.fullmatch(r"(?:check|show(?: me)?|read)(?: me)? (?:all )?(?:my |the )?(?:(?:new|unread) )?(?:messages|msgs)", core):
        return {"do": "whatsapp"}
    if re.fullmatch(r"(?:(?:what|which|who)(?:'s| is| are| were)? |check |show(?: me)? |read(?: me)? )(?:my |the )?"
                    r"(?:recent|latest|last|newest) (?:messages?|msgs?|chats?)(?: (?:i got|on whatsapp))?", core):
        return {"do": "whatsapp", "ask": "Which are the three newest messages, who wrote them, and what do they say?"}
    if re.search(r"\b(?:who|whom|anyone|anybody) (?:haven't|have not|didn't|did not|do i (?:need|have) to|should i|i "
                 r"(?:need|have|forgot) to|am i yet to) (?:i )?(?:reply|replied|respond|responded|answer|answered|get "
                 r"back)\b|\b(?:check|read|summari[sz]e) (?:my )?whatsapp\b|\b(?:what did i miss|anything (?:new|important))"
                 r"(?: on whatsapp)?$|\b(?:any|which|unread|new|pending) (?:whatsapp )?(?:messages|chats)\b(?! from)|"
                 r"\bmessages? (?:i|that i) (?:haven't|have not|didn't) (?:replied|reply|answered)\b|\bwho (?:have|did) i not "
                 r"(?:replied|reply|respond(?:ed)?|answered) to\b|\b(?:check|read) (?:my )?(?:whatsapp )?messages on "
                 r"whatsapp\b|\bforgot to reply\b|\bforget to reply\b|\b(?:owe|pending) (?:a )?repl(?:y|ies)\b", core):
        return {"do": "whatsapp"}
    # What you saw
    if m := re.fullmatch(r"what did (.+?) (?:say|send|write|message|text|ask)(?: me)?(?: (?:on|in) whatsapp)?(?: about (.+?))?"
                         r"(?: today| yesterday)?", core):
        if not re.match(r"(?:you|i|we|it|this|that)\b", m[1]):
            return {"do": "recall_seen", "query": f"{m[1]} {m[2] or ''}".strip(), "app": "whatsapp", "day": _day(core)}
    if m := re.fullmatch(r"what was i (?:doing|working on|reading|watching|looking at)(?: (?:at|around) (.+?))?"
                         r"(?: (today|yesterday|this morning|this afternoon))?", core):
        if m[1]:
            return {"do": "recall_at", "when": m[1] + (" " + m[2] if m[2] else ""), "day": _day(core)}
    for pattern in (r"what (?:was|were) (?:that|the|those) (.+?) (?:i|we) (?:was |were )?(?:reading|read|saw|seen|watching|"
                    r"watched|looking at|looked at|working on|worked on|had open|opened|found)( .*)?",
                    r"(?:find|show me|search for|look for|bring back|get me) (?:that|the|those) (.+?) (?:i|we) "
                    r"(?:saw|read|watched|had open|was reading|was watching|looked at|was looking at|found)( .*)?",
                    r"when did i (?:see|read|look at|open|work on|watch) (.+)",
                    r"search (?:my |through my )?(?:day|history|screen history|memory|activity) for (.+)",
                    r"(?:did i|have i) (?:see|seen|read|come across) (?:anything|something) (?:about|on) (.+)",
                    r"where did i (?:see|read) (?:that |about )?(.+)"):
        if m := re.fullmatch(pattern, core):
            tail = (m[2] if m.lastindex and m.lastindex >= 2 and m[2] else "")
            tail = re.sub(r"\b(?:yesterday|today|earlier|last week|this morning|on (?:my )?(?:laptop|computer|chrome))\b", "", tail)
            return {"do": "recall_seen", "query": f"{m[1]} {tail}".strip(), "app": "", "day": _day(core)}
    # What Maya knows about you
    if re.fullmatch(r"what do you know about me|what have you learn(?:ed|t) about me|tell me (?:about me|what you know "
                    r"about me)|(?:show|open|read)(?: me)? (?:my )?(?:profile|about me(?: file)?)|who am i", core):
        return {"do": "about_me", "open": core.startswith(("show", "open"))}
    if m := re.fullmatch(r"(?:update|learn) (?:my profile|about me)(?: now)?", core):
        return {"do": "about_me", "open": False, "learn": True}
    return None


def _day(t: str) -> int:
    return 1 if "yesterday" in t else 0
