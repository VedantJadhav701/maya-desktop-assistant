"""Make practice sentences for teaching FunctionGemma Maya's commands.

    python training/make_data.py        # writes training/data.jsonl

Every command gets many ways of saying it, the way people talk to a voice assistant: "so", "uh", "Maya,",
"can you", no punctuation, Indian English phrasings. About one in seven is small talk that should get no
command. Sentences in tests/bench.jsonl and tests/cases*.jsonl are left out, so the comparison stays fair.
The names of people here are made up.
"""
import json
import random
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import commands  # noqa: E402

R = random.Random(7)

APPS = ["notepad", "chrome", "spotify", "vs code", "calculator", "file explorer", "word", "excel", "powerpoint",
        "settings", "edge", "firefox", "teams", "zoom", "slack", "discord", "telegram", "paint", "outlook",
        "task manager", "terminal", "photos", "camera", "obs", "figma", "postman", "steam", "vlc", "notion"]
SITES = ["youtube", "gmail", "github", "linkedin", "amazon", "flipkart", "netflix", "instagram", "twitter",
         "google drive", "chatgpt", "stack overflow", "hacker news", "wikipedia", "google calendar", "leetcode"]
PEOPLE = ["Sam", "Rahul", "Priya", "Aman", "Neha", "Karan", "Asha", "Rohan", "Mom", "Dad", "Ankit", "Sneha",
          "Vikram", "Pooja", "the team group", "college friends", "family group"]
TIMES = ["at 5 pm", "at 7 am", "at 6:30", "at 9:15 am", "in 10 minutes", "in half an hour", "in 2 hours",
         "tomorrow at 10", "tomorrow morning at 8", "tonight at 9", "at noon", "in 45 minutes", "at 11:30 pm",
         "on friday at 4 pm", "in 5 minutes", "at 6 in the evening", "tomorrow at 3:30 pm"]
THINGS = ["call the bank", "drink water", "take my medicine", "stretch", "submit the assignment", "pay rent",
          "join the standup", "send the invoice", "check the oven", "call mom", "book train tickets",
          "push the code", "review the pull request", "go for a walk", "water the plants", "pick up the parcel",
          "renew the insurance", "reply to the client", "prepare for the interview", "charge the laptop"]
TASKS = ["finish the report", "fix the login bug", "buy groceries", "clean my desk", "write the blog post",
         "update my resume", "learn docker", "plan the trip", "deploy the website", "prepare slides for monday",
         "read the research paper", "train the model", "email the professor", "back up my photos",
         "test the robot arm", "set up the new laptop", "order a new charger", "finish the dataset"]
SONGS = ["kesariya", "lofi beats", "arijit singh songs", "tum hi ho", "a coldplay song", "rain sounds",
         "the latest mrbeast video", "how to make pasta", "python tutorial for beginners", "chaleya",
         "study music", "a cricket highlights video", "interstellar soundtrack", "punjabi songs"]
QUESTIONS = ["the capital of australia", "who invented the telephone", "how far is the moon", "the price of gold today",
             "who won the world cup in 2011", "what is quantum computing", "the population of india",
             "how many calories in a banana", "when is diwali this year", "the latest iphone price",
             "how to say thank you in japanese", "the distance from pune to mumbai", "who is the ceo of google",
             "how old is the taj mahal", "the boiling point of water", "the exchange rate of dollar to rupee"]
FILES = ["resume", "offer letter", "electricity bill", "project report", "screenshots from today", "aadhaar card",
         "the presentation from last week", "invoice", "tax documents", "the excel sheet I edited yesterday",
         "my notes", "the pdf I downloaded", "photos from the trip", "certificate"]
FACTS = ["my manager is Asha", "my wifi password is in the drawer", "I parked on level 2", "my standup is at 10",
         "my birthday is on march 3", "I prefer tea over coffee", "my laptop warranty ends in june",
         "the client meeting is every tuesday", "my gym is closed on sundays", "my team lead is Rohan"]
TARGETS = ["send", "submit", "next", "the login button", "sign up", "accept", "the search box", "download",
           "the settings icon", "save", "cancel", "the first result", "play", "the menu", "reply", "attach"]
TYPED = ["hello world", "see you tomorrow", "thanks for the update", "I will send it by evening",
         "meeting at 5", "good morning everyone", "let me check and get back to you", "sounds good"]
