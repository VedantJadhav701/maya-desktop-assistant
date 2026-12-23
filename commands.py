"""Maya's commands as functions a language model can call, and the way back to sentences her rules understand.

A small model is asked which command a request means (function calling). Its answer is turned into a plain
command, like "open notepad" or "remind me at 5 pm to call the bank", which then goes through the same rules
and safety checks as anything you say. So the model only ever picks; it never acts by itself.

The same list is used to compare models (tests/bench_models.py) and to train FunctionGemma on Maya's commands
(training/make_data.py, training/train.py).
"""
import difflib
import json
import re

DEVELOPER = "You are a model that can do function calling with the following functions"


def _f(fn, description, **params):
    """One command. params: name=(description, required)."""
    props = {k: {"type": "string", "description": d} for k, (d, _) in params.items()}
    return {"type": "function", "function": {
        "name": fn, "description": description,
        "parameters": {"type": "object", "properties": props, "required": [k for k, (_, r) in params.items() if r]}}}


TOOLS = [
    _f("open_app", "Open an app, a website or a file by name", name=("what to open, like notepad or youtube", True)),
    _f("close_app", "Close an app, window or browser tab by name", name=("what to close", True)),
    _f("set_reminder", "Remind the user, set an alarm or a timer",
       when=("when, as said: at 5 pm, in 10 minutes, tomorrow at 7 am", True),
       about=("what to remind about, empty for a plain alarm or timer", False)),
    _f("list_reminders", "Say the user's reminders and alarms"),
    _f("add_tasks", "Add tasks to the user's to-do list", tasks=("the tasks, separated by ;", True)),
    _f("list_tasks", "Say the user's to-do list"),
    _f("finish_task", "Cross a task off the to-do list", task=("the task that is done", True)),
    _f("play_youtube", "Search YouTube and play a video or song", query=("what to play", True)),
    _f("press_keys", "Press keys or a keyboard shortcut", keys=("like enter, ctrl+t, alt+tab", True)),
    _f("media", "Control music or video playing", action=("play_pause, next or previous", True)),
    _f("set_volume", "Change the sound volume", change=("up, down, mute, unmute, or a number 0 to 100", True)),
    _f("scroll", "Scroll the window in front", direction=("up or down", True)),
    _f("click", "Click a button, link or icon on screen", target=("what to click", True)),
    _f("type_text", "Type text into the app in front", text=("the text to type", True)),
    _f("read_screen", "Look at what is on the screen: summarize, explain, translate, rewrite or answer a question "
                      "about it", task=("summarize, explain, translate, rewrite or ask", True),
       detail=("the question, or the language or style", False)),
    _f("web_search", "Look something up on the internet and answer", query=("what to look up", True)),
    _f("weather", "Say the weather", place=("the city, empty for here", False), day=("today or tomorrow", False)),
    _f("check_whatsapp", "Check WhatsApp for new messages"),
    _f("read_whatsapp_chat", "Read the latest messages in one WhatsApp chat", name=("the person or group", True)),
    _f("send_whatsapp", "Send a WhatsApp message", name=("who to send to", True), message=("what to say", True)),
    _f("find_file", "Find a file on the computer", query=("what the file is about, its name or kind", True)),
    _f("remember", "Remember a fact about the user for later", fact=("the fact", True)),
    _f("recall", "Say what Maya remembers about the user", question=("what the user asks about", False)),
    _f("window", "Arrange windows: minimize all, show the desktop, maximize, or switch to an app",
       action=("minimize_all, maximize, minimize or switch", True), app=("the app to switch to", False)),
    _f("take_notes", "Start or stop taking notes of a meeting or call", action=("start or stop", True)),
    _f("do_task", "Do a task with several steps on the computer by itself, like filling a form, booking or "
                  "searching on a website", goal=("the whole task, as the user said it", True)),
]
NAMES = {t["function"]["name"] for t in TOOLS}

# ---- FunctionGemma's prompt format -------------------------------------------------------------------------
# Written out here so Maya needs no extra libraries to talk to it. tests/run_cases.py checks it against the
# model's own chat template when that is available.


def _esc(text: str) -> str:
    return f"<escape>{text}<escape>"


