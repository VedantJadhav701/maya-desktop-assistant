"""Teach FunctionGemma 270M Maya's commands (LoRA), then save the merged model.

    python training/make_data.py
    python training/train.py                 # on a 4 GB laptop GPU; stop Maya first, she uses it

Needs the model in models/functiongemma-270m-it and, with this environment's torch 2.5, transformers 4.57 and
peft from models/trainlibs (run with PYTHONPATH=models/trainlibs). Writes models/maya-commands (Hugging Face
files) for tests/bench_models.py and for importing into Ollama.
"""
import json
import math
import random
import sys
import time
from pathlib import Path

import torch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import commands  # noqa: E402

BASE = ROOT / "models" / "functiongemma-270m-it"
OUT = ROOT / "models" / "maya-commands"
EPOCHS, BATCH, ACCUM, LR, RANK = 1, 2, 8, 2e-4, 16  # 2 x 8 = 16 per update: the vocabulary is huge, more at once runs out of a 4 GB GPU


def target(row: dict) -> str:
    if not row["call"]:
        return commands.NO_CALL + "<end_of_turn>"
    return commands.gemma_answer(row["call"], row["args"]) + "<end_of_turn>"


def main():
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer
    torch.manual_seed(0)
    tok = AutoTokenizer.from_pretrained(BASE)
    rows = [json.loads(x) for x in (HERE / "data.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    random.Random(0).shuffle(rows)
    n_check = max(100, len(rows) // 20)
    check, train = rows[:n_check], rows[n_check:]  # a few held back to see it learns, not memorizes

    def encode(row):
        p = tok(commands.short_prompt(row["said"]), add_special_tokens=False)["input_ids"]
        a = tok(target(row), add_special_tokens=False)["input_ids"]
        return p + a, [-100] * len(p) + a  # learn only the answer

    data = [encode(r) for r in train]
    print(f"{len(train)} to learn from, {len(check)} held back; longest {max(len(x) for x, _ in data)} tokens", flush=True)
    model = AutoModelForCausalLM.from_pretrained(BASE, dtype=torch.bfloat16, attn_implementation="eager").cuda()
    model = get_peft_model(model, LoraConfig(r=RANK, lora_alpha=2 * RANK, lora_dropout=0.05, task_type="CAUSAL_LM",
                                             target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj",
                                                             "up_proj", "down_proj"]))
    model.print_trainable_parameters()
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=LR, weight_decay=0.0)
    steps = EPOCHS * math.ceil(len(data) / (BATCH * ACCUM))
    sched = torch.optim.lr_scheduler.LambdaLR(opt, lambda s: min(1.0, s / 30) * max(0.0, 1 - s / steps))
    model.train()
    step, started, n = 0, time.time(), 0
    for epoch in range(EPOCHS):
        random.Random(epoch).shuffle(data)
        for i in range(0, len(data), BATCH):
            batch = data[i:i + BATCH]
            width = max(len(x) for x, _ in batch)
            ids = torch.tensor([x + [tok.pad_token_id] * (width - len(x)) for x, _ in batch]).cuda()
            labels = torch.tensor([y + [-100] * (width - len(y)) for _, y in batch]).cuda()
            mask = torch.tensor([[1] * len(x) + [0] * (width - len(x)) for x, _ in batch]).cuda()
            loss = model(input_ids=ids, attention_mask=mask, labels=labels).loss
            (loss / ACCUM).backward()
            n += 1
            if n % ACCUM:
                continue
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
            opt.zero_grad()
            torch.cuda.empty_cache()  # long and short batches take turns; keep the 4 GB from filling up in pieces
            step += 1
            if step % 25 == 0 or step == steps:
                print(f"step {step}/{steps}  loss {loss.item():.3f}  {time.time() - started:.0f}s", flush=True)

    model.eval()
    right = 0
    for row in check:
        ids = tok(commands.short_prompt(row["said"]), return_tensors="pt", add_special_tokens=False).to("cuda")
        with torch.no_grad():
            out = model.generate(**ids, max_new_tokens=60, do_sample=False)
        text = tok.decode(out[0][ids["input_ids"].shape[1]:], skip_special_tokens=False)
        calls = commands.parse_gemma(text)
        got = calls[0][0] if calls else None
        right += got == row["call"]
    print(f"held-back practice sentences: {right}/{len(check)} right", flush=True)

    merged = model.merge_and_unload()
    merged = merged.to(torch.bfloat16)
    OUT.mkdir(parents=True, exist_ok=True)
    merged.save_pretrained(OUT)
    tok.save_pretrained(OUT)
    print(f"saved {OUT}", flush=True)


if __name__ == "__main__":
    main()