GOALS = ["book a cab to the airport on uber", "fill this form with my details", "order a pizza on zomato",
         "find a cheap flight to delhi on make my trip", "apply to this job on linkedin",
         "search amazon for wireless earbuds under 2000", "create a new repository on github called robot-arm",
         "sign up for the newsletter on this page", "add this product to my cart", "find hotels in goa for next weekend",
         "compose an email to the professor in gmail", "download the latest release from github",
         "check my bank balance on the website", "go to flipkart and compare the two phones",
         "rename all the screenshots in this folder", "post this photo on instagram"]
CHAT = ["how are you", "tell me a joke", "I'm so tired today", "you're awesome", "what's your name",
        "good morning", "good night maya", "I had a great day", "what can you do", "thanks a lot",
        "that's all for now", "okay cool", "I don't know what to do", "do you like music", "I'm bored",
        "why is the sky blue", "can you help me think", "let's talk about robots", "I failed my exam",
        "I got the job", "what should I eat for dinner", "we should build something cool", "never mind",
        "who made you", "that was funny", "I need some motivation", "hmm let me think", "no nothing",
        "I'm back", "sorry wrong button", "my day was long", "explain recursion to me simply"]

LEADS = ["", "", "", "", "so ", "maya ", "maya, ", "hey maya ", "okay ", "can you ", "could you ", "please ",
         "uh ", "so like ", "now ", "hey ", "okay so ", "one sec ", "just "]
TAILS = ["", "", "", "", " please", " for me", " now", " quickly", " right now", " yaar", " na"]


def say(text: str) -> str:
    """Make it sound spoken: a lead, a tail, and the casing and punctuation Whisper might give it."""
    lead = R.choice(LEADS)
    if lead in ("can you ", "could you ", "please ") and re.match(r"(?:what|where|who|how|when|is|are|do|i |my )", text):
        lead = ""
    s = lead + text + R.choice(TAILS)
    s = re.sub(r"\s+", " ", s).strip()
    r = R.random()
    if r < 0.45:
        s = s[0].upper() + s[1:] + ("?" if re.match(r"(?:what|where|who|how|when|is|are|do|can|could)\b", s, re.I) else ".")
    elif r < 0.55:
        s = s[0].upper() + s[1:]
    return s


def pick(*xs):
    return R.choice(xs)