def _declaration(tool: dict) -> str:
    f = tool["function"]
    p = f["parameters"]
    props = ",".join(f"{k}:{{description:{_esc(v['description'])},type:{_esc('STRING')}}}"
                     for k, v in sorted(p["properties"].items()))
    required = ",".join(_esc(k) for k in p["required"])
    params = f"properties:{{{props}}}," if p["properties"] else ""
    params += f"required:[{required}]," if p["required"] else ""
    return (f"<start_function_declaration>declaration:{f['name']}{{description:{_esc(f['description'])},"
            f"parameters:{{{params}type:{_esc('OBJECT')}}}}}<end_function_declaration>")


def gemma_prompt(text: str, tools: list = None) -> str:
    """The whole prompt for FunctionGemma, up to where it writes its answer."""
    tools = TOOLS if tools is None else tools
    return (f"<bos><start_of_turn>developer\n{DEVELOPER}{''.join(_declaration(t) for t in tools)}<end_of_turn>\n"
            f"<start_of_turn>user\n{text}<end_of_turn>\n<start_of_turn>model\n")


def short_prompt(text: str) -> str:
    """The prompt for FunctionGemma once it has learned Maya's commands (training/train.py): only their names,
    about 120 tokens instead of 1,500, so it answers fast on the CPU."""
    names = ", ".join(t["function"]["name"] for t in TOOLS)
    return (f"<bos><start_of_turn>developer\n{DEVELOPER}: {names}<end_of_turn>\n"
            f"<start_of_turn>user\n{text}<end_of_turn>\n<start_of_turn>model\n")


NO_CALL = "chat"  # what the trained model says when the words are just talk, not a command


def gemma_answer(name: str, args: dict) -> str:
    """What FunctionGemma should write for a call: used to make training examples."""
    inner = ",".join(f"{k}:{_esc(v)}" for k, v in sorted(args.items()))  # the template sorts them
    return f"<start_function_call>call:{name}{{{inner}}}<end_function_call>"


def parse_gemma(out: str) -> list:
    """[(name, args)] from FunctionGemma's answer; [] if it answered in words."""
    calls = []
    for m in re.finditer(r"call:(\w+)\{(.*?)\}<end_function_call>", out or "", re.S):
        args = {k: v for k, v in re.findall(r"(\w+):<escape>(.*?)<escape>", m[2], re.S)}
        calls.append((m[1], args))
    return calls


# ---- Back to sentences Maya's rules understand -------------------------------------------------------------

def to_command(name: str, args: dict) -> str:
    """The call as a plain request for Maya's rules: ("open_app", {"name": "notepad"}) -> "open notepad"."""
    a = {k: str(v).strip() for k, v in (args or {}).items() if v is not None}
    g = a.get
    if name == "open_app" and g("name"):
        return f"open {g('name')}"
    if name == "close_app" and g("name"):
        return f"close {g('name')}"
    if name == "set_reminder" and g("when"):
        about = g("about", "")
        if not about:
            return f"set an alarm {g('when')}" if re.match(r"(?:at|for)\b", g("when")) else f"set a timer {g('when')}"
        link = "" if re.match(r"(?:to|about|that)\b", about) else "to "
        return f"remind me {g('when')} {link}{about}"
    if name == "list_reminders":
        return "what are my reminders"
    if name == "add_tasks" and g("tasks"):
        items = [x.strip() for x in re.split(r"\s*;\s*", g("tasks")) if x.strip()]
        return f"add {items[0]} to my tasks" if len(items) == 1 else "add tasks: " + ", ".join(items)
    if name == "list_tasks":
        return "what are my tasks"
    if name == "finish_task" and g("task"):
        return f"i finished {g('task')}"
    if name == "play_youtube" and g("query"):
        return f"play {g('query')} on youtube"
    if name == "press_keys" and g("keys"):
        return f"press {g('keys')}"
    if name == "media":
        return {"next": "next song", "previous": "previous song"}.get(g("action", ""), "pause the music")
    if name == "set_volume" and g("change"):
        c = g("change")
        return f"set volume to {c}" if c.isdigit() else {"up": "volume up", "down": "volume down", "mute": "mute",
                                                           "unmute": "unmute"}.get(c, "")
    if name == "scroll":
        return f"scroll {'up' if g('direction') == 'up' else 'down'}"
    if name == "click" and g("target"):
        return f"click {g('target')}"
    if name == "type_text" and g("text"):
        return f"type {g('text')}"
    if name == "read_screen":
        task, detail = g("task", "summarize"), g("detail", "")
        if task == "translate":
            return f"translate this to {detail or 'english'}"
        if task == "rewrite":
            return f"make this {detail or 'better'}"
        if task == "explain":
            return "explain this"
        if task == "ask" and detail:
            return f"{detail} on my screen" if "screen" not in detail else detail
        return "summarize this"
    if name == "web_search" and g("query"):
        return f"look up {g('query')}"
    if name == "weather":
        return f"what's the weather {('in ' + g('place')) if g('place') else ''} {g('day', '')}".replace("  ", " ").strip()
    if name == "check_whatsapp":
        return "check my whatsapp"
    if name == "read_whatsapp_chat" and g("name"):
        return f"read my chat with {g('name')} on whatsapp"
    if name == "send_whatsapp" and g("name") and g("message"):
        return f"message {g('name')} on whatsapp saying {g('message')}"
    if name == "find_file" and g("query"):
        return f"find my {g('query')}"
    if name == "remember" and g("fact"):
        return f"remember that {g('fact')}"
    if name == "recall":
        return "what do you remember about me"
    if name == "window":
        act = g("action", "")
        if act == "switch" and g("app"):
            return f"switch to {g('app')}"
        return {"minimize_all": "minimize all", "maximize": "maximize this window",
                "minimize": "minimize this window"}.get(act, "")
    if name == "take_notes":
        return "stop taking notes" if g("action") == "stop" else "take notes of this meeting"
    if name == "do_task" and g("goal"):
        return f"agent, {g('goal')}"
    return ""


