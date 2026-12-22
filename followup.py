"""Follow-ups: "add it to my tasks", "remind me about that at 5", "send that to Sam", "play the second one".

Words like "it" and "that" point back at something said a moment ago. Maya's rules read one sentence at a
time, so before they see a follow-up, the language model rewrites it as a request that makes sense on its own:

    Maya: "Your interview with Acme is at 10:30 tomorrow."
    You:  "add it to my tasks"  ->  "add interview with Acme at 10:30 tomorrow to my tasks"

This is how voice assistants carry context over (contextual query rewriting: Rastogi et al., NAACL 2019;
Gupta and Mathias, 2019). The rewrite may only use words from your sentence and the last few turns, so the
model can't slip in something nobody said.
"""
import re

# Words that point back at something said before.
ON = True  # tests/run_followups.py: 12 of 14 with qwen3:1.7b; a wrong rewrite is rejected, not acted on
REFERS = re.compile(r"\b(?:it|that|this|them|those|these|him|her|there|the same|again|same one|"
                    r"the (?:first|second|third|fourth|last|other|next|previous) one|another one|one more|"
                    r"the (?:first|second|third|fourth|last) (?:video|result|link|chat|message|task|reminder))\b")
# Requests whose words point at the screen or the window in front, not at the conversation.
ABOUT_SCREEN = {"screen", "look", "click", "keys", "type", "type_mode", "window", "media", "volume", "switch", "find", "close", "recall_seen", "notes_start", "notes_stop", "agent", "todo_done", "cancel",
                "todo_list", "list", "whatsapp", "voice_log"}
FILLER = {"a", "an", "the", "to", "of", "in", "on", "at", "for", "and", "or", "is", "it", "that", "this", "my", "me",
          "i", "you", "your", "please", "can", "could", "would", "will", "add", "put", "set", "remind", "send", "play",
          "open", "show", "tell", "about", "with", "from", "into", "as", "be", "do", "make", "also", "too", "so",
          "then", "now", "list", "tasks", "task", "reminder", "reminders", "message", "whatsapp", "on", "up", "by",
          "today", "tomorrow", "tonight", "morning", "evening", "afternoon", "night", "am", "pm", "say", "saying",
          "him", "her", "them", "us", "search", "google", "youtube", "find", "look", "write", "note", "save", "keep",
          "to-do", "todo", "again", "one", "video", "song", "first", "second", "third", "last", "next"}

PROMPT = """You help a voice assistant called Maya understand follow-ups. The user's new words may point back at the conversation with "it", "that", "them", "the second one" and the like.
Rewrite the new words as one complete request that makes sense on its own: replace each word that points back with the thing it means, taken from the conversation. Keep the user's own wording otherwise. Don't answer the request and don't add anything nobody said.
If the new words don't point back at the conversation, return them unchanged.
Reply with JSON only: {"request": "..."}

Examples:
Conversation:
User: what's the weather in Pune tomorrow
Maya: Tomorrow in Pune it will be sunny, around 31 degrees.
New words: remind me about that at 8 am
{"request": "remind me at 8 am about the weather in Pune tomorrow"}

Conversation:
User: add call the bank to my tasks
Maya: Okay, I added call the bank to your tasks.
New words: and remind me about it at 5
{"request": "remind me at 5 to call the bank"}

Conversation:
User: look up when the world cup final is
Maya: The world cup final is on July 19th in New York.
New words: add that to my tasks
{"request": "add the world cup final on July 19th to my tasks"}

Conversation:
User: read my chat with Neha
Maya: Neha said: can you send the slides tonight?
New words: tell her I'll send them by 9
{"request": "message Neha on whatsapp saying I'll send them by 9"}

Conversation:
User: what's on my screen
Maya: It's a bill from the gas company, due on the 25th.
New words: remind me about it on the 24th at 6 pm
{"request": "remind me on the 24th at 6 pm about the gas bill"}

Conversation:
User: play kesariya on youtube
Maya: Playing Kesariya on YouTube.
New words: play it again
{"request": "play kesariya on youtube"}

Conversation:
User: open notepad
Maya: Sure, I'm opening Notepad now.
New words: what time is it
{"request": "what time is it"}"""


