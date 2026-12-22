"""What you teach Maya by correcting her, kept in lessons.json on this computer.

    "shut notepad" ... "no, I meant close notepad"    from then on "shut notepad" closes it, and "shut chrome" too
    "when I say work mode, open VS Code"              a phrase of your own
    "that's wrong"                                    she asks what you wanted, and learns from the answer
    "I wasn't talking to you"                         she leaves that sentence alone next time

Two rules keep her from learning nonsense. Something she already understood well is never replaced by one
"no, I meant ...": you may just have changed your mind, so it has to happen twice. And a lesson only swaps the
words: the new ones go through the same rules and questions as anything you say, so a lesson can't skip a "should
I send it?". training/make_data.py also uses the lessons to train her command model on how you really talk.
"""
import difflib
import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path

import tasks

ROOT = Path(__file__).resolve().parent
KEEP = 500
FILLER = re.compile(r"^(?:(?:so|uh|um|uhm|erm|yeah|yes|okay|ok|well|like|hey|maya|please|now|and)\b[\s,.]*)+"
                    r"|[\s,.]+(?:please|for me|thanks|thank you)$")
# Things you wouldn't want done on a near match: these need the very same words again.
EXACT = {"cancel", "forget", "todo_done", "wa_send", "agent", "saved_remove", "words_remove"}

NO = r"(?:(?:no|nope|nah|wrong|sorry|actually|wait)[\s,.!]+)"
MEANT = re.compile(rf"^{NO}*(?:i|what i) (?:meant|mean|said|wanted|asked you|asked)(?: was| is)?(?: for| that| you)?(?: to)?[\s,:]+(.+)$")
JUST_NO = re.compile(rf"^{NO}+(.+)$")
NOT_THIS = re.compile(rf"^{NO}*not ([\w' ]{{2,30}}?)[\s]*,[\s]*(?:but )?([\w' ]{{2,40}})$")
WRONG = re.compile(rf"^{NO}*(?:that's|that is|that was|this is|it's|you're|you are|you got (?:it|that)) (?:all |totally |just )?"
                   rf"(?:wrong|not right|not correct|incorrect|a mistake|not it|not what i (?:meant|said|asked(?: for)?|wanted))$"
                   rf"|^{NO}*(?:that's |it's )?(?:the )?wrong (?:one|app|thing|window)$"
                   rf"|^{NO}*(?:i didn't (?:say|ask for|mean|want) that|you (?:heard|understood) me wrong|you misunderstood(?: me)?)$")
TALK = re.compile(rf"^{NO}*(?:i (?:wasn't|was not|am not|'m not|'m not) (?:talking|speaking) to you|i wasn't asking you|"
                  rf"(?:i was|we were) (?:just|only) talking(?: to .{{1,30}})?|(?:that|it) (?:wasn't|was not) (?:for|to) you|"
                  rf"(?:that|it) wasn't a command)$")
TEACH = re.compile(r"^(?:.{1,40}?[\s,.]+)??(?:when(?:ever)?|if|every time) i say[\s,:]+(.+)$")
LINK = re.compile(r"[\s,]+(?:it means|that means|i mean|this means|you should|you have to|you need to|i want you to|then|do this)[\s,:]+")
MINE = r"(?:corrections?|lessons?)"
LIST = re.compile(rf"^(?:(?:show|tell|read)(?: me)? )?(?:what (?:have|did) (?:you learn(?:ed)?|i (?:teach|taught) you|i taught you)"
                  rf"(?: from (?:me|my {MINE}))?|what i(?:'ve)? taught you|(?:all )?(?:my|your|the) {MINE})$")
FORGET = re.compile(rf"^(?:forget|delete|remove|undo|clear) (?:(all)(?: of)? |(?:the )?(last) )?(?:(?:that|the|my|this|your) )?"
                    rf"(?:{MINE}|(everything|what|the thing) i(?:'ve| have)?(?: just)? taught you)$")


def key(text: str) -> str:
    """The sentence without the ums and pleases, so small differences don't matter."""
    t = tasks.clean(text)
    while (new := FILLER.sub("", t).strip(" ,.")) != t and new:
        t = new
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s+:.%'-]", " ", t)).strip(" .")


def do_of(text: str) -> str:
    return "steps" if tasks.steps(text) else tasks.understand(text)["do"]


