"""Whole conversations about sending a WhatsApp message, against a pretend WhatsApp. Nothing real is opened or sent.

    python tests/test_messages.py        # needs no microphone, model or window
"""
import asyncio
import contextlib
import io
import sys
import tempfile
import time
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
    best_chat = staticmethod(whatsapp.best_chat)

    def __init__(self, opened, front):
        self.opened, self.box, self.sent, self.front = opened, "", [], front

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


def talk(name, lines, sent=(), box="", spoke="", opened="Myself", front=WA, about=None):
    """Say lines one after the other; check what was sent, what's left in the box and Maya's last words."""
    global bad
    phone, said, log = Phone(opened, front), [], io.StringIO()

    async def go(folder):
        m = overlay.Brain(None, lambda *a, **k: None)
        m.tasks, m.lessons, m.whatsapp, m.computer = tasks, lessons.Lessons(Path(folder) / "l.json"), phone, Computer(phone)
        m.loop, m.by_hand, m.target = asyncio.get_running_loop(), False, front
        m.aim, m.apps = lambda: phone.front, None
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
    if phone.sent != list(sent) or phone.box != box or spoke not in (said or [""])[-1]:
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

if whatsapp.best_chat([{"name": "\U0001f600"}, {"name": "Sonam"}], "\U0001f600\U0001f600") is not None:
    bad += 1
    print("FAIL a name without letters matched a chat")

print("messages: all right" if not bad else f"messages: {bad} wrong")
sys.exit(1 if bad else 0)
