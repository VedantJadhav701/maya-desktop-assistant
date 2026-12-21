"""Draft test cases from Maya's recent recordings (heard/index.jsonl), for sentences not in a cases file yet.

    python tests/from_recordings.py

Prints one draft line per new sentence, with what Maya makes of it today. Check each one, fix what she should
have done, and paste it into tests/cases.local.jsonl (yours only) or tests/cases.jsonl (with names made up).
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import tasks  # noqa: E402

have = set()
for name in ("cases.jsonl", "cases.local.jsonl"):
    path = HERE / name
    if path.exists():
        have |= {json.loads(x)["said"] for x in path.read_text(encoding="utf-8").splitlines()
                 if x.strip() and not x.lstrip().startswith("//")}
index = HERE.parent / "heard" / "index.jsonl"
if not index.exists():
    sys.exit("No recordings yet. Turn on 'Keep my last 20 recordings' in Maya's menu.")
for line in index.read_text(encoding="utf-8").splitlines():
    e = json.loads(line)
    said = e["fixed"] or e["heard"]
    if not said.strip() or said in have:
        continue
    have.add(said)
    got = tasks.understand(tasks.clean(said))
    case = {"said": said, "do": "model" if got["do"] == "chat" else got["do"]}
    case.update({k: v for k, v in got.items() if k in ("name", "text", "key", "keys", "query", "pick", "items")})
    print(json.dumps(case, ensure_ascii=False))