def examples():
    """(sentence, command name or None, args)"""
    for _ in range(140):
        a = pick(*APPS, *SITES)
        yield say(pick(f"open {a}", f"launch {a}", f"start {a}", f"fire up {a}", f"bring up {a}", f"go to {a}",
                       f"take me to {a}", f"i want to open {a}", f"pull up {a}", f"get {a} open")), "open_app", {"name": a}
    for _ in range(90):
        a = pick(*APPS, *SITES)
        yield say(pick(f"close {a}", f"shut {a}", f"quit {a}", f"close the {a} tab", f"kill {a}", f"exit {a}",
                       f"get rid of {a}", f"close {a} window")), "close_app", {"name": a}
    for _ in range(220):
        t, w = pick(*THINGS), pick(*TIMES)
        s = pick(f"remind me {w} to {t}", f"remind me to {t} {w}", f"{w} remind me to {t}",
                 f"set a reminder {w} to {t}", f"ping me {w} to {t}", f"don't let me forget to {t} {w}",
                 f"i need to {t} {w}, remind me", f"can you remind me {w} that i have to {t}",
                 f"put a reminder to {t} {w}", f"nudge me {w} to {t}")
        yield say(s), "set_reminder", {"about": t, "when": w}
    for _ in range(60):
        w = pick("at 6", "at 6:30 am", "at 7", "for 5:45 am", "at 8 am", "at 7:15", "for 6 tomorrow")
        yield say(pick(f"wake me up {w}", f"set an alarm {w}", f"alarm {w}", f"put an alarm {w}",
                       f"i want to wake up {w}")), "set_reminder", {"when": w.replace("for ", "at ")}
        d = pick("5 minutes", "10 minutes", "25 minutes", "1 hour", "90 seconds", "15 minutes")
        yield say(pick(f"set a timer for {d}", f"timer {d}", f"start a {d} timer", f"count down {d}")), \
            "set_reminder", {"when": f"in {d}"}
    for _ in range(45):
        yield say(pick("what are my reminders", "do i have any reminders", "what alarms do i have", "show my reminders",
                       "list my reminders", "did you set the reminder", "have you set my alarm",
                       "when is my next reminder", "any reminders for today")), "list_reminders", {}
    for _ in range(150):
        t = pick(*TASKS)
        s = pick(f"add {t} to my tasks", f"add {t} to my to-do list", f"put {t} on my list", f"new task {t}",
                 f"add a task to {t}", f"i need to {t}, add it to my tasks", f"note down a task {t}",
                 f"save a task {t}", f"put {t} in my to do", f"add task: {t}")
        yield say(s), "add_tasks", {"tasks": t}
    for _ in range(50):
        a, b = R.sample(TASKS, 2)
        yield say(pick(f"add {a} and {b} to my tasks", f"add tasks {a}, {b}", f"put {a} and also {b} on my list",
                       f"add two tasks, first {a} and second {b}")), "add_tasks", {"tasks": f"{a}; {b}"}
    for _ in range(50):
        yield say(pick("what are my tasks", "what's on my to do list", "read my tasks", "what do i have to do",
                       "show my to-do list", "what tasks are pending", "what's left on my list",
                       "which tasks are remaining", "tell me my tasks")), "list_tasks", {}
    for _ in range(70):
        t = pick(*TASKS)
        yield say(pick(f"i finished {t}", f"mark {t} as done", f"{t} is done", f"cross off {t}",
                       f"i'm done with {t}", f"remove {t} from my tasks", f"tick off {t}", f"completed {t}")), \
            "finish_task", {"task": t}
    for _ in range(130):
        q = pick(*SONGS)
        yield say(pick(f"play {q} on youtube", f"play {q}", f"put on {q}", f"youtube {q}", f"search youtube for {q}",
                       f"open youtube and play {q}", f"i want to listen to {q}", f"can you play {q} on youtube",
                       f"find {q} on youtube")), "play_youtube", {"query": q}
    keys = [("press enter", "enter"), ("hit enter", "enter"), ("press tab", "tab"), ("press escape", "escape"),
            ("hit escape", "escape"), ("press backspace", "backspace"), ("press ctrl+t", "ctrl+t"),
            ("press control c", "ctrl+c"), ("copy this", "ctrl+c"), ("copy that", "ctrl+c"),
            ("paste it", "ctrl+v"), ("paste here", "ctrl+v"), ("undo that", "ctrl+z"), ("undo", "ctrl+z"),
            ("redo", "ctrl+y"), ("select everything", "ctrl+a"), ("select all the text", "ctrl+a"),
            ("save this file", "ctrl+s"), ("save it", "ctrl+s"), ("new tab", "ctrl+t"), ("open a new tab", "ctrl+t"),
            ("close this tab", "ctrl+w"), ("reopen the closed tab", "ctrl+shift+t"), ("refresh the page", "f5"),
            ("reload this page", "f5"), ("go back", "alt+left"), ("go forward", "alt+right"),
            ("next line", "enter"), ("give me a new line", "enter"), ("find on this page", "ctrl+f"),
            ("zoom in", "ctrl+="), ("zoom out", "ctrl+-"), ("press alt tab", "alt+tab"), ("press f2", "f2"),
            ("press the delete key", "delete"), ("take a screenshot", "win+shift+s")]
    for _ in range(170):
        s, k = R.choice(keys)
        yield say(s), "press_keys", {"keys": k}
    for _ in range(80):
        a = pick("play_pause", "next", "previous")
        s = {"play_pause": pick("pause the music", "pause", "resume the song", "play it", "stop the video",
                                "pause this video", "continue playing", "unpause"),
             "next": pick("next song", "skip this song", "skip", "play the next track", "next video", "skip this"),
             "previous": pick("previous song", "go back a song", "play the last track again", "previous track")}[a]
        yield say(s), "media", {"action": a}
    for _ in range(90):
        c, s = R.choice([("up", "volume up"), ("up", "turn it up"), ("up", "make it louder"), ("up", "increase the volume"),
                         ("up", "louder please"), ("down", "volume down"), ("down", "turn it down"), ("down", "too loud"),
                         ("down", "lower the volume"), ("down", "make it quieter"), ("mute", "mute"),
                         ("mute", "mute the sound"), ("mute", "silence"), ("unmute", "unmute"), ("unmute", "turn the sound back on"),
                         ("50", "set volume to 50"), ("30", "volume 30 percent"), ("100", "full volume"),
                         ("70", "put the volume at 70"), ("20", "set the sound to 20")])
        yield say(s), "set_volume", {"change": c}
    for _ in range(60):
        d = pick("up", "down")
        yield say(pick(f"scroll {d}", f"scroll {d} a bit", f"go {d} a little", f"scroll {d} please",
                       f"move the page {d}", f"page {d}")), "scroll", {"direction": d}
    for _ in range(110):
        t = pick(*TARGETS)
        yield say(pick(f"click {t}", f"click on {t}", f"press the {t} button", f"tap {t}", f"hit {t}",
                       f"click the {t} button", f"select {t}", f"press {t}")), "click", {"target": t}
    for _ in range(90):
        t = pick(*TYPED)
        yield say(pick(f"type {t}", f"write {t}", f"type out {t}", f"write {t} in here", f"type in {t}",
                       f"enter the text {t}", f"put {t} in the box")), "type_text", {"text": t}
    screen = [("summarize", "", "summarize this"), ("summarize", "", "summarize this page"), ("summarize", "", "give me the gist of this"),
              ("summarize", "", "what is this page about"), ("summarize", "", "tldr this"), ("summarize", "", "summarize the screen"),
              ("summarize", "", "sum this up"), ("summarize", "", "what's on my screen"), ("summarize", "", "read this and tell me the main points"),
              ("explain", "", "explain this"), ("explain", "", "explain this error"), ("explain", "", "what does this code do"),
              ("explain", "", "help me understand this"), ("translate", "hindi", "translate this to hindi"),
              ("translate", "english", "translate this into english"), ("translate", "marathi", "what does this say in marathi"),
              ("translate", "spanish", "translate the selected text to spanish"), ("rewrite", "polite", "make this more polite"),
              ("rewrite", "professional", "rewrite this professionally"), ("rewrite", "shorter", "make this shorter"),
              ("rewrite", "grammar", "fix the grammar in this"), ("rewrite", "formal", "make this email more formal"),
              ("ask", "which is the cheapest", "which one is the cheapest here"), ("ask", "what is the total", "what's the total on this bill"),
              ("ask", "who sent this", "who sent this email"), ("ask", "which flight is fastest", "which flight here is the fastest"),
              ("ask", "what is the deadline", "what's the deadline mentioned here"), ("ask", "is there an error", "is there any error on the screen")]
    for _ in range(170):
        task, detail, s = R.choice(screen)
        yield say(s), "read_screen", ({"task": task, "detail": detail} if detail else {"task": task})
    for _ in range(140):
        q = pick(*QUESTIONS)
        s = pick(f"look up {q}", f"search for {q}", f"google {q}", f"what is {q}", f"find out {q}",
                 f"search the web for {q}", f"tell me {q}", f"check online {q}")
        s = re.sub(r"\bwhat is (who|how|what|when)\b", r"\1", s)
        yield say(s), "web_search", {"query": q}
    for _ in range(70):
        place, day = pick("", "", "pune", "mumbai", "delhi", "bangalore", "london"), pick("today", "tomorrow", "")
        s = pick(f"what's the weather{' in ' + place if place else ''} {day}", f"will it rain {day or 'today'}",
                 f"how hot is it{' in ' + place if place else ''}", f"do i need an umbrella {day or 'today'}",
                 f"weather{' in ' + place if place else ''} {day}", f"is it going to be cold {day or 'tonight'}")
        args = {k: v for k, v in (("place", place), ("day", day)) if v and v in s}
        yield say(s.strip()), "weather", args
    for _ in range(60):
        yield say(pick("check my whatsapp", "any new messages on whatsapp", "did anyone message me",
                       "what's new on whatsapp", "read my whatsapp messages", "do i have unread whatsapp messages",
                       "anything important on whatsapp", "check whatsapp for me")), "check_whatsapp", {}
    for _ in range(70):
        p = pick(*PEOPLE)
        yield say(pick(f"read my chat with {p}", f"what did {p} say", f"open {p}'s chat on whatsapp",
                       f"check {p} on whatsapp", f"what's {p} saying on whatsapp", f"read the {p} messages",
                       f"show me the last messages from {p}")), "read_whatsapp_chat", {"name": p}
    msgs = ["I'm running late", "call me when you're free", "happy birthday", "I'll be there in 10 minutes",
            "can we meet tomorrow", "send me the notes", "reached home", "the meeting is postponed", "good night",
            "on my way", "please check the document", "let's catch up this weekend"]
    for _ in range(130):
        p, m = pick(*PEOPLE), pick(*msgs)
        yield say(pick(f"message {p} on whatsapp saying {m}", f"tell {p} on whatsapp that {m}", f"whatsapp {p} {m}",
                       f"send {m} to {p} on whatsapp", f"text {p} that {m}", f"send a whatsapp to {p}: {m}",
                       f"message {p} {m}", f"let {p} know on whatsapp that {m}")), "send_whatsapp", {"message": m, "name": p}
    for _ in range(80):
        f = pick(*FILES)
        yield say(pick(f"find my {f}", f"where is my {f}", f"open my {f}", f"search for my {f} file",
                       f"find the {f}", f"locate {f} on my computer", f"show me {f}")), "find_file", {"query": f}
    for _ in range(70):
        f = pick(*FACTS)
        yield say(pick(f"remember that {f}", f"remember {f}", f"keep in mind that {f}", f"note that {f}",
                       f"don't forget that {f}", f"save this: {f}")), "remember", {"fact": f}
    for _ in range(45):
        q = pick("", "", "who is my manager", "what's my wifi password", "where did i park", "when is my standup",
                 "when is my birthday")
        s = q or pick("what do you remember about me", "what do you know about me", "what have i told you",
                      "tell me what you remember")
        yield say(s), "recall", ({"question": q} if q else {})
    for _ in range(80):
        a, s = R.choice([("minimize_all", "minimize everything"), ("minimize_all", "show the desktop"),
                         ("minimize_all", "hide all windows"), ("minimize_all", "go to desktop"),
                         ("minimize_all", "minimize all"), ("maximize", "maximize this window"),
                         ("maximize", "make this full screen"), ("maximize", "make the window bigger"),
                         ("minimize", "minimize this"), ("minimize", "hide this window")])
        yield say(s), "window", {"action": a}
        app = pick(*APPS[:12])
        yield say(pick(f"switch to {app}", f"go back to {app}", f"jump to {app}", f"bring {app} to the front",
                       f"show me {app} window")), "window", {"action": "switch", "app": app}
    for _ in range(40):
        a = pick("start", "stop")
        s = pick("take notes of this meeting", "start taking notes", "note down this call", "take notes of this lecture",
                 "record notes for this meeting") if a == "start" else \
            pick("stop taking notes", "stop the notes", "the meeting is over, stop notes", "end the notes")
        yield say(s), "take_notes", {"action": a}
    for _ in range(150):
        g = pick(*GOALS)
        yield say(pick(f"{g}", f"can you {g}", f"agent, {g}", f"do it yourself: {g}", f"take over and {g}",
                       f"{g} by yourself", f"go ahead and {g}", f"i want you to {g}")), "do_task", {"goal": g}
    for _ in range(330):
        yield say(pick(*CHAT)), None, {}