MODEL = "maya-commands"  # FunctionGemma 270M trained on these commands (training/)
STEPS = re.compile(r"\b(?:and|then|after that)\b|[;,]")  # may be several steps: the trained model gives only one
ONE_BREATH = re.compile(r"^(?!.*\b(?:and|then|after that)\b)", re.S)  # only commas: "keep this in mind, ..."
FILLER = {"the", "and", "for", "that", "this", "with", "you", "your", "can", "please", "are", "was", "not"}
# The part of each call that must come from your own words. "okay let me see" isn't a request for Task Manager.
FROM_WORDS = {"open_app": "name", "close_app": "name", "finish_task": "task", "add_tasks": "tasks", "click": "target",
              "play_youtube": "query", "type_text": "text", "web_search": "query", "find_file": "query",
              "remember": "fact", "set_reminder": "when", "send_whatsapp": "message", "read_whatsapp_chat": "name"}


# Some guesses need a sign in your words, or small talk sets them off: "tell me a joke" isn't about the screen.
SIGNS = {
    # a wrong key press pastes or deletes something
    "press_keys": r"press|hit|tap|key|enter|escape|tab|undo|redo|copy|paste|cut|save|refresh|reload|select\w*",
    "read_screen": r"screen|page|this|these|here|summar\w*|explain|translate|article|document|e?mail|read|reading",
    "weather": r"weather|temperature|forecast|umbrella|hot|cold|rain\w*|sunny|jacket|degrees",
    "recall": r"who|what|when|where|which|remember|remind|told|know",
    "web_search": r"who|what|when|where|which|why|how|look|search|google|find|check|latest|news|price|score",
    "open_app": r"open|launch|start|run|fire|bring|pull|go|show|load|take|jump|get",
    "click": r"click|press|hit|tap|select|choose|push",
    "remember": r"remember|mind|note|forget|save|keep",
    "type_text": r"type|write|enter|put|insert|add|dictate",
    "play_youtube": r"play|hear|listen|songs?|music|videos?|watch|youtube",
    "send_whatsapp": r"whatsapp|message|msg|text|tell|reply|send|ping|write|inform|let",
    "check_whatsapp": r"whatsapp|unread|new messages|any messages|texted me|text me",
    "set_volume": r"volume|sound|loud\w*|quiet\w*|soft\w*|hear|mute|unmute|silen\w*|noise|noisy",
}


