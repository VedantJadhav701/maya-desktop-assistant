"""Try Maya's real router (overlay.py) on what her rules don't understand, and on small talk.

    python tests/bench_router.py trained    # the trained model first, as Maya does it
    python tests/bench_router.py before     # only the chat model, as it was
    Add "fresh" to use tests/fresh.jsonl, written after the first round of checks.

Sentences come from tests/bench.jsonl and tests/smalltalk.txt, where the only right answer is to do nothing.
Nothing is carried out: only the chosen command is checked. Acting on small talk is counted on its own.
"""
import asyncio
import contextlib
import io
import json
import sys
import time

import aiohttp
import bench_models as b
import tasks
from assistant import Models
from overlay import Brain


async def main():
    how = sys.argv[1] if len(sys.argv) > 1 else "trained"
    maya = Brain.__new__(Brain)  # only her router: no microphone, voice or window
    maya.tasks, maya.models = tasks, Models.__new__(Models)
    maya.models.llm = maya.models.loaded = "qwen3:1.7b"
    maya.models.keep_alive = "5m"
    if how == "before":
        async def nothing(text):
            return None
        maya.trained_route = nothing
    fresh = "fresh" in sys.argv  # tests/fresh.jsonl instead
    cases = [json.loads(x) for x in (b.HERE / ("fresh.jsonl" if fresh else "bench.jsonl")).read_text(encoding="utf-8").splitlines()
             if x.strip() and not x.startswith("//")]
    for c in cases:
        c.setdefault("call", "none")
    left = [c for c in cases if c["call"] != "none" and tasks.understand(tasks.clean(c["said"]))["do"] == "chat"]
    talk = [c["said"] for c in cases if c["call"] == "none"]
    talk += [] if fresh else [x.strip() 
                          for x in (b.HERE / "smalltalk.txt").read_text(encoding="utf-8").splitlines() if x.strip()]

    async def ask(said):
        """The commands Maya would carry out, and how long it took."""
        started, log = time.time(), io.StringIO()
        if how == "before" and not maya.may_be_command(tasks.clean(said)):
            return [], 0.0, "not asked"
        with contextlib.redirect_stdout(log):
            got = await maya.route(said)
        return got, time.time() - started, log.getvalue().strip().split("-> ")[-1]

    async with aiohttp.ClientSession() as maya.http:
        await maya.route("turn that thing on for me")  # load the models first
        await maya.route("turn that on and then off")
        right, wrong, acted, took = 0, 0, 0, []
        for c in left:
            got, seconds, log = await ask(c["said"])
            if log != "not asked":
                took.append(seconds)
            name, args = b.by_rules(got[0]) if got else ("none", {})
            want = c["call"] if isinstance(c["call"], list) else [c["call"]]
            ok = name in want and (not c.get("arg") or any(c["arg"].lower() in str(v).lower() for v in args.values()))
            right += ok
            wrong += bool(got) and not ok
            if not ok:
                print(f"MISS  {c['said']!r} -> {got} [{log}] (wanted {'/'.join(want)})")
        for said in talk:
            got, _, log = await ask(said)
            if got:
                acted += 1
                print(f"ACTED {said!r} -> {got}")
    took.sort()
    print(f"{how}: {right}/{len(left)} right, {wrong} wrong actions, {len(left) - right - wrong} left to chat; acted on "
          f"{acted}/{len(talk)} small-talk lines; median {took[len(took) // 2]:.1f}s, slowest {took[-1]:.1f}s")


if __name__ == "__main__":
    asyncio.run(main())
