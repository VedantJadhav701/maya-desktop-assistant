"""Agent mode: Maya works the computer the way you would, one step at a time.

Each step she reads the window in front as a numbered list of its buttons, links, fields and text (through
Windows' accessibility, or its text recognition when an app exposes nothing), asks the local model for the
one next step, and does it with a mouse that glides and keys that type at a person's pace. A ring follows
the mouse so you can see what she's doing. Move the mouse or press Esc and she stops.

She asks before anything that sends, deletes, pays or closes, never types into password boxes, and won't
work on banking or password pages.
"""

import json
import re
import threading
import time

import computer

MAX_STEPS = 15
MAX_SECONDS = 240

KINDS = {"ButtonControl": "button", "SplitButtonControl": "button", "HyperlinkControl": "link",
         "EditControl": "field", "ComboBoxControl": "dropdown", "MenuItemControl": "menu", "TabItemControl": "tab",
         "ListItemControl": "item", "TreeItemControl": "item", "DataItemControl": "item",
         "CheckBoxControl": "checkbox", "RadioButtonControl": "option", "TextControl": "text"}

RISKY = re.compile(r"\b(?:delete|remove|send|pay|buy|purchase|order|checkout|check out|submit|post|publish|"
                   r"uninstall|format|erase|discard|reset|transfer|sign out|log ?out|install|accept|allow|confirm|"
                   r"unsubscribe|close|trash|bin|block|report|share|tweet|reply all|place order|sign in|sign up|log ?in|"
                   r"register|create account|subscribe|follow)\b", re.I)
SENDING_FIELD = re.compile(r"\b(?:message|reply|comment|post|tweet|chat|compose|write a|caption)\b", re.I)
RISKY_KEYS = {"alt+f4", "ctrl+w", "win+l", "ctrl+shift+w", "ctrl+shift+delete", "shift+delete", "delete"}
SECRET_TEXT = re.compile(r"\b(?:password|passcode|otp|one[- ]time|pin|cvv|cvc|card number)\b", re.I)

PLANNER = """You work a Windows computer for the user, one step at a time, like a careful person with a mouse and keyboard. Each turn you see the window in front as a numbered list of its buttons, links, fields and text.
Reply with JSON only: one step, in one of these forms.
{"why": "<few words>", "do": "click", "id": <number>}
{"why": "<few words>", "do": "type", "id": <field number>, "text": "<what to type>", "enter": true or false}
{"why": "<few words>", "do": "press", "keys": "<like ctrl+l or enter or down>"}
{"why": "<few words>", "do": "scroll", "where": "down" or "up"}
{"why": "<few words>", "do": "open", "app": "<app name>"}
{"why": "<few words>", "do": "go", "url": "<web address>"}
{"why": "<few words>", "do": "wait"}
{"why": "<few words>", "do": "done", "say": "<one short sentence telling the user what you did or found>"}
{"why": "<few words>", "do": "fail", "say": "<one short sentence: why you can't>"}
Rules:
- The steps so far are already done. Never repeat one that worked: move on to the next part of the goal.
- Use only ids from the list you see now. Fields are where you type; to search, type into the search field with "enter": true.
- If the goal names a website or app that isn't in front, get there first: go to its address (like youtube.com), or open the app. Then use that site's own search field, not Google's.
- To search the web in general, go to google.com/search?q=<words>.
- Say done as soon as the list shows the goal is reached, and don't do more than asked.
- If a step changed nothing, try a different way. If you are stuck, fail.
- Never type passwords, codes or card numbers. If the goal needs them, fail and say the user should do that part.
Example. Goal: find red shoes. The list has [3] field "Search" and [4] button "Go". The right step is {"why": "type the search, enter runs it", "do": "type", "id": 3, "text": "red shoes", "enter": true}. Clicking Go first would search for nothing. When the list then shows [7] link "Red running shoes", the next step is {"why": "open the result", "do": "click", "id": 7}. When the page shows it, say done in your own words."""


# ---- The ring that follows the mouse ---------------------------------------------------