def alike(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio()


def digits(text: str) -> list:
    return re.findall(r"\d+", tasks.digits(text.lower()))


# ---- What you said about the last thing ----------------------------------------------------------------------

def read(text: str) -> dict:
    """A correction or a lesson in what you just said, or None. Kinds: teach, fix, wrong, talk, list, forget."""
    t = tasks.clean(text)
    if m := FORGET.match(t):
        return {"kind": "forget", "all": bool(m[1]) or m[3] == "everything"}
    if LIST.match(t):
        return {"kind": "list"}
    if m := TEACH.match(t):
        rest = m[1]
        if link := LINK.search(rest):
            return {"kind": "teach", "when": rest[:link.start()].strip(" ,'\""), "do": rest[link.end():].strip(" ,'\"")}
        cuts = [m.start() for m in re.finditer(r"\s", rest)]
        cuts.sort(key=lambda i: rest[i - 1] != ",")  # a comma says where the phrase ends
        for i in cuts:
            when, do = rest[:i].strip(" ,'\""), rest[i:].strip(" ,'\"")
            if when and starts_command(do):
                return {"kind": "teach", "when": when, "do": do}
        return {"kind": "teach", "when": "", "do": ""} if re.match(r"(?:maya|from now on|next time|when|if|every)\b", t) else None
    if TALK.match(t):
        return {"kind": "talk"}
    if WRONG.match(t):
        return {"kind": "wrong"}
    if m := MEANT.match(t):
        return {"kind": "fix", "to": m[1].strip(" ,'\""), "meant": True}
    if m := NOT_THIS.match(t):
        return {"kind": "fix", "to": m[2].strip(), "not": m[1].strip(), "meant": False}
    if m := JUST_NO.match(t):
        return {"kind": "fix", "to": m[1].strip(), "meant": False}
    return None


def starts_command(text: str) -> bool:
    """Whether the words are a request from their first word on, not one with other words before it."""
    got = tasks.understand(text)
    return got["do"] != "chat" and not (got["do"] == "open" and not re.match(r"(?:please )?(?:open|launch|start|run|bring|fire|pull|show)\b", text))


def corrected(before: str, fix: dict) -> str:
    """The whole request you meant: "open notebook" + "no, notepad" -> "open notepad". "" if it isn't clear."""
    to = fix["to"]
    if starts_command(to) or tasks.steps(to):
        return to
    words, n = tasks.clean(before).split(), len(to.split())
    if n > 4 or not words:
        return ""
    if fix.get("not") and re.search(rf"\b{re.escape(fix['not'])}\b", " ".join(words)):
        new = re.sub(rf"\b{re.escape(fix['not'])}\b", lambda m: to, " ".join(words), count=1)
        return new if tasks.understand(new)["do"] != "chat" else ""
    intent = tasks.understand(before)
    value = next((str(intent[k]) for k in ("name", "query", "place") if intent.get(k)), "")
    if value and value.lower() in " ".join(words) and not digits(to):  # "weather in pune" + "no, mumbai"
        new = " ".join(words).replace(value.lower(), to, 1)
    else:  # the words that sound most like it
        spans = [(alike("".join(words[i:i + k]), to.replace(" ", "")), i, k)
                 for k in range(1, n + 2) for i in range(1, len(words) - k + 1)]
        if not spans or max(spans)[0] < 0.5:
            return ""
        _, i, k = max(spans)
        new = " ".join(words[:i] + [to] + words[i + k:])
    return new if tasks.understand(new)["do"] != "chat" else ""


def pattern(heard: str, means: str) -> tuple:
    """("shut *", "close *") from "shut notepad" and "close notepad": the same lesson for other names. Only when what
    they share is the name in the request, and the rest is more than filler. ("", "") if there is no such pattern."""
    if len(means.split()) == 1 and len(heard.split()) <= 2 and means in ("open", "close", "play", "type", "find", "click"):
        return f"{heard} *", f"{means} *"  # "when I say shut it means close"
    got = tasks.understand(means)
    if got["do"] not in ("open", "close", "switch", "youtube", "web_answer", "file", "click", "whatsapp_chat"):
        return "", ""
    value = str(got.get("name") or got.get("query") or "").lower()
    if len(value) < 3 or heard.count(value) != 1 or means.count(value) != 1:
        return "", ""
    a, b = heard.replace(value, "*"), means.replace(value, "*")
    rest = [w for w in re.findall(r"[a-z']+", a) if w not in {"the", "a", "my", "to", "on", "in", "it", "that", "me", "up", "i", "you"}]
    return (a, b) if rest and a != b else ("", "")


# ---- The lessons ---------------------------------------------------------------------------------------------

class Lessons:
    def __init__(self, path: Path = None):
        self.path, self.lock = path or ROOT / "lessons.json", threading.Lock()
        try:
            self.items = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.items = []

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def learn(self, heard: str, means: str, how: str, sure: bool) -> dict:
        """Keep one lesson. means is "" for "that wasn't a request". Returns it, or None if there's nothing in it."""
        h, m = key(heard), tasks.clean(means) if means else ""
        if not h or h == key(m) or len(h) > 200:
            return None
        with self.lock:
            old = next((i for i in self.items if i["heard"] == h), None)
            if old and old["means"] == m:
                old.update(count=old["count"] + 1, sure=old["sure"] or sure or old["count"] >= 1, how=how)
                self._save()
                return old
            self.items = [i for i in self.items if i["heard"] != h]
            a, b = pattern(h, m) if m else ("", "")
            item = {"heard": h, "means": m, "how": how, "sure": sure, "count": 1, "like": a, "like_means": b,
                    "made": datetime.now().isoformat(timespec="seconds")}
            self.items = (self.items + [item])[-KEEP:]
            self._save()
            return item

    def apply(self, text: str) -> tuple:
        """(what you mean by this, the lesson), or (None, None). "" means: just talk, not a request."""
        t = key(text)
        if not t:
            return None, None
        ready = [i for i in self.items if i["sure"]]
        for i in ready:
            if i["heard"] == t:
                return i["means"], i
        if tasks.understand(text)["do"] != "chat":
            return None, None  # her rules know this one: only the very same words change it
        for i in ready:
            if i["like"] and (m := re.fullmatch(re.escape(i["like"]).replace(r"\*", r"([\w .&+-]{2,40}?)"), t)) and \
                    len(m[1].split()) <= 4:
                new = i["like_means"].replace("*", m[1])
                if tasks.understand(new)["do"] != "chat":
                    return new, i
        best = max(ready, key=lambda i: alike(i["heard"], t), default=None)
        if best and best["means"] and len(t) >= 8 and alike(best["heard"], t) >= 0.9 and digits(best["heard"]) == digits(t) \
                and do_of(best["means"]) not in EXACT:
            return best["means"], best
        return None, None

    def drop(self, item: dict):
        with self.lock:
            self.items = [i for i in self.items if i is not item]
            self._save()

    def forget(self, everything: bool) -> list:
        """Forget the newest lesson, or all of them. Returns what was forgotten."""
        with self.lock:
            gone = self.items if everything else self.items[-1:]
            self.items = [] if everything else self.items[:-1]
            self._save()
            return gone