# "it" that points at nothing: "what time is it", "is it raining", "that's all", "scratch that"
DUMMY = re.compile(r"\b(?:what time is it|is it (?:going|raining|hot|cold|sunny|true|okay|ok|possible)|how is it going|"
                   r"it's (?:fine|okay|ok|alright|cold|hot|late|early|raining)|that's (?:it|all|fine|okay|ok|right|great|cool)|"
                   r"(?:scratch|forget|never ?mind|undo|cancel|stop|leave) (?:that|it|this)|that's all|is that (?:right|correct)|"
                   r"i (?:like|love|hate) (?:it|that)|do it|got it|thank you for that|thanks for that)\b")


def needs_rewrite(text: str, intent: dict, turns: list) -> bool:
    """Should the model look at this sentence with the conversation? Only when it points back at something,
    something was said recently, and it isn't about the screen ("summarize this" means what's on screen)."""
    t = text.lower()
    # "a message that we'll be late", "remember that my gym is closed": here "that" only joins two parts
    t = re.sub(r"\bthat (?=(?:i|we|you|he|she|they|it|the|my|our|your|there|will|this)\b)", " ", t)
    if intent.get("typed"):  # "send it": what's in the message box
        return False
    if intent.get("do") == "wa_send" and not intent.get("text"):  # "message him": who that is, she looks up in WhatsApp
        return False
    if not ON or not turns or not REFERS.search(t) or intent.get("do") in ABOUT_SCREEN or DUMMY.search(t):
        return False
    if intent.get("do") == "save_later":
        # "remind me about that" usually means the page on screen, but right after Maya told you something,
        # "that" or "it" means what she said. "this" stays the screen.
        return bool(re.search(r"\b(?:it|that|them)\b", t)) and len(turns[-1][1] or "") > 40
    if intent.get("do") == "chat":
        return True
    # The rules understood the kind of request, but its content is only a pointer: "remind me about it at 5".
    content = " ".join(str(intent.get(k) or "") for k in ("text", "name", "query", "task", "items", "words"))
    content = re.sub(r"\b(?:remind me|at \d[\d:.]*\s*(?:am|pm)?|in \d+ \w+|tomorrow|today|tonight)\b", " ", content.lower())
    left = [w.strip("'") for w in re.findall(r"[a-z']+", content) if w.strip("'") not in FILLER]
    return not left


def build(turns: list, text: str) -> list:
    """Messages for the model: the last few turns, then the new words."""
    lines = []
    for said, reply in turns[-3:]:
        lines.append(f"User: {said}")
        if reply:
            lines.append(f"Maya: {reply[:300]}")
    convo = "\n".join(lines)
    return [{"role": "system", "content": PROMPT},
            {"role": "user", "content": f"Conversation:\n{convo}\nNew words: {text}"}]


def same_kind(before: str, after: str) -> bool:
    """A rewrite may fill in what "it" means, never change what you asked for: "add it to my tasks" stays a task.
    Small talk ("chat") and "remind me about that" (save_later) may become a real request."""
    return before in ("chat", "save_later") or before == after


def words(text: str) -> set:
    return {w for w in re.findall(r"[a-z0-9']+", text.lower())}


def check(rewritten: str, turns: list, text: str) -> str:
    """The rewrite if it only uses words from the conversation and the new words, else ""."""
    rewritten = (rewritten or "").strip().strip('"')
    if not rewritten or len(rewritten) > 300:
        return ""
    allowed = words(text) | {w for said, reply in turns[-3:] for w in words(said) | words(reply or "")}
    new = [w for w in words(rewritten) if w not in allowed and w not in FILLER and not w.isdigit()]
    return "" if new else rewritten


def parse(out: str) -> str:
    import json
    try:
        data = json.loads(out)
        got = str(data.get("request") or "") if isinstance(data, dict) else ""
    except ValueError:
        m = re.search(r'"request"\s*:\s*"([^"]*)"', out or "")
        got = m[1] if m else ""
    return re.sub(r"\s*/no_think\b", "", got).strip()  # qwen3 sometimes copies its no-thinking switch