class Ring:
    """A click-through amber ring around the mouse while Maya works. Its own window and thread: it moves
    smoothly whatever the rest of Maya is doing."""
    SIZE = 46
    KEY = 0x00FF00FF  # magenta: drawn as see-through

    def __init__(self):
        self.hwnd = None
        self.flash = False
        ready = threading.Event()
        threading.Thread(target=self._run, args=(ready,), daemon=True, name="ring").start()
        ready.wait(3)

    def _run(self, ready):
        import win32api
        import win32con
        import win32gui
        try:
            inst = win32api.GetModuleHandle(None)
            wc = win32gui.WNDCLASS()
            wc.lpszClassName, wc.lpfnWndProc, wc.hInstance = "MayaRing", self._paint, inst
            wc.hbrBackground = win32gui.CreateSolidBrush(self.KEY)
            try:
                win32gui.RegisterClass(wc)
            except win32gui.error:
                pass  # registered already
            ex = (win32con.WS_EX_LAYERED | win32con.WS_EX_TRANSPARENT | win32con.WS_EX_TOPMOST |
                  win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE)
            self.hwnd = win32gui.CreateWindowEx(ex, "MayaRing", "", win32con.WS_POPUP, 0, 0, self.SIZE, self.SIZE,
                                                0, 0, inst, None)
            win32gui.SetLayeredWindowAttributes(self.hwnd, self.KEY, 0, win32con.LWA_COLORKEY)
        except Exception as exc:
            print(f"Ring: {exc!r}", flush=True)
            self.hwnd = None
        ready.set()
        if self.hwnd:
            win32gui.PumpMessages()

    def _paint(self, hwnd, msg, wp, lp):
        import win32con
        import win32gui
        if msg == win32con.WM_PAINT:
            hdc, ps = win32gui.BeginPaint(hwnd)
            s = self.SIZE
            if self.flash:  # a click: a filled dot in the middle
                brush = win32gui.CreateSolidBrush(0x002288D9)
                old = win32gui.SelectObject(hdc, brush)
                win32gui.Ellipse(hdc, s // 2 - 7, s // 2 - 7, s // 2 + 7, s // 2 + 7)
                win32gui.SelectObject(hdc, old)
                win32gui.DeleteObject(brush)
            pen = win32gui.CreatePen(win32con.PS_SOLID, 4, 0x003EA3E7)  # Maya's amber, as BGR
            old_pen = win32gui.SelectObject(hdc, pen)
            old_brush = win32gui.SelectObject(hdc, win32gui.GetStockObject(win32con.NULL_BRUSH))
            win32gui.Ellipse(hdc, 3, 3, s - 3, s - 3)
            win32gui.SelectObject(hdc, old_pen)
            win32gui.SelectObject(hdc, old_brush)
            win32gui.DeleteObject(pen)
            win32gui.EndPaint(hwnd, ps)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wp, lp)

    def at(self, x: int, y: int):
        import win32con
        import win32gui
        if self.hwnd:
            win32gui.SetWindowPos(self.hwnd, win32con.HWND_TOPMOST, int(x) - self.SIZE // 2, int(y) - self.SIZE // 2,
                                  0, 0, win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW)

    def click(self):
        import win32gui
        if self.hwnd:
            self.flash = True
            win32gui.InvalidateRect(self.hwnd, None, True)
            threading.Timer(0.25, self._unflash).start()

    def _unflash(self):
        import win32gui
        self.flash = False
        if self.hwnd:
            win32gui.InvalidateRect(self.hwnd, None, True)

    def hide(self):
        import win32con
        import win32gui
        if self.hwnd:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)


# ---- Reading the window ------------------------------------------------------------------

def _page(root):
    """A browser's web page: the document that is showing, not the browser's own buttons."""
    import uiautomation as auto
    title = root.Name or ""
    best = None
    for c, depth in auto.WalkControl(root, includeTop=False, maxDepth=30):
        try:
            if c.ControlTypeName != "DocumentControl" or c.IsOffscreen or c.BoundingRectangle.width() < 50:
                continue
            # Chrome wraps the page in an unnamed document: the page itself is named after its title
            score = (bool(c.Name) and c.Name in title, bool(c.Name), depth)
            if best is None or score > best[0]:
                best = (score, c)
        except Exception:
            continue
    return best[1] if best else None


def _address_bar(root):
    import uiautomation as auto
    for c, depth in auto.WalkControl(root, includeTop=False, maxDepth=20):
        try:
            if c.ControlTypeName == "EditControl" and re.search(r"address|search or type|url", c.Name or "", re.I):
                return c
        except Exception:
            continue
    return None


