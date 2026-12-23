"""Whole conversations about sending a WhatsApp message, against a pretend WhatsApp. Nothing real is opened or sent.

    python tests/test_messages.py        # needs no microphone, model or window
"""
import asyncio
import contextlib
import io
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import lessons  # noqa: E402
import overlay  # noqa: E402
import tasks  # noqa: E402
import whatsapp  # noqa: E402

WA, EDITOR = 11, 22  # window numbers
CHATS = [{"name": n, "group": g, "self": s} for n, g, s in [
    ("Myself", False, True), ("Rohan Mehta Acme Intern", False, False), ("Design Team 2026", True, False),
    ("Sonam", False, False)]]
bad = 0


class Phone:
    """A pretend WhatsApp: which chat is open, what its message box holds, and what was sent."""
    best_chat, clear_chat = staticmethod(whatsapp.best_chat), staticmethod(whatsapp.clear_chat)

    def __init__(self, opened, front, deaf=0):
        self.opened, self.box, self.sent, self.front, self.deaf = opened, "", [], front, deaf  # deaf: Enters it misses
        self.photos, self.showing = {ROHAN: 2, "Sonam": 0}, 0  # photos in each chat; which one is open (1: the newest)

    def open_photo(self, back=1, theirs=False):
        there = self.photos.get(self.opened, 0)
        if there < back:
            return "none", there
        self.showing = back
        return "", there

    def move_photo(self, how):
        if not self.showing:
            return "none"
        if how == "next" and self.showing == 1:
            return "end"
        self.showing = 0 if how == "close" else self.showing + (1 if how == "previous" else -1)
        return ""

    def keys_go_to(self):
        return "a test"

    def window(self):
        return WA

    def in_front(self):
        return self.front == WA

    def read(self):
        return CHATS, (self.opened, [])

    def open_named(self, name):
        chat = whatsapp.best_chat(CHATS, name)
        if chat:
            self.opened = chat["name"]
        return chat, []

    def focus_box(self):
        return True

    def box_state(self):
        return True, self.box

    def last_sent(self):
        return self.sent[-1][1] if self.sent else ""


class Computer:
    def __init__(self, phone):
        self.phone, self.picked = phone, False

    def bring(self, hwnd):
        self.phone.front = hwnd
        return True

    def foreground(self):
        return self.phone.front

    def title(self, hwnd):
        return "WhatsApp" if hwnd == WA else "Editor"

    def press(self, keys):
        p = self.phone
        if keys == ["ctrl", "a"]:
            self.picked = True
        elif keys == ["backspace"]:
            p.box, self.picked = "" if self.picked else p.box[:-1], False
        elif keys == ["enter"] and p.deaf:
            p.deaf -= 1
        elif keys == ["enter"] and p.box:
            p.sent.append((p.opened, p.box))
            p.box = ""

    def type_text(self, text):
        p = self.phone
        p.box, self.picked = text if self.picked else p.box + text, False
        return len(text)

    @staticmethod
    def arrived(text, before, after):
        return None if after is None else text.strip() in after


class NoApps:
    find = staticmethod(lambda name: None)


def talk(name, lines, sent=(), box="", spoke="", opened="Myself", front=WA, about=None, deaf=0, photo=None):
    """Say lines one after the other; check what was sent, what's left in the box and Maya's last words."""
    global bad
    phone, said, log = Phone(opened, front, deaf), [], io.StringIO()

    async def go(folder):
        m = overlay.Brain(None, lambda *a, **k: None)
        m.tasks, m.lessons, m.whatsapp, m.computer = tasks, lessons.Lessons(Path(folder) / "l.json"), phone, Computer(phone)
        m.loop, m.by_hand, m.target = asyncio.get_running_loop(), False, front
        m.aim, m.apps = lambda: phone.front, NoApps
        m.wa_about = (time.time(), about) if about else None

        async def speak(text, **k):
            said.append(text if isinstance(text, str) else " ".join(text))

        async def on_ui(fn, *a):
            return fn(*a)

        async def chat(text):
            said.append(f"(chat) {text}")

        async def route(text):
            return []
        m.speak, m.on_ui, m.chat, m.route, m.done = speak, on_ui, chat, route, speak
        for line in lines:
            await m.handle_turn(line)
    with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        asyncio.run(go(folder))
    if (photo is not None and phone.showing != photo) or phone.sent != list(sent) or phone.box != box or spoke not in (said or [""])[-1]:
        bad += 1
        print(f"FAIL {name}\n  sent {phone.sent}, box {phone.box!r}\n  said {said}\n{log.getvalue()[-1500:]}")