def core(said: str) -> str:
    """The sentence without the leads and tails said around it: near-copies of a test sentence look the same."""
    s = re.sub(r"[^a-z0-9' ]", " ", said.lower())
    s = re.sub(r"\b(?:so|maya|hey|okay|can you|could you|please|uh|like|now|one sec|just|for me|quickly|right now|"
               r"yaar|na|the|a|an|my|on|this)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def from_lessons() -> list:
    """What you taught Maya by correcting her (lessons.json, only on your computer). A few copies of each, said a
    little differently: real sentences are worth more than made-up ones."""
    path = HERE.parent / "lessons.json"
    items = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    rows, used = [], 0
    for i in items:
        if not i["sure"]:
            continue
        call = commands.from_request(i["means"]) if i["means"] else (None, {})
        if not call:
            continue
        used += 1
        for said in {i["heard"], *(say(i["heard"]) for _ in range(4))}:
            rows.append({"said": said, "call": call[0], "args": call[1]})
    if items:
        print(f"{used} of {len(items)} lessons used, {len(rows)} examples")
    return rows


def main():
    held = set()
    for name in ("bench.jsonl", "cases.jsonl", "cases.local.jsonl"):
        p = HERE.parent / "tests" / name
        if p.exists():
            held |= {core(json.loads(x)["said"])
                     for x in p.read_text(encoding="utf-8").splitlines() if x.strip() and not x.lstrip().startswith("//")}
    seen, rows, dropped = set(), [], 0
    for said, name, args in examples():
        key = re.sub(r"[^a-z0-9 ]", "", said.lower()).strip()
        if core(said) in held:
            dropped += 1
            continue
        if key in seen:
            continue
        seen.add(key)
        rows.append({"said": said, "call": name, "args": args})
    taught = from_lessons()
    said = {r["said"].lower() for r in taught}
    rows = [r for r in rows if r["said"].lower() not in said] + taught
    R.shuffle(rows)
    out = HERE / "data.jsonl"
    out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    kinds = {}
    for r in rows:
        kinds[r["call"] or "none"] = kinds.get(r["call"] or "none", 0) + 1
    assert all(r["call"] in commands.NAMES for r in rows if r["call"]), "a command that isn't in commands.TOOLS"
    print(f"{len(rows)} examples ({dropped} left out because they're in the test sets) -> {out}")
    print(", ".join(f"{k} {v}" for k, v in sorted(kinds.items(), key=lambda kv: -kv[1])))


if __name__ == "__main__":
    main()
