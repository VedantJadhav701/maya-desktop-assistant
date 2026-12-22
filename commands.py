"""Maya's commands as functions a language model can call, and the way back to sentences her rules understand.

A small model is asked which command a request means (function calling). Its answer is turned into a plain
command, like "open notepad" or "remind me at 5 pm to call the bank", which then goes through the same rules
and safety checks as anything you say. So the model only ever picks; it never acts by itself.

The same list is used to compare models (tests/bench_models.py) and to train FunctionGemma on Maya's commands
(training/make_data.py, training/train.py).
"""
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


def tools_json() -> str:
    return json.dumps(TOOLS)