def request(text: str) -> dict:
    """The body for Ollama's /api/generate that asks the trained model about one sentence."""
    return {"model": MODEL, "raw": True, "stream": False, "keep_alive": "30m", "prompt": short_prompt(text),
            "options": {"num_gpu": 0, "num_ctx": 512, "temperature": 0, "num_predict": 60,
                        "stop": ["<end_function_call>", "<end_of_turn>"]}}


def said_it(value: str, text: str) -> bool:
    """Whether a value in the model's answer comes from what was said, allowing for misheard spelling."""
    want = [w for w in re.findall(r"\w+", value.lower()) if w not in FILLER]
    heard = re.findall(r"\w+", text.lower())
    if any(w.isdigit() and w not in heard for w in want):
        return False  # "I'll call you later" has no "3 PM" in it
    joined = "".join(heard)
    return any(w in joined if len(w) > 3 else w in heard for w in want) or \
        any(difflib.SequenceMatcher(None, w, h).ratio() >= 0.7 for w in want for h in heard if len(h) > 3)


def read_answer(out: str, text: str):
    """The trained model's answer as a plain command, "" if it says this is just talk, or None if it makes no sense."""
    if "call:" not in out:
        return "" if out.strip().startswith(NO_CALL) else None
    calls = parse_gemma(out if "<end_function_call>" in out else out + "<end_function_call>")
    if not calls or calls[0][0] not in NAMES:
        return None
    name, args = calls[0]
    if name == "media" and args.get("action") not in ("play_pause", "next", "previous"):
        return None
    if name == "media" and not re.search({"next": r"\b(?:next|skip|another|change|different)\b",
                                          "previous": r"\b(?:previous|back|last|before|again)\b"}.get(
            args["action"], r"\b(?:play\w*|paus\w*|stop|resume|continue|start|songs?|music|tracks?|videos?)\b"), text.lower()):
        return None  # "stop the video" isn't the previous song
    if name in SIGNS and not re.search(rf"\b(?:{SIGNS[name]})\b", text.lower()):
        return None
    if name == "weather" and args.get("day") not in (None, "", "today", "tomorrow", "tonight"):
        return None
    if name in ("web_search", "recall") and re.search(r"\b(?:do|are|did|would|can) you (?!remember|know|look|search|find|"
                                                      r"tell|check)", text.lower()):
        return None  # a question about Maya herself
    if name in FROM_WORDS and not said_it(args.get(FROM_WORDS[name], ""), text):
        return None
    return to_command(name, args) or None


def from_request(text: str):
    """The other way round, for training on your corrections: "close notepad" -> ("close_app", {"name": "notepad"}).
    None if the request has no command here, or doesn't come back as the same request."""
    import tasks
    got = tasks.understand(text)
    do, g = got["do"], lambda k: str(got.get(k) or "")
    call = {
        "open": ("open_app", {"name": g("name")}), "close": ("close_app", {"name": g("name")}),
        "switch": ("window", {"action": "switch", "app": g("name")}), "youtube": ("play_youtube", {"query": g("query")}),
        "keys": ("press_keys", {"keys": "+".join(got.get("keys") or [])}), "type": ("type_text", {"text": g("text")}),
        "click": ("click", {"target": g("name")}), "web_answer": ("web_search", {"query": g("query")}),
        "todo_add": ("add_tasks", {"tasks": "; ".join(got.get("items") or [])}), "todo_list": ("list_tasks", {}),
        "list": ("list_reminders", {}), "whatsapp": ("check_whatsapp", {}), "agent": ("do_task", {"goal": g("goal")}),
        "whatsapp_chat": ("read_whatsapp_chat", {"name": g("name")}),
        "wa_send": ("send_whatsapp", {"name": g("name"), "message": g("text")}),
        "weather": ("weather", {k: g(k) for k in ("place", "day") if g(k)}),
        "volume": ("set_volume", {"change": g("how") if g("how") in ("up", "down", "mute", "unmute") else g("amount")}),
    }.get(do)
    if do == "remind" and (m := re.match(r"remind me (.+?) to (.+)$", tasks.clean(text))):
        call = "set_reminder", {"when": m[1], "about": m[2]}
    if not call or any(not v for v in call[1].values()):
        return None
    again = tasks.understand(to_command(*call))
    return call if again["do"] == do and all(again.get(k) == got.get(k) for k in ("name", "query", "keys")) else None


def tools_json() -> str:
    return json.dumps(TOOLS)
