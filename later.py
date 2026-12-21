"""Things you saved for later: a page, a chat, an error, whatever was in front of you. In saved.json, with a
small picture of each in saved/."""

import json
import os
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NTH = {"first": 0, "1st": 0, "one": 0, "second": 1, "2nd": 1, "two": 1, "third": 2, "3rd": 2, "three": 2,
       "fourth": 3, "4th": 3, "four": 3, "fifth": 4, "5th": 4, "five": 4, "last": -1, "latest": -1, "newest": -1}
FILLER = set("the a an my that this thing one item i saved save about on for to from of page tab chat stuff it".split())


class Saved:
    def __init__(self, path: Path = ROOT / "saved.json"):
        self.path, self.lock = path, threading.Lock()
        self.shots = path.parent / "saved"
        try:
            self.items = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.items = []

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def add(self, app: str, title: str, url: str, text: str, image=None, now: datetime = None) -> dict:
        now = now or datetime.now()
        item = {"id": uuid.uuid4().hex[:8], "when": now.isoformat(timespec="seconds"), "app": app,
                "title": title[:200], "url": url, "text": text[:3000], "summary": "", "shot": ""}
        if image is not None:
            self.shots.mkdir(exist_ok=True)
            shot = self.shots / f"{item['id']}.jpg"
            small = image.copy()
            small.thumbnail((640, 640))
            small.convert("RGB").save(shot, "JPEG", quality=80)
            item["shot"] = str(shot)
        with self.lock:
            last = self.items[-1] if self.items else None
            if last and last["title"] == item["title"] and last["url"] == url and \
                    (now - datetime.fromisoformat(last["when"])).total_seconds() < 1800:
                if item["shot"] and last.get("shot") and last["shot"] != item["shot"]:
                    try:
                        os.replace(item["shot"], last["shot"])  # the newer picture, under the old name
                    except OSError:
                        pass
                last.update(when=item["when"], text=item["text"] or last["text"])  # saved again: one item
                self._save()
                return last
            self.items.append(item)
            self._save()
        return item

    def update(self, item_id: str, **changes):
        with self.lock:
            for i in self.items:
                if i["id"] == item_id:
                    i.update(changes)
            self._save()

    def all(self) -> list:
        """Newest first."""
        with self.lock:
            return list(reversed(self.items))

    def remove(self, ids):
        ids = set(ids)
        with self.lock:
            for i in self.items:
                if i["id"] in ids and i.get("shot"):
                    try:
                        os.remove(i["shot"])
                    except OSError:
                        pass
            self.items = [i for i in self.items if i["id"] not in ids]
            self._save()

    def pick(self, said: str) -> dict:
        """"the second one", "the last one", "the one about kubernetes": newest first."""
        items = self.all()
        if not items:
            return None
        t = said.lower()
        for word, n in NTH.items():
            if re.search(r"\b" + word + r"\b", t) and not re.search(r"\babout\b", t):
                return items[n] if -len(items) <= n < len(items) else None
        if m := re.search(r"\bnumber (\d+)\b", t):
            n = int(m[1]) - 1
            return items[n] if 0 <= n < len(items) else None
        want = set(re.findall(r"[a-z0-9]+", t)) - FILLER
        if not want:
            return items[0]
        scored = [(len(want & set(re.findall(r"[a-z0-9]+", f"{i['title']} {i['summary']} {i['app']} {i['text'][:600]}".lower()))), i)
                  for i in items]
        best = max(scored, key=lambda x: x[0])
        return best[1] if best[0] else None


def label(item: dict) -> str:
    """What to call a saved thing out loud: its summary, or a short title."""
    if item.get("summary"):
        return item["summary"].rstrip(".")
    title = re.split(r"\s[-\u2013\u2014|]\s", item["title"])[0].strip()
    return title[:60] or item["app"]
