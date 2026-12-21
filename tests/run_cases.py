"""Check that Maya still understands real things people said to her.

    python tests/run_cases.py            # tests/cases.jsonl, plus tests/cases.local.jsonl if you have one
    python tests/run_cases.py -v         # also show the cases that pass

Each line of a cases file is one sentence, as Whisper wrote it, and what Maya should make of it:

    {"said": "wake me up at 6 30 a.m.", "do": "remind", "due": "+0 06:30", "task": "wake up"}

    do       what kind of request it is; "model" means the rules leave it to the language model
    now      the clock when it was said, "2026-12-22 14:00" if left out
    due      for reminders: days after `now` and the time, "+1 10:30", or null for "no time given"
    task     for reminders: the exact label; task_has: words the label must contain
    items    for tasks added: the exact list
    unsure   for reminders: true if Maya should read it back before saving it
    name, text, key, keys, query, how, pick: other fields of the request, compared exactly
    mode     "dictate": a line said while you dictate tasks; item is the task it should become
             "noise": Whisper heard only noise (with seconds, how long the clip was)
    known    a mistake Maya still makes, and why: reported, but doesn't fail the run

cases.local.jsonl is for your own recordings. It is not pushed: they hold names of people you know.
"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import tasks  # noqa: E402

FIELDS = ("name", "text", "key", "keys", "query", "how", "pick", "words", "place", "day")


def check(case: dict) -> list:
    """What's wrong with Maya's answer to this case: [] if nothing."""
    said = case["said"]
    now = datetime.fromisoformat(case.get("now", "2026-12-22 14:00"))
    mode = case.get("mode")
    if mode == "noise":
        return [] if tasks.is_noise(said, case.get("seconds", 2.0)) else ["not taken as noise"]
    if mode == "dictate":
        got = tasks.clean_task(tasks.clean(said), said)
        return [] if got == case["item"] else [f"item {got!r}, wanted {case['item']!r}"]
    if mode is not None:
        return [f"unknown mode {mode!r}"]
    got = tasks.understand(tasks.clean(said))
    wrong = []
    want = case["do"]
    if (got["do"] == "chat" and want != "model") or (got["do"] != "chat" and got["do"] != want):
        return [f"do {got['do']!r}, wanted {want!r}" + (f" ({ {k: v for k, v in got.items() if k != 'do'} })"
                                                        if len(got) > 1 else "")]
    for f in FIELDS:
        if f in case and got.get(f) != case[f]:
            wrong.append(f"{f} {got.get(f)!r}, wanted {case[f]!r}")
    if "items" in case and got.get("items") != case["items"]:
        wrong.append(f"items {got.get('items')!r}, wanted {case['items']!r}")
    if want == "remind":
        plan = tasks.plan_reminder(got.get("text") or said, now)
        if "due" in case:
            if case["due"] is None:
                if plan["due"] is not None:
                    wrong.append(f"due {plan['due']:%Y-%m-%d %H:%M}, wanted no time")
            else:
                days, hm = case["due"].split()
                h, m = map(int, hm.split(":"))
                due = datetime.combine(now.date() + timedelta(days=int(days)), datetime.min.time()).replace(
                    hour=h, minute=m)
                if plan["due"] != due:
                    wrong.append(f"due {plan['due'] and plan['due'].strftime('%Y-%m-%d %H:%M')}, "
                                 f"wanted {due:%Y-%m-%d %H:%M}")
        if "task" in case and plan["task"] != case["task"]:
            wrong.append(f"task {plan['task']!r}, wanted {case['task']!r}")
        if "task_has" in case and case["task_has"] not in plan["task"]:
            wrong.append(f"task {plan['task']!r}, wanted it to have {case['task_has']!r}")
        if "unsure" in case and plan["due"] and bool(tasks.unsure(plan, now)) != case["unsure"]:
            wrong.append(f"read back: {tasks.unsure(plan, now) or 'no'}, wanted {'yes' if case['unsure'] else 'no'}")
    return wrong


def main() -> int:
    verbose = "-v" in sys.argv
    files = [HERE / "cases.jsonl"] + ([HERE / "cases.local.jsonl"] if (HERE / "cases.local.jsonl").exists() else [])
    passed = failed = known = fixed = 0
    for path in files:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip() or line.lstrip().startswith("//"):
                continue
            case = json.loads(line)
            wrong = check(case)
            where = f"{path.name}:{n}"
            if case.get("known"):
                if wrong:
                    known += 1
                    if verbose:
                        print(f"known  {where}  {case['said']!r}: {case['known']}")
                else:
                    fixed += 1
                    print(f"FIXED  {where}  {case['said']!r}: works now, take out \"known\"")
            elif wrong:
                failed += 1
                print(f"FAIL   {where}  {case['said']!r}\n         " + "\n         ".join(wrong))
            else:
                passed += 1
                if verbose:
                    print(f"ok     {where}  {case['said']!r}")
    print(f"\n{passed} passed, {failed} failed, {known} known mistakes" + (f", {fixed} fixed" if fixed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