def observe(hwnd, web: bool = False, limit: int = 70) -> list:
    """The things in a window you could click, type into or read, top to bottom. Runs on the accessibility
    thread. Each is a dict: kind, name, value, x, y (the middle, on screen), password, focused, control.
    With web, only the page and the address bar: a browser's own buttons (profiles, extensions, sign in)
    are not what you're asking about."""
    import uiautomation as auto
    import win32gui
    wl, wt, wr, wb = win32gui.GetWindowRect(hwnd)
    found, seen, deadline = [], set(), time.time() + 3
    root = auto.ControlFromHandle(hwnd)
    extra = []
    if web:
        page = None
        for _ in range(6):  # a browser builds the page's tree the first time someone asks for it
            page = _page(root)
            if page is not None and len(list(auto.WalkControl(page, maxDepth=3))) > 2:
                break
            time.sleep(0.4)
        bar = _address_bar(root)
        if bar is not None:
            extra = [bar]
        root = page if page is not None else root
    walk = [(c, 0) for c in extra] + list(auto.WalkControl(root, includeTop=False, maxDepth=50))
    for c, depth in walk:
        if time.time() > deadline:
            break
        try:
            kind = KINDS.get(c.ControlTypeName)
            if not kind:
                continue
            r = c.BoundingRectangle
            if r.width() < 4 or r.height() < 4 or c.IsOffscreen:
                continue
            x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
            if not (wl <= x < wr and wt <= y < wb):
                continue
            name = re.sub(r"\s+", " ", c.Name or "").strip()
            password = kind == "field" and bool(c.IsPassword)
            value = ""
            if kind in ("field", "dropdown") and not password:
                try:
                    p = c.GetValuePattern()
                    value = (p.Value or "").strip() if p else ""
                except Exception:
                    pass
                name = name or (c.HelpText or "").strip() or "unlabelled"
            if not name:
                continue
            key = (kind, name[:60], x // 8, y // 8)
            if key in seen:
                continue
            seen.add(key)
            found.append({"kind": kind, "name": name[:90], "value": value[:60], "x": x, "y": y,
                          "password": password, "focused": bool(c.HasKeyboardFocus), "control": c})
        except Exception:
            continue
    # Text or a list row that only repeats a link, button or field adds nothing; nor do bullets and icons
    labels = {e["name"].lower() for e in found if e["kind"] not in ("text", "item")}
    kept, shown = [], set()
    for e in found:
        if e["kind"] in ("text", "item") and e["name"].lower() in labels:
            continue
        if e["kind"] == "text" and (not re.search(r"\w\w", e["name"]) or e["name"].lower() in shown):
            continue
        shown.add(e["name"].lower())
        kept.append(e)
    found = kept
    acts = [e for e in found if e["kind"] != "text"]
    texts = [e for e in found if e["kind"] == "text"]
    if len(acts) < 5:  # an app that tells accessibility little: read its words off the screen instead
        texts += _ocr_lines(hwnd)
    keep = acts[:limit - min(len(texts), 25)] + texts[:25]
    keep.sort(key=lambda e: (e["y"] // 12, e["x"]))
    return keep


def _ocr_lines(hwnd) -> list:
    import win32gui
    image = computer.capture(hwnd)
    if image is None:
        return []
    l, t, _, _ = win32gui.GetWindowRect(hwnd)
    out = []
    for line, words in computer._ocr(image, boxes=True):
        if not words or len(line.strip()) < 2:
            continue
        x0, y0 = min(wd[1] for wd in words), min(wd[2] for wd in words)
        x1, y1 = max(wd[1] + wd[3] for wd in words), max(wd[2] + wd[4] for wd in words)
        out.append({"kind": "text", "name": line.strip()[:90], "value": "", "x": int(l + (x0 + x1) / 2),
                    "y": int(t + (y0 + y1) / 2), "password": False, "focused": False, "control": None})
    return out[:40]


def describe(title: str, app: str, elements: list) -> str:
    lines = [f'Window in front: "{title[:80]}" ({app})']
    for n, e in enumerate(elements, 1):
        s = f'[{n}] {e["kind"]} "{e["name"]}"'
        if e["value"]:
            s += f' = "{e["value"]}"'
        if e["password"]:
            s += " (password box)"
        if e["focused"]:
            s += " (focused)"
        lines.append(s)
    if not elements:
        lines.append("(nothing readable in this window)")
    return "\n".join(lines)


def prompt(goal: str, history: list, screen: str) -> list:
    done = "\n".join(f"{n}. {h}" for n, h in enumerate(history, 1)) or "(none yet)"
    return [{"role": "system", "content": PLANNER},
            {"role": "user", "content": f"Goal: {goal}\n\nDone already (don't repeat):\n{done}\n\n{screen[:3000]}\n\n"
                                        "The next step toward the goal?"}]


def parse(text: str) -> dict:
    """The model's step, checked: a dict with do and what it needs, or {"do": "fail"}."""
    try:
        step = json.loads(text)
    except Exception:
        m = re.search(r"\{.*\}", text or "", re.S)
        try:
            step = json.loads(m[0]) if m else {}
        except Exception:
            step = {}
    if not isinstance(step, dict):
        return {"do": "fail", "say": "I lost track of what to do next."}
    do = str(step.get("do", "")).lower().strip()
    if do not in ("click", "type", "press", "scroll", "open", "go", "wait", "done", "fail"):
        return {"do": "fail", "say": "I lost track of what to do next."}
    step["do"] = do
    if "id" in step:
        try:
            step["id"] = int(step["id"])
        except (TypeError, ValueError):
            step.pop("id")
    if do == "click" and "id" not in step:
        return {"do": "fail", "say": "I couldn't tell what to click."}
    if do == "type":
        step["text"] = str(step.get("text", ""))
        step["enter"] = step.get("enter") in (True, "true", "yes", 1)
    if do == "press":
        step["keys"] = str(step.get("keys", "")).lower().replace(" ", "")
    return step


NO_CHANGE = "nothing changed on screen"


def changes(before: tuple, after: tuple) -> str:
    """What a step changed, in a few words for the model: (title, elements) before and after."""
    if before[0] != after[0]:
        return f'the window is now "{after[0][:60]}"'
    old = {(e["kind"], e["name"], e["value"]) for e in before[1]}
    new = [e for e in after[1] if (e["kind"], e["name"], e["value"]) not in old]
    if not new:
        return NO_CHANGE
    return "now showing: " + ", ".join(f'{e["kind"]} "{e["name"][:30]}"' + (f' = "{e["value"][:20]}"' if e["value"]
                                                                            else "") for e in new[:5])


SITES = {"youtube": "youtube.com", "gmail": "mail.google.com", "google drive": "drive.google.com",
         "google maps": "maps.google.com", "google calendar": "calendar.google.com", "google docs": "docs.google.com",
         "google sheets": "sheets.google.com", "github": "github.com", "linkedin": "linkedin.com",
         "amazon": "amazon.in", "flipkart": "flipkart.com", "chatgpt": "chatgpt.com", "wikipedia": "wikipedia.org",
         "reddit": "reddit.com", "instagram": "instagram.com", "twitter": "x.com", "netflix": "netflix.com",
         "stack overflow": "stackoverflow.com", "hugging face": "huggingface.co", "whatsapp web": "web.whatsapp.com",
         "google": "google.com"}
SITE_WORDS = re.compile(r"\b(" + "|".join(sorted(map(re.escape, SITES), key=len, reverse=True)) + r")\b", re.I)


def first_step(goal: str, where: str, find_app=None):
    """The obvious first step, without asking the model: a site or app the goal names that isn't in front.
    where is the window's title and address. find_app(name) says whether an app by that name exists."""
    low, here = goal.lower(), where.lower()
    if (m := re.match(r"(?:open|launch|start|go to|switch to|in) (?:the |my )?([\w][\w .+-]{1,30}?)(?: app)?"
                      r"(?:,| and | then | to |$)", low)) and find_app:
        name = m[1].strip()
        if not SITE_WORDS.fullmatch(name) and name not in here and find_app(name):
            return {"why": f"{name} isn't in front", "do": "open", "app": name}
    for m in SITE_WORDS.finditer(low):
        site = m[1].lower()
        if site == "google" and re.match(r" (?:chrome|drive|maps|docs|sheets|calendar)\b", low[m.end():]):
            continue  # "google chrome" is the browser, not the site
        host = SITES[site]
        if host.split(".")[0] not in here.replace(" ", "") and site.split()[0] not in here:
            return {"why": f"{site} isn't open yet", "do": "go", "url": host}
        return None
    return None


def keys_of(combo: str) -> list:
    names = {"esc": "escape", "return": "enter", "del": "delete", "pgdn": "pagedown", "pgup": "pageup",
             "control": "ctrl", "windows": "win", "arrowdown": "down", "arrowup": "up", "arrowleft": "left",
             "arrowright": "right"}
    return [names.get(k, k) for k in combo.split("+") if k]


def risky(step: dict, element: dict = None) -> str:
    """What a step would do that you should OK first, as words for the question, or ""."""
    if step["do"] == "click" and element and RISKY.search(element["name"]):
        return f'click "{element["name"][:50]}"'
    if step["do"] == "type" and step.get("enter") and element and SENDING_FIELD.search(element["name"]):
        return f'send "{step["text"][:60]}"'
    if step["do"] == "press" and step["keys"] in RISKY_KEYS:
        return f"press {step['keys'].replace('+', ' ')}"
    return ""


def secret(step: dict, element: dict = None) -> bool:
    """Typing a password or a code: Maya never does."""
    if step["do"] != "type":
        return False
    return bool(element and (element["password"] or SECRET_TEXT.search(element["name"])))


def same(a: dict, b: dict) -> bool:
    def core(step):
        return {k: v for k, v in step.items() if k != "why" and not k.startswith("_")}
    return core(a) == core(b)


def told(step: dict, element: dict = None) -> str:
    """The step in a few words, for the panel and the history."""
    name = f'{element["kind"]} "{element["name"][:50]}"' if element else ""
    return {"click": f"click {name}",
            "type": f'type "{step.get("text", "")[:60]}"' + (f" into {name}" if name else "") +
                    (" and press enter" if step.get("enter") else ""),
            "press": f"press {step.get('keys', '')}", "scroll": f"scroll {step.get('where', 'down')}",
            "open": f"open {step.get('app', '')}", "go": f"go to {step.get('url', '')}", "wait": "wait",
            "done": "done", "fail": "give up"}[step["do"]]