real_sleep = asyncio.sleep
asyncio.sleep = lambda s, *a: real_sleep(0)
ROHAN, LATER = "Rohan Mehta Acme Intern", "We'll connect at 10:30 pm"

talk("reply to someone", ["reply to Rohan that will connect at 10 30 p.m.", "yes"], [(ROHAN, LATER)])
talk("nothing is sent before yes", ["reply to Rohan that will connect at 10 30 p.m."], box=LATER, spoke="Should I send it?")
talk("no clears it", ["reply to Rohan that will connect at 10 30 p.m.", "no"])
talk("a slip and a misheard name", ["you should message rohun that will connect at 10 30 a 10 30 p.m.", "yes"], [(ROHAN, LATER)])
talk("him is the open chat", ["So message him that will connect at 10 30 p.m.", "yes"], [(ROHAN, LATER)], opened=ROHAN)
talk("him is who you talked about", ["message him that I'm late", "yes"], [(ROHAN, "I'm late")], front=EDITOR, about=ROHAN)
talk("him is never a group", ["message him that I'm late"], spoke="Who should I message?", opened="Design Team 2026")
talk("him is never yourself", ["message him that I'm late"], spoke="Who should I message?")
talk("here", ["message here.", "will connect at 10 30 p.m.", "yes"], [(ROHAN, "will connect at 10:30 pm")], opened=ROHAN)
talk("the answer is a whole request", ["message here.", "Say to him like message Rohan that will connect at 10 30 p.m.", "yes"],
     [(ROHAN, LATER)], opened="Sonam")
talk("one question at a time", ["So go on WhatsApp and message.", "Rohan", "I'm late", "yes"], [(ROHAN, "I'm late")])
talk("you can see this chat", ["Yeah, you can see the screen and you can see this chat and you can message to him"],
     spoke="What should I say to Rohan", opened=ROHAN)
talk("a name she can't find keeps the message", ["message Zubin that I'm late", "Sonam", "yes"], [("Sonam", "I'm late")])
talk("she gives up in the end", ["message Zubin that I'm late", "Zubin", "Zubin"], spoke="either")
talk("a new message isn't a yes", ["message Rohan that I'm late", "send Sonam a message", "message Sonam that hello", "yes"],
     [("Sonam", "hello")])
talk("yes, but", ["message Rohan that I'm late", "yes but change it to very late"], box="I'm late")
talk("send, while typing", ["start typing", "will connect at 10 30 p.m. tonight", "Send.", "yes"],
     [(ROHAN, "will connect at 10:30 pm tonight")], opened=ROHAN)
talk("send, while typing, then no", ["start typing", "I'm late", "send", "no"], box="I'm late", opened=ROHAN)
talk("noise isn't typed", ["start typing", "I'm late", "and", "Stop typing."], box="I'm late", opened=ROHAN)
talk("taking a word back", ["start typing", "I'm late", "hello there", "remove hello there"], box="I'm late", opened=ROHAN)
talk("send is a word in other apps", ["start typing", "Send."], box="Send.", front=EDITOR)

for text, want in (("+91 90000 00000 joined via an invite link.", True), ("Asha joined using this group's invite link", True),
                   ("You were added", True), ("Sam changed the group description", True), ("+91 90000 00000 left", True),
                   ("5 minutes left", False), ("I joined the company", False), ("I changed the settings, please check", False),
                   ("Can you send it?", False), ("he joined using my link, did you see", False)):
    chat = {"name": "Shop", "mine": False, "self": False, "when": datetime.now() - timedelta(hours=3), "group": False,
            "sender": "", "preview": text}
    with tempfile.TemporaryDirectory() as folder:
        if (not whatsapp.Replies(Path(folder) / "w.json").waiting([chat], datetime.now())) != want:
            bad += 1
            print(f"FAIL reminder about {text!r}")

