"""Whole conversations with corrections, through Maya's real handling. Nothing is opened: what she would do is noted.

    python tests/test_corrections.py        # needs no microphone, model or window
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
import tasks  # noqa: E402
from overlay import Brain  # noqa: E402

bad = 0


def maya(folder):
    m = Brain(None, lambda *a, **k: None)
    m.tasks, m.lessons, m.did, m.spoke = tasks, lessons.Lessons(Path(folder) / "lessons.json"), [], []
    m.offline = set()  # what fails

    async def handle(text):  # in place of doing it
        m.did.append(tasks.clean(text))
        if tasks.clean(text) in m.offline:
            m.outcome = "failed"

    async def speak(text, **k):
        m.spoke.append(text)
        return text
    m.handle, m.speak = handle, speak
    return m


def talk(name, lines, did, also=lambda m: True, setup=lambda m: None):
    global bad
    with tempfile.TemporaryDirectory() as folder:
        m = maya(folder)
        setup(m)

        async def go():
            for line in lines:
                await m.handle_turn(line)
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            asyncio.run(go())
        if m.did != did or not also(m):
            bad += 1
            print(f"FAIL {name}\n  did    {m.did}\n  wanted {did}\n  spoke  {m.spoke}\n  {[(i['heard'], i['means'], i['sure']) for i in m.lessons.items]}\n{log.getvalue()}")


talk("learns a word she didn't know", ["shut notepad", "No, I meant close notepad.", "shut notepad", "shut chrome"],
     ["shut notepad", "close notepad", "close notepad", "close chrome"])
talk("asks after that's wrong", ["shut notepad", "that's wrong", "close notepad", "shut notepad"],
     ["shut notepad", "close notepad", "close notepad"], lambda m: "What should I have done?" in m.spoke[0])
talk("one change of mind teaches nothing", ["open chrome", "no, open notepad", "open chrome"],
     ["open chrome", "open notepad", "open chrome"], lambda m: not [i for i in m.lessons.items if i["sure"]])
talk("small talk isn't tied to the next request", ["how are you", "no, open notepad", "how are you"],
     ["how are you", "open notepad", "how are you"])
talk("another city isn't a lesson", ["what's the weather in pune", "no, mumbai", "what's the weather in pune"],
     ["what's the weather in pune", "what's the weather in mumbai", "what's the weather in pune"])
talk("saying it again counts the second time", ["shutt down the notepad app", "close the notepad app"] * 2 + ["shutt down the notepad app"],
     ["shutt down the notepad app", "close the notepad app"] * 2 + ["close the notepad app"])
talk("not talking to you", ["the notepad thing is annoying", "I wasn't talking to you", "the notepad thing is annoying"],
     ["the notepad thing is annoying"])
talk("a phrase of your own", ["when I say work mode, open notepad", "work mode"], ["open notepad"])
talk("a wrong lesson is dropped", ["when I say work mode, open notepad", "work mode", "no, I meant open calculator", "work mode"],
     ["open notepad", "open calculator", "open calculator"])
talk("forgetting", ["when I say work mode, open notepad", "forget that correction", "work mode"], ["work mode"])
talk("no lesson from things she can't do", ["when I say boost, make coffee", "boost"], ["boost"])
talk("no is an answer while she waits", ["no, open notepad"], ["no, open notepad"],
     setup=lambda m: setattr(m, "pending", {"task": "x"}))
talk("what failed can be corrected", ["open notbuk", "no, I meant open notepad", "open notbuk"],
     ["open notbuk", "open notepad", "open notepad"], setup=lambda m: m.offline.add("open notbuk"))

async def stops_when_a_step_fails():
    with tempfile.TemporaryDirectory() as folder:
        m = maya(folder)
        m.computer = type("C", (), {"foreground": staticmethod(lambda: 1)})

        async def one(part, routed=False):
            m.did.append(part)
            m.outcome = "failed" if part == "open notbuk" else ""
        m.handle_one = one
        await m.run_steps(["open notbuk", "type hello"])
        first, m.did, m.outcome = m.did, [], ""
        await m.run_steps(["volume up", "mute"])
        return first, m.did, m.in_steps
with contextlib.redirect_stdout(io.StringIO()):
    got = asyncio.run(stops_when_a_step_fails())
if got != (["open notbuk"], ["volume up", "mute"], False):
    bad += 1
    print("FAIL steps after a failure:", got)



async def asks_what_you_meant(answers):
    """The model's guess is one she may not act on: she asks first."""
    with tempfile.TemporaryDirectory() as folder:
        m = maya(folder)
        real, did = Brain.handle, []
        m.handle = lambda text: real(m, text)

        async def one(text, routed=False):
            if text == "get rid of notepad" and not routed:
                m.meant = (time.time(), "close notepad", text)
            else:
                did.append(text)
        m.handle_one = one
        for a in answers:
            await m.handle_turn(a)
        return did, [(i["heard"], i["means"]) for i in m.lessons.items], m.spoke

for answers, did, learned in [
    (["get rid of notepad", "yes"], ["close notepad"], [("get rid of notepad", "close notepad")]),
    (["get rid of notepad", "no, open calculator"], ["open calculator"], [("get rid of notepad", "open calculator")]),
    (["get rid of notepad", "no", "open calculator"], ["open calculator"], [("get rid of notepad", "open calculator")]),
    (["get rid of notepad", "what's the weather"], ["what's the weather"], []),
]:
    with contextlib.redirect_stdout(io.StringIO()):
        got = asyncio.run(asks_what_you_meant(answers))
    if got[:2] != (did, learned):
        bad += 1
        print(f"FAIL {answers}: {got}")

from overlay import hollow  # noqa: E402

for answer, said, want in [("I have clicked.", "Yes, I have clicked.", True), ("Put the blue one over there.", "put the blue one over there", True),
                           ("Message the team, we'll meet at ten.", "message on the team that we'll meet at ten", True),
                           ("Okay, I sent it.", "send that thing", True),
                           ("I'm sorry to hear you had a long day.", "I had a long day today", False),
                           ("Hello! How are you?", "hello", False), ("Maya will message Sam at ten.", "you should message sam", True),
                           ("Maya can see the chat, and she can message Sam.", "yeah, you can message to him", True),
                           ("I'll message Sam now.", "text to sam", True), ("I'm Maya, your helper.", "who are you", False),
                           ("Maya can open apps and play music.", "what can you do", False),
                           ("I'll call you Sam from now on.", "call me sam", False), ("I'm doing well, thank you.", "how are you", False),
                           ("Try short sessions every day.", "how do I learn faster", False)]:
    if hollow(answer, said) != want:
        bad += 1
        print(f"FAIL hollow({answer!r}, {said!r}) should be {want}")

print("corrections: all right" if not bad else f"corrections: {bad} wrong")
sys.exit(1 if bad else 0)
