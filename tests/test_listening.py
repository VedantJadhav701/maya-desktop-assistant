"""Misheard app names, the second listen, and commands said while voice typing. Nothing real is opened.

    python tests/test_listening.py
"""
import asyncio
import contextlib
import io
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import lessons  # noqa: E402
import overlay  # noqa: E402
import tasks  # noqa: E402

bad = 0
APPS = tasks.Apps()
APPS.apps = [(tasks.norm(n), n, n) for n in ("Notepad", "Calculator", "Google Chrome", "Visual Studio Code", "Sticky Notes")]
APPS.loaded = 1e12  # don't read this computer's own list


def check(name, got, want):
    global bad
    if got != want:
        bad += 1
        print(f"FAIL {name}: {got!r}, wanted {want!r}")


def found(said):
    hit = APPS.find(said)
    return hit and hit[1]


for said, want in [("not bad", "Notepad"), ("NotFad", "Notepad"), ("notepad", "Notepad"), ("the door", None),
                   ("that way", None), ("my resume", None), ("vs code", "Visual Studio Code")]:
    check(f"find {said}", found(said), want)
for text, want in [("Start typing on NotFad. We will meet at 10.", ("notepad", "We will meet at 10.")),
                   ("start typing in notepad", ("notepad", "")), ("start typing in vs code hello", ("visual studio code", "hello")),
                   ("start typing here", None)]:
    check(text, tasks.typing_in(text, APPS), want)
for said, want in [("Uh, uh, delete all the, uh, things on Notepad.", "clear_text"), ("clear the text", "clear_text"),
                   ("delete all files in downloads", "forget"), ("delete all my tasks", "todo_clear"),
                   ("delete everything", "forget"), ("clear everything in my downloads", "chat")]:
    check(said, tasks.understand(said)["do"], want)
for text, want in [("Not bad, just tell me a joke.", "tell me a joke."), ("tell me a joke", None)]:
    check(text, (m := overlay.JUST_TELL.match(text)) and m[1], want)
check("an echo isn't an answer", overlay.hollow("Tell me a joke.", "Not bad, just tell me a joke."), True)


def maya(folder, second=""):
    m = overlay.Brain(None, lambda *a, **k: None)
    m.tasks, m.lessons, m.apps, m.did, m.hints = tasks, lessons.Lessons(Path(folder) / "l.json"), APPS, [], []
    m.words = type("W", (), {"fix": staticmethod(lambda t: (t, [])), "all": staticmethod(lambda: [])})
    m.loop = asyncio.get_running_loop()

    class Ears:
        async def transcribe(self, audio, hint=None, check=False):
            m.hints.append(hint)
            return second

    async def speak(text, **k):
        m.did.append(("say", text))

    def note(kind):
        async def f(x, *a, **k):
            m.did.append((kind, x))
        return f
    m.models, m.speak, m.done, m.close_app = Ears(), speak, note("done"), note("close")
    m.weather_said, m.type_into, m.run_steps = [], note("type"), note("steps")
    return m


def run(go):
    with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
        return asyncio.run(go(folder))


for first, second, want, asked in [
        ("but not bad", "Open Notepad.", "Open Notepad.", True),
        ("Not bad, how are you?", "Not bad, how are you?", "", True),
        ("Not bad, how are you?", "Notepad, how are you?", "", True),
        ("open the plutonium", "open calculator", "", True),  # nothing like what was said
        ("open notepad", "close notepad", "", False), ("tell me a story", "open notepad", "", False)]:
    async def go(folder):
        m = maya(folder, second)
        return await m.listen_again([0] * 16000, first), bool(m.hints)
    check(f"listen again to {first!r} -> {second!r}", run(go), (want, asked))

windows, tasks.find_windows = tasks.find_windows, lambda said, apps=None: ([5] if apps.find(said) else [], said)
try:
    for line, want in [("Stop typing and close notepad.", [("close", "notepad")]), ("So close not bad", [("close", "not bad")]),
                       ("stop typing", [("done", "Stopped typing")]), ("close the deal", [("type", 5)])]:
        async def go(folder):
            m = maya(folder)
            m.typing, m.aim = True, lambda: 5
            m.whatsapp = type("P", (), {"in_front": staticmethod(lambda: False), "window": staticmethod(lambda: 0)})

            async def close(intent):
                m.did.append(("close", intent["name"]))

            async def type_into(hwnd, text):
                m.did.append(("type", hwnd))
                return len(text)
            m.close_app, m.type_into = close, type_into
            await m.handle_turn(line)
            return m.did
        check(f"while typing: {line}", run(go), want)

    async def go(folder):
        m = maya(folder)
        await m.handle_turn("Start typing on NotFad. We will meet at 10.")
        return m.did
    check("start typing on", run(go), [("steps", ["switch to notepad", "type We will meet at 10."])])
finally:
    tasks.find_windows = windows


async def go(folder):
    m, asked = maya(folder), []

    class Net:
        async def weather(self, http, place):
            asked.append(place)
            return {}
        weather_words = staticmethod(lambda *a: ("Sunny.", "Sunny."))
    m.net, m.http, m.set = Net(), None, lambda *a: None
    for line in ("tell me the weather in that way", "Mumbai"):
        await m.handle_turn(line)
    return asked, m.did
check("a city she didn't catch", run(go), (["Mumbai"], [("say", "I didn't catch the city. Which one?"), ("say", "Sunny.")]))

for front, box, want in [(5, True, [["ctrl", "a"], ["delete"]]), (9, True, []), (5, False, [])]:
    async def go(folder):
        m, keys = maya(folder), []
        m.aim = lambda: 5

        async def on_ui(fn, *a):
            return fn(*a)

        async def field():
            return ""
        m.on_ui, m.field = on_ui, field
        m.computer = type("C", (), {"bring": staticmethod(lambda h: True), "foreground": staticmethod(lambda: front),
                                    "in_text_box": staticmethod(lambda: box), "press": staticmethod(keys.append)})
        await m.clear_text("")
        return keys
    check(f"clear the text, window {front} in front, in a text box: {box}", run(go), want)

print("listening: all right" if not bad else f"listening: {bad} wrong")
sys.exit(1 if bad else 0)
