"""Check what Maya learns from corrections, and what she must not learn.   python tests/test_lessons.py"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import lessons  # noqa: E402

bad = 0


def same(what, got, want):
    global bad
    if got != want:
        bad += 1
        print(f"FAIL {what}: {got!r}, wanted {want!r}")


def kind(text):
    got = lessons.read(text)
    return got and got["kind"]


for said, want in [
    ("No, I meant close notepad", "fix"), ("no I said open notepad", "fix"), ("No, notepad.", "fix"),
    ("not notebook, notepad", "fix"), ("I meant the calculator", "fix"),
    ("That's wrong.", "wrong"), ("that's not what I meant", "wrong"), ("wrong app", "wrong"), ("no, that's not right", "wrong"),
    ("I wasn't talking to you", "talk"), ("we were just talking", "talk"), ("no, that wasn't for you", "talk"),
    ("When I say work mode, open VS Code", "teach"), ("from now on when I say shut it means close", "teach"),
    ("what have you learned from my corrections", "list"), ("show my corrections", "list"), ("what did I teach you", "list"),
    ("forget that correction", "forget"), ("forget everything I taught you", "forget"), ("forget what I just taught you", "forget"),
    # not about corrections at all
    ("open notepad", None), ("what's the weather", None), ("I had a long day", None), ("forget my wifi password", None),
    ("what's wrong with my laptop", None), ("no", None), ("remove milk from my tasks", None),
    ("nobody told me", None), ("what have you learned about me", None),
]:
    same(f"kind of {said!r}", kind(said), want)

for said, want in [("When I say work mode, open VS Code", ("work mode", "open vs code")),
                   ("when I say work mode open vs code", ("work mode", "open vs code")),
                   ("whenever I say shut it means close", ("shut", "close")),
                   ("if I say focus time then play lofi music on youtube", ("focus time", "play lofi music on youtube"))]:
    got = lessons.read(said)
    same(f"parts of {said!r}", (got["when"], got["do"]), want)

for before, said, want in [
    ("shut notepad", "no, I meant close notepad", "close notepad"), ("open notebook", "no, notepad", "open notepad"),
    ("open notebook", "not notebook, notepad", "open notepad"),
    ("what's the weather in pune", "no, mumbai", "what's the weather in mumbai"),
    ("play cesaria on youtube", "no, I said kesariya", "play kesariya on youtube"),
    ("I had a long day", "no, it was fine", ""), ("open notepad", "no, I meant to say thank you for that", ""),
]:
    same(f"{before!r} + {said!r}", lessons.corrected(before, lessons.read(said)), want)

with tempfile.TemporaryDirectory() as folder:  # never the real lessons.json
    book = lessons.Lessons(Path(folder) / "lessons.json")
    apply = lambda s: book.apply(s)[0]  # noqa: E731
    same("nothing learned yet", apply("shut notepad"), None)
    book.learn("shut notepad", "close notepad", "fixed", True)
    same("same words", apply("So, uh, shut notepad please"), "close notepad")
    same("another name", apply("shut chrome"), "close chrome")
    same("a request her rules know", apply("open chrome"), None)
    same("small talk", apply("I shut the door and went home for the day"), None)
    book.learn("open chrome", "open notepad", "fixed", False)
    same("changed your mind once", apply("open chrome"), None)
    book.learn("open chrome", "open notepad", "fixed", False)
    same("corrected twice", apply("open chrome"), "open notepad")
    book.learn("work mode", "open vs code and play lofi music on youtube", "taught", True)
    same("a phrase of your own", apply("work mode"), "open vs code and play lofi music on youtube")
    book.learn("shall we go", "", "talk", True)
    same("only talk", apply("shall we go?"), "")
    book.learn("ping rahul i am late", "message rahul on whatsapp saying i am late", "fixed", True)
    same("a message isn't sent on a near match", apply("ping rahul i am latte"), None)
    book.learn("nudge me at 5 pm", "remind me at 5 pm", "fixed", True)
    same("other numbers are another request", apply("nudge me at 6 pm"), None)
    same("kept on disk", lessons.Lessons(book.path).apply("shut notepad")[0], "close notepad")
    same("forget the last", [i["heard"] for i in book.forget(False)], ["nudge me at 5 pm"])
    book.forget(True)
    same("forget all", apply("shut notepad"), None)

import commands  # noqa: E402

for text, want in [("close notepad", ("close_app", {"name": "notepad"})), ("play lofi on youtube", ("play_youtube", {"query": "lofi"})),
                   ("press ctrl+t", ("press_keys", {"keys": "ctrl+t"})), ("mute", ("set_volume", {"change": "mute"})),
                   ("what are my tasks", ("list_tasks", {})), ("remind me at 5 pm to call the bank", ("set_reminder", {"when": "at 5 pm", "about": "call the bank"})),
                   ("I had a long day", None)]:
    same(f"training call for {text!r}", commands.from_request(text), want)

print("lessons: all right" if not bad else f"lessons: {bad} wrong")
sys.exit(1 if bad else 0)