HOLD = "we'll connect at 10:30 pm"
talk("open a chat and tell them", ["Okay, now open Rohan Acme intern and message him like we'll connect at 10:30 p.m.", "Yes, message him and send."],
     [(ROHAN, HOLD)])
talk("search for a chat and tell them", ["Okay, open WhatsApp and search for the Rohan Intern and message him like we'll connect at 10:30 p.m.",
                                         "Yeah, it's on WhatsApp. Please check and send it."], [(ROHAN, HOLD)])
talk("open a group and say", ["Open design team group and say okay."], box="okay", spoke="Should I send it?")
talk("in a group, type", ["In Design Team Group, type OK.", "Okay."], [("Design Team 2026", "OK")])
talk("message him, on its own, isn't a yes", ["message Rohan that I'm late", "message him"], box="I'm late", spoke="What should I say")
talk("don't send", ["message Rohan that I'm late", "don't send it"])
talk("and send, misheard, still asks", ["message Rohan that I'm late", "And same."], box="I'm late", spoke="Should I send it?")
talk("Enter gets lost once", ["message Rohan that I'm late", "yes"], [(ROHAN, "I'm late")], deaf=1)
talk("Enter never arrives", ["message Rohan that I'm late", "yes"], box="I'm late", spoke="not sent", deaf=9)
talk("open a person", ["Open Rohan Mehta"], spoke="Opened Rohan Mehta", front=EDITOR)
talk("open a person and see the photo", ["Open Rohan Mehta and see the photo."], spoke="Opened the photo", front=EDITOR, photo=1)
talk("the last photo from someone", ["Show me the last photo from Rohan."], spoke="Opened the photo", front=EDITOR, photo=1)
talk("the photo here", ["Open the photo."], spoke="Opened the photo", opened=ROHAN, photo=1)
talk("previous, next, and no more", ["Open the photo.", "previous photo", "next photo", "next photo"], spoke="last one", opened=ROHAN, photo=1)
talk("the second last photo", ["open the second last photo", "close the photo"], spoke="Closed the photo", opened=ROHAN, photo=0)
talk("a chat without photos", ["open the photo from Sonam"], spoke="don't see a photo", front=EDITOR, photo=0)
talk("too far back", ["open the third last photo"], spoke="only see two", opened=ROHAN, photo=0)
talk("nobody by that name", ["open the photo from Zubin on WhatsApp"], spoke="couldn't find zubin", front=EDITOR, photo=0)
talk("a name, a comma, a message", ["Open WhatsApp and message Rohan, will connect at 10.", "yes"], [(ROHAN, "We'll connect at 10")])
talk("stop it, with nothing playing", ["Stop it."], spoke="Okay.", front=EDITOR)

for name, state, text, want in (("okay to nothing", {}, "Okay.", False),
                                ("okay to a draft", {"wa_draft": (time.time(), ROHAN, "hi")}, "Okay.", True),
                                ("thank you to a draft", {"wa_draft": (time.time(), ROHAN, "hi")}, "Thank you.", False),
                                ("okay as the message", {"wa_ask": (time.time(), {"name": ROHAN, "text": ""})}, "Okay.", True),
                                ("thanks as the message", {"wa_ask": (time.time(), {"name": ROHAN, "text": ""})}, "Thank you.", True),
                                ("okay while typing", {"typing": True}, "Okay.", False)):
    m = overlay.Brain(None, lambda *a, **k: None)
    m.tasks = tasks
    for k, v in state.items():
        setattr(m, k, v)
    if m.answers(text) != want:
        bad += 1
        print(f"FAIL {name}: {not want}")

for said, want in (("Rohan", ROHAN), ("rohan meta", ROHAN), ("notepad", None), ("design", "Design Team 2026"), ("rohan photos", None)):
    if ((whatsapp.clear_chat(CHATS, said) or {}).get("name")) != want:
        bad += 1
        print(f"FAIL clear_chat {said}")

if whatsapp.best_chat([{"name": "\U0001f600"}, {"name": "Sonam"}], "\U0001f600\U0001f600") is not None:
    bad += 1
    print("FAIL a name without letters matched a chat")

print("messages: all right" if not bad else f"messages: {bad} wrong")
sys.exit(1 if bad else 0)
