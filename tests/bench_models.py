"""Compare ways of turning a sentence into one of Maya's commands, on tests/bench.jsonl.

    python tests/bench_models.py rules                    # Maya's hand-written rules alone
    python tests/bench_models.py qwen3:1.7b               # a model through Ollama's tool calling
    python tests/bench_models.py gemma:functiongemma      # FunctionGemma through its own prompt format
    python tests/bench_models.py short:maya-commands -v   # the trained one in Ollama; -v shows every answer
    python tests/bench_models.py hf:models/maya-commands  # the trained one from its own files (PYTHONPATH=models/trainlibs)

A sentence counts as right when the command is one of the expected ones and, if the case says so, one of its
values contains the expected words. "none" means it should just talk, and calling nothing is right.
"""
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import commands  # noqa: E402
import tasks  # noqa: E402

OLLAMA = "http://127.0.0.1:11434"

# Maya's own request kinds, as the commands in commands.TOOLS
RULE_TOOL = {"open": "open_app", "close": "close_app", "remind": "set_reminder", "list": "list_reminders",
             "todo_add": "add_tasks", "todo_list": "list_tasks", "todo_done": "finish_task", "youtube": "play_youtube",
             "keys": "press_keys", "volume": "set_volume", "media": "media", "click": "click", "type": "type_text",
             "screen": "read_screen", "look": "read_screen", "file": "find_file", "web_answer": "web_search",
             "weather": "weather", "whatsapp": "check_whatsapp", "whatsapp_chat": "read_whatsapp_chat",
             "wa_send": "send_whatsapp", "remember": "remember", "recall": "recall", "window": "window",
             "switch": "window", "notes_start": "take_notes", "notes_stop": "take_notes", "agent": "do_task"}


def post(path: str, body: dict) -> dict:
    req = urllib.request.Request(OLLAMA + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


def by_rules(said: str):
    got = tasks.understand(tasks.clean(said))
    if got["do"] == "keys" and got.get("keys") == ["win", "d"]:
        return "window", {"action": "minimize_all"}
    if got["do"] == "keys" and re.match(r"scroll", got.get("label", "").lower()):
        return "scroll", {"direction": "down" if "down" in got["label"].lower() else "up"}
    if got["do"] in ("notes_start", "notes_stop"):
        return "take_notes", {"action": "start" if got["do"] == "notes_start" else "stop"}
    name = RULE_TOOL.get(got["do"], "none")
    return name, {k: " ".join(v) if isinstance(v, list) else str(v) for k, v in got.items() if k != "do"}


def by_ollama(model: str, said: str):
    out = post("/api/chat", {"model": model, "stream": False, "think": False, "keep_alive": "5m",
                             "tools": commands.TOOLS,
                             "messages": [{"role": "system", "content": "You are Maya, a voice assistant on the user's "
                                           "computer. Call the function that does what the user asks. If they're just "
                                           "talking, answer in words."},
                                          {"role": "user", "content": said}],
                             "options": {"num_gpu": 0, "num_ctx": 4096, "temperature": 0, "num_predict": 120}})
    calls = out["message"].get("tool_calls") or []
    if not calls:
        return "none", {}
    f = calls[0]["function"]
    return f["name"], f.get("arguments") or {}


def by_gemma(model: str, said: str, short: bool = False):
    out = post("/api/generate", {"model": model, "raw": True, "stream": False, "keep_alive": "5m",
                                 "prompt": (commands.short_prompt if short else commands.gemma_prompt)(said),
                                 "options": {"num_gpu": 0, "num_ctx": 4096, "temperature": 0, "num_predict": 120,
                                             "stop": ["<end_function_call>", "<end_of_turn>"]}})
    text = out.get("response", "")
    if "<end_function_call>" not in text and "call:" in text:
        text += "<end_function_call>"
    calls = commands.parse_gemma(text)
    return (calls[0][0], calls[0][1]) if calls else ("none", {"said": text[:80]})


_hf = {}


def by_hf(path: str, said: str):
    """A model straight from its Hugging Face files, with the short prompt (a trained one, before Ollama)."""
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer
    if path not in _hf:
        _hf[path] = (AutoTokenizer.from_pretrained(path), AutoModelForCausalLM.from_pretrained(path, dtype=torch.float32))
    tok, model = _hf[path]
    ids = tok(commands.short_prompt(said), return_tensors="pt", add_special_tokens=False)
    with torch.no_grad():
        out = model.generate(**ids, max_new_tokens=60, do_sample=False)
    text = tok.decode(out[0][ids["input_ids"].shape[1]:], skip_special_tokens=False)
    calls = commands.parse_gemma(text)
    return (calls[0][0], calls[0][1]) if calls else ("none", {"said": text[:80]})


def main() -> int:
    how = sys.argv[1] if len(sys.argv) > 1 else "rules"
    verbose = "-v" in sys.argv
    cases = [json.loads(x) for x in (HERE / "bench.jsonl").read_text(encoding="utf-8").splitlines()
             if x.strip() and not x.lstrip().startswith("//")]
    ask = (by_rules if how == "rules" else
           (lambda s: by_gemma(how.split(":", 1)[1], s)) if how.startswith("gemma:") else
           (lambda s: by_gemma(how.split(":", 1)[1], s, short=True)) if how.startswith("short:") else
           (lambda s: by_hf(how.split(":", 1)[1], s)) if how.startswith("hf:") else
           (lambda s: by_ollama(how, s)))
    if how != "rules":
        ask("hello")  # load the model first: loading is not answering
    right, took, wrong_kind = 0, [], {}
    for case in cases:
        want = case["call"] if isinstance(case["call"], list) else [case["call"]]
        started = time.time()
        try:
            name, args = ask(case["said"])
        except Exception as exc:
            name, args = "error", {"error": repr(exc)[:80]}
        took.append(time.time() - started)
        ok = name in want
        if ok and case.get("arg") and name != "none":
            ok = any(case["arg"].lower() in str(v).lower() for v in args.values())
        right += ok
        if not ok:
            wrong_kind[want[0]] = wrong_kind.get(want[0], 0) + 1
        if verbose or not ok:
            print(f"{'ok  ' if ok else 'MISS'} {case['said'][:60]!r:64} -> {name} {json.dumps(args)[:70]}"
                  + ("" if ok else f"   (wanted {'/'.join(want)})"))
    took.sort()
    print(f"\n{how}: {right}/{len(cases)} right ({100 * right / len(cases):.0f}%), "
          f"median {took[len(took) // 2] * 1000:.0f} ms, slowest {took[-1] * 1000:.0f} ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
