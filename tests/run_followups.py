"""Check follow-up rewriting ("add it to my tasks" after something was said) on tests/followups.jsonl.

    python tests/run_followups.py              # with qwen3:1.7b through Ollama
    python tests/run_followups.py MODEL -v     # another Ollama model; -v shows every rewrite

First it checks which words get rewritten at all (rules, no model). Then the model rewrites the follow-ups and
Maya's rules must understand the result as the expected request.
"""
import json
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import followup  # noqa: E402
followup.ON = True  # test it even while it's switched off in Maya
import tasks  # noqa: E402


def ask(model: str, messages: list) -> str:
    body = {"model": model, "messages": messages, "stream": False, "think": False, "format": "json",
            "keep_alive": "5m", "options": {"num_gpu": 0, "num_ctx": 4096, "temperature": 0, "num_predict": 100}}
    req = urllib.request.Request("http://127.0.0.1:11434/api/chat", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())["message"]["content"]


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    model, verbose = (args[0] if args else "qwen3:1.7b"), "-v" in sys.argv
    cases = [json.loads(x) for x in (HERE / "followups.jsonl").read_text(encoding="utf-8").splitlines()
             if x.strip() and not x.lstrip().startswith("//")]
    right, took = 0, []
    for c in cases:
        turns = [tuple(t) for t in c["context"]]
        t = tasks.clean(c["said"])
        wanted = c.get("rewrite", True)
        if followup.needs_rewrite(t, tasks.understand(c["said"]), turns) != wanted:
            print(f"FAIL  {c['said']!r}: {'not ' if wanted else ''}picked for rewriting")
            continue
        if not wanted:
            right += 1
            if verbose:
                print(f"ok    {c['said']!r}: left alone")
            continue
        started = time.time()
        raw = followup.parse(ask(model, followup.build(turns, c["said"])))
        took.append(time.time() - started)
        new = followup.check(raw, turns, c["said"])
        before = tasks.understand(c["said"])["do"]
        if new and not followup.same_kind(before, tasks.understand(new)["do"]):
            new = ""  # Maya keeps the words as they were
        got = tasks.understand(new)["do"] if new else "-"
        ok = bool(new) and (got == c["do"] or (c["do"] == "model" and got == "chat")) and \
            c["has"].lower() in tasks.clean(new)
        right += ok
        if verbose or not ok:
            print(f"{'ok  ' if ok else 'FAIL'}  {c['said']!r} -> {raw!r}{' (rejected)' if raw and not new else ''}"
                  f" = {got}" + ("" if ok else f", wanted {c['do']} with {c['has']!r}"))
    took.sort()
    print(f"\n{model}: {right}/{len(cases)} right" + (f", median rewrite {took[len(took) // 2]:.1f}s" if took else ""))
    return 0 if right == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
