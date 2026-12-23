"""What Maya does on the computer itself: keys, typing, windows, reading the screen, the clipboard, clicking.

Everything acts on the target: the last window you used that isn't Maya's, so typing a request into her
panel still acts on your app. All of it stays on this computer: the screen is read by Windows' own
text recognition, and nothing is sent anywhere.
"""

import asyncio
import ctypes
import ctypes.wintypes as w
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# ---- Windows ---------------------------------------------------------------------

SHELL = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW", "Windows.UI.Core.CoreWindow",
         "NotifyIconOverflowWindow", "TopLevelWindowForOverflowXamlIsland", "XamlExplorerHostIslandWindow"}
# Where Ctrl+C can stop a running program instead of copying: Maya never presses it there.
NO_CTRL_C = {"cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "wsl.exe", "bash.exe", "conhost.exe",
             "openconsole.exe", "code.exe", "cursor.exe", "windsurf.exe", "antigravity.exe", "antigravity ide.exe",
             "mintty.exe", "alacritty.exe", "wezterm-gui.exe", "putty.exe"}


def window_exe(hwnd) -> str:
    import psutil
    import win32process
    try:
        return psutil.Process(win32process.GetWindowThreadProcessId(hwnd)[1]).name().lower()
    except Exception:
        return ""


def app_window(hwnd):
    """The top-level app window that hwnd belongs to, or None for the taskbar, the desktop and Maya herself."""
    import win32gui
    import win32process
    if not hwnd:
        return None
    hwnd = user32.GetAncestor(hwnd, 2)  # GA_ROOT
    if not hwnd or not win32gui.IsWindowVisible(hwnd):
        return None
    if win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid():
        return None
    if win32gui.GetClassName(hwnd) in SHELL:
        return None
    return hwnd


def foreground():
    return app_window(user32.GetForegroundWindow())


def title(hwnd) -> str:
    import win32gui
    try:
        return win32gui.GetWindowText(hwnd)
    except Exception:
        return ""


def bring(hwnd) -> bool:
    """Put a window in front, so keys go to it. Windows only lets the app in front do this, so borrow its turn."""
    import win32gui
    if not hwnd or not win32gui.IsWindow(hwnd):
        return False
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, 9)  # SW_RESTORE
    front = user32.GetForegroundWindow()
    if front == hwnd:
        return True
    mine, theirs = kernel32.GetCurrentThreadId(), user32.GetWindowThreadProcessId(front, None)
    user32.AttachThreadInput(mine, theirs, True)
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        user32.AttachThreadInput(mine, theirs, False)
    for attempt in range(2):
        for _ in range(20):
            if user32.GetForegroundWindow() == hwnd:
                time.sleep(0.05)  # let it settle before keys arrive
                return True
            time.sleep(0.02)
        if attempt == 0:
            # Windows lets the app that made the last input change the front window: tap a key nobody has (F24)
            _send([(0x87, 0, 0), (0x87, 0, 2)])
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
    return user32.GetForegroundWindow() == hwnd


def show(hwnd, how: str):
    import win32gui
    win32gui.ShowWindow(hwnd, {"minimize": 6, "maximize": 3, "restore": 9}[how])


def open_url(url: str) -> bool:
    """Open a link in your default browser. Windows' usual way (os.startfile, webbrowser) can fail silently
    when the browser's registration is out of date, as it was with Brave here: start the browser itself."""
    import subprocess
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations"
                                                      r"\https\UserChoice") as key:
            prog = winreg.QueryValueEx(key, "ProgId")[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog + r"\shell\open\command") as key:
            command = winreg.QueryValueEx(key, "")[0]
        m = re.match(r'\s*"([^"]+)"|\s*(\S+)', command)
        exe = m[1] or m[2]
        if exe.lower().endswith(".exe") and os.path.exists(exe):
            subprocess.Popen([exe, url], close_fds=True)
            return True
    except (OSError, TypeError):
        pass
    import webbrowser
    return webbrowser.open(url)


def online(host: str = "www.google.com") -> bool:
    """Can this computer reach the internet? A name lookup, then a connection, two seconds each."""
    import socket
    try:
        ip = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)[0][4][0]
        socket.create_connection((ip, 443), timeout=2).close()
        return True
    except OSError:
        return False


# ---- Keys --------------------------------------------------------------------------

VK = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "enter": 0x0D, "tab": 0x09, "escape": 0x1B,
      "space": 0x20, "backspace": 0x08, "delete": 0x2E, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
      "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "=": 0xBB, "-": 0xBD,
      "play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "stop": 0xB2}
VK.update({f"f{i}": 0x6F + i for i in range(1, 13)})
EXTENDED = {0x25, 0x26, 0x27, 0x28, 0x24, 0x23, 0x21, 0x22, 0x2E, 0x5B, 0xB3, 0xB0, 0xB1, 0xB2}


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", w.WORD), ("wScan", w.WORD), ("dwFlags", w.DWORD), ("time", w.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", w.DWORD), ("u", _INPUTUNION)]


def _send(events):
    arr = (INPUT * len(events))()
    for i, (vk, scan, flags) in enumerate(events):
        arr[i].type = 1  # keyboard
        arr[i].u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    user32.SendInput(len(events), arr, ctypes.sizeof(INPUT))


def _vk(name: str) -> int:
    if name in VK:
        return VK[name]
    if len(name) == 1:
        return user32.VkKeyScanW(ord(name)) & 0xFF
    raise ValueError(name)


def press(keys: list):
    """Press a shortcut like ["ctrl", "t"]: hold each key down in order, then let go in reverse."""
    codes = [_vk(k) for k in keys]
    down = [(c, 0, 1 if c in EXTENDED else 0) for c in codes]
    up = [(c, 0, (1 if c in EXTENDED else 0) | 2) for c in reversed(codes)]
    _send(down + up)


def mouse_moved(since, limit: int) -> bool:
    x, y = win32_cursor()
    return abs(x - since[0]) + abs(y - since[1]) > limit


def win32_cursor():
    pt = w.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def type_text(text: str) -> int:
    """Put text where the cursor is, in any language. It is pasted, not typed key by key: apps like the
    new Notepad garble fast synthetic keystrokes. Your clipboard is put back afterwards."""
    if not text:
        return 0
    old = get_clipboard()
    set_clipboard(text, private=True)
    ours = user32.GetClipboardSequenceNumber()
    press(["ctrl", "v"])
    time.sleep(0.4)  # the app reads the clipboard after it gets the keys
    if old and user32.GetClipboardSequenceNumber() == ours:  # nobody copied anything meanwhile
        set_clipboard(old)
    return len(text)


def _key_events(ch: str) -> list:
    if ch == "\n":
        return [(0x0D, 0, 0), (0x0D, 0, 2)]
    units = ch.encode("utf-16-le")
    out = []
    for i in range(0, len(units), 2):  # a letter outside the basic plane is two units
        code = int.from_bytes(units[i:i + 2], "little")
        out += [(0, code, 4), (0, code, 4 | 2)]  # KEYEVENTF_UNICODE, then key up
    return out


def type_keys(text: str, stop=None) -> int:
    """Type text letter by letter at a person's pace, so you can watch it appear. Long text is pasted
    instead. stop() is asked between letters; returns how many letters were typed."""
    import random
    if len(text) > 160:
        return type_text(text)
    for n, ch in enumerate(text):
        if stop and stop():
            return n
        _send(_key_events(ch))
        time.sleep(random.uniform(0.018, 0.045) + (0.06 if ch in " .,\n" and random.random() < 0.3 else 0))
    return len(text)


def escape_pressed() -> bool:
    """Was Esc pressed since the last time this was asked?"""
    return bool(user32.GetAsyncKeyState(0x1B) & 0x0001)


def glide(x: int, y: int, ring=None, ms: float = None) -> bool:
    """Move the mouse to (x, y) the way a hand does: a gentle curve, quick in the middle, slow at both ends.
    The ring follows it. Returns False if you moved the mouse meanwhile: you have taken over."""
    import math
    import random
    sx, sy = win32_cursor()
    dist = math.hypot(x - sx, y - sy)
    if dist < 2:
        if ring:
            ring.at(x, y)
        return True
    ms = ms or min(650, max(220, 160 + dist * 0.35))
    bend = random.choice((-1, 1)) * min(80, dist * 0.12)  # a slight arc, never a ruler-straight line
    cx = (sx + x) / 2 - (y - sy) / dist * bend
    cy = (sy + y) / 2 + (x - sx) / dist * bend
    steps = max(10, int(ms / 8))
    last = (sx, sy)
    for i in range(1, steps + 1):
        now = win32_cursor()
        if abs(now[0] - last[0]) + abs(now[1] - last[1]) > 25:
            return False
        t = i / steps
        e = t * t * t * (10 - 15 * t + 6 * t * t)  # minimum-jerk easing
        px = (1 - e) ** 2 * sx + 2 * (1 - e) * e * cx + e * e * x
        py = (1 - e) ** 2 * sy + 2 * (1 - e) * e * cy + e * e * y
        last = (round(px), round(py))
        user32.SetCursorPos(*last)
        if ring:
            ring.at(*last)
        time.sleep(ms / 1000 / steps)
    return True


def press_here(hwnd, x: int, y: int) -> str:
    """Click where the mouse already is, if that spot belongs to hwnd. Returns "" or why it didn't."""
    import win32gui
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    if not (l <= x < r and t <= y < b):
        return "outside"
    under = user32.WindowFromPoint(w.POINT(x, y))
    if not under or user32.GetAncestor(under, 2) != hwnd:
        return "covered"
    hit = user32.SendMessageW(hwnd, 0x0084, 0, (y & 0xFFFF) << 16 | (x & 0xFFFF))
    if hit in (3, 8, 9, 20, 21):
        return "frame"
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.04)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    return ""


def scroll(clicks: int):
    """Turn the mouse wheel where the mouse is: positive is up."""
    for _ in range(abs(clicks)):
        user32.mouse_event(0x0800, 0, 0, 120 if clicks > 0 else -120, 0)
        time.sleep(0.03)


# ---- Clipboard -------------------------------------------------------------------------

_clip_lock = threading.Lock()


def get_clipboard() -> str:
    import win32clipboard
    with _clip_lock:
        for _ in range(10):
            try:
                win32clipboard.OpenClipboard()
                break
            except Exception:
                time.sleep(0.05)
        else:
            return ""
        try:
            if win32clipboard.IsClipboardFormatAvailable(13):  # CF_UNICODETEXT
                return win32clipboard.GetClipboardData(13) or ""
            return ""
        finally:
            win32clipboard.CloseClipboard()


def set_clipboard(text: str, private: bool = False):
    """private keeps it out of the clipboard history (Win+V) and cloud clipboard."""
    import win32clipboard
    with _clip_lock:
        for _ in range(10):
            try:
                win32clipboard.OpenClipboard()
                break
            except Exception:
                time.sleep(0.05)
        else:
            return
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(13, text)
            if private:
                for name in ("ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory",
                             "CanUploadToCloudClipboard"):
                    fmt = win32clipboard.RegisterClipboardFormat(name)
                    win32clipboard.SetClipboardData(fmt, b"\0\0\0\0")
        finally:
            win32clipboard.CloseClipboard()


def copy_selection(hwnd) -> str:
    """The text you have selected in the target window, or "". Tries Windows' accessibility first;
    falls back to pressing Ctrl+C, except in terminals and code editors, then puts your clipboard back."""
    if not bring(hwnd):  # if you typed the request, Maya's own box has the keyboard: hand it back first
        return ""
    text = ui.run(_uia_selection).result()
    if text.strip() or window_exe(hwnd) in NO_CTRL_C:
        return text.strip()
    before, old = user32.GetClipboardSequenceNumber(), get_clipboard()
    press(["ctrl", "c"])
    for _ in range(15):
        time.sleep(0.03)
        if user32.GetClipboardSequenceNumber() != before:
            time.sleep(0.03)
            text = get_clipboard()
            if old:
                set_clipboard(old)  # leave your clipboard as it was
            return text.strip()
    return ""


# ---- Reading the screen ------------------------------------------------------------------

def capture(hwnd):
    """A picture of one window, even when Maya or another window covers part of it."""
    import win32gui
    import win32ui
    from PIL import Image, ImageGrab
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    width, height = r - l, b - t
    if width < 20 or height < 20:
        return None
    image = None
    try:
        hdc = win32gui.GetWindowDC(hwnd)
        src = win32ui.CreateDCFromHandle(hdc)
        mem = src.CreateCompatibleDC()
        bmp = win32ui.CreateBitmap()
        bmp.CreateCompatibleBitmap(src, width, height)
        mem.SelectObject(bmp)
        if user32.PrintWindow(hwnd, mem.GetSafeHdc(), 2):  # PW_RENDERFULLCONTENT: browsers too
            image = Image.frombuffer("RGB", (width, height), bmp.GetBitmapBits(True), "raw", "BGRX", 0, 1)
        win32gui.DeleteObject(bmp.GetHandle())
        mem.DeleteDC()
        src.DeleteDC()
        win32gui.ReleaseDC(hwnd, hdc)
    except Exception:
        image = None
    if image is None or np.asarray(image.convert("L").reduce(8)).max() < 8:  # it came out black: photograph it
        image = ImageGrab.grab(bbox=(l, t, r, b), all_screens=True)
    return image


def _ocr(image, boxes: bool = False) -> list:
    """The lines of text in a picture. With boxes: (line, [(word, left, top, width, height), ...]) in the
    picture's own pixels."""
    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import Buffer
    width = image.width
    if max(image.size) < 1400:  # small text reads better a little larger
        image = image.resize((image.width * 3 // 2, image.height * 3 // 2))
    scale = min(1.0, 9999 / max(image.size))
    if scale < 1:
        image = image.resize((int(image.width * scale), int(image.height * scale)))
    back = width / image.width  # from the enlarged picture's pixels to the original's
    data = np.asarray(image.convert("RGBA"))[:, :, [2, 1, 0, 3]].tobytes()
    buf = Buffer(len(data))
    buf.length = len(data)
    memoryview(buf)[:] = data
    bitmap = SoftwareBitmap.create_copy_from_buffer(buf, BitmapPixelFormat.BGRA8, image.width, image.height,
                                                    BitmapAlphaMode.PREMULTIPLIED)

    async def read():
        result = await OcrEngine.try_create_from_user_profile_languages().recognize_async(bitmap)
        if not boxes:
            return [line.text for line in result.lines]
        return [(line.text, [(wd.text, wd.bounding_rect.x * back, wd.bounding_rect.y * back,
                              wd.bounding_rect.width * back, wd.bounding_rect.height * back) for wd in line.words])
                for line in result.lines]

    return asyncio.run(read())


def read_window(hwnd) -> str:
    """The text in a window, read by Windows' own text recognition."""
    image = capture(hwnd)
    if image is None:
        return ""
    lines = [l.strip() for l in _ocr(image) if len(l.strip()) > 1]
    return "\n".join(lines)


# ---- Seeing: pictures for the vision model, and clicking where it points ------------------

def shrink(image, side: int = 768) -> str:
    """The picture as base64 JPEG, at most side pixels across: the model reads small pictures much faster."""
    import base64
    import io
    scale = min(1.0, side / max(image.size))
    if scale < 1:
        image = image.resize((round(image.width * scale), round(image.height * scale)))
    out = io.BytesIO()
    image.convert("RGB").save(out, "JPEG", quality=90)
    return base64.b64encode(out.getvalue()).decode()


def find_text(image, name: str):
    """Where the words of `name` are written in the picture, like a button's label: (x, y) of their middle,
    or None. Short lines win: a button says "Share", a sentence only mentions it."""
    want = _norm(name).split()
    if not want:
        return None
    best = None
    for line, words in _ocr(image, boxes=True):
        have = [_norm(wd[0]) for wd in words]
        for i in range(len(have) - len(want) + 1):
            if have[i:i + len(want)] == want:
                part = words[i:i + len(want)]
                l, t = min(p[1] for p in part), min(p[2] for p in part)
                r, b = max(p[1] + p[3] for p in part), max(p[2] + p[4] for p in part)
                key = len(have)
                if best is None or key < best[0]:
                    best = (key, ((l + r) / 2, (t + b) / 2))
    return best[1] if best else None


def whole_screen():
    from PIL import ImageGrab
    return ImageGrab.grab()


def window_box(hwnd):
    import win32gui
    return win32gui.GetWindowRect(hwnd)


def click_at(hwnd, x: int, y: int) -> str:
    """Click at a point on the screen, if that point is part of hwnd. Returns "" or why it didn't click."""
    import win32gui
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    if not (l <= x < r and t <= y < b):
        return "outside"
    under = user32.WindowFromPoint(w.POINT(x, y))
    if not under or user32.GetAncestor(under, 2) != hwnd:  # Maya or another window is on top of that spot
        return "covered"
    hit = user32.SendMessageW(hwnd, 0x0084, 0, (y & 0xFFFF) << 16 | (x & 0xFFFF))  # WM_NCHITTEST
    if hit in (3, 8, 9, 20, 21):  # the window's own menu, minimize, maximize, close and help buttons
        return "frame"
    back = win32_cursor()
    user32.SetCursorPos(x, y)
    time.sleep(0.05)
    user32.mouse_event(0x0002, 0, 0, 0, 0)  # left down
    user32.mouse_event(0x0004, 0, 0, 0, 0)  # left up
    time.sleep(0.05)
    user32.SetCursorPos(*back)
    return ""


# ---- Clicking things by name, through Windows' accessibility -----------------------------

CLICKABLE = {"ButtonControl", "HyperlinkControl", "MenuItemControl", "TabItemControl", "ListItemControl",
             "CheckBoxControl", "RadioButtonControl", "SplitButtonControl", "TreeItemControl", "EditControl",
             "ComboBoxControl", "DataItemControl"}


class UI:
    """Accessibility calls are COM calls: they all run on one thread that has COM set up."""

    def __init__(self):
        self.thread = ThreadPoolExecutor(max_workers=1, initializer=self._start)

    @staticmethod
    def _start():
        import uiautomation as auto
        UI.keep = auto.UIAutomationInitializerInThread()

    def run(self, fn, *args):
        return self.thread.submit(fn, *args)


ui = UI()


def _uia_selection() -> str:
    import uiautomation as auto
    try:
        focused = auto.GetFocusedControl()
        pattern = focused.GetPattern(auto.PatternId.TextPattern) if focused else None
        if pattern:
            return "".join(r.GetText(-1) for r in pattern.GetSelection())
    except Exception:
        pass
    return ""


def _uia_field():
    """The text in the box where the cursor is, or None if this app doesn't let it be read. Never a password box."""
    import uiautomation as auto
    try:
        focused = auto.GetFocusedControl()
        if not focused or focused.IsPassword:
            return None
        if pattern := focused.GetPattern(auto.PatternId.TextPattern):
            text = pattern.DocumentRange.GetText(200_000)
            return text if len(text) < 200_000 else None
        if pattern := focused.GetPattern(auto.PatternId.ValuePattern):
            return pattern.Value or ""
    except Exception:
        pass
    return None


def in_text_box() -> bool:
    """Is the cursor in something you write in? Then "select all, delete" removes words, never files."""
    import uiautomation as auto
    try:
        focused = auto.GetFocusedControl()
        return bool(focused) and not focused.IsPassword and focused.ControlTypeName in ("EditControl", "DocumentControl") \
            and window_exe(foreground() or 0).lower() != "explorer.exe"
    except Exception:
        return False


def arrived(text: str, before, after):
    """Did text land in the box? True, False, or None if there's no telling. before and after are what the box held."""
    if before is None or after is None:
        return None
    plain = lambda s: re.sub(r"\W+", "", s.lower())  # apps change quotes, spaces and line ends  # noqa: E731
    tail = plain(text)[-30:]
    if not tail:
        return None
    if plain(after).count(tail) > plain(before).count(tail):
        return True
    return False if plain(after) == plain(before) else None


def changed(before, after) -> bool:
    """Whether two pictures of a window differ. If one is missing the window closed or moved: that is a change."""
    if before is None or after is None or before.size != after.size:
        return True
    a, b = (np.asarray(i.convert("L").reduce(2), dtype=np.int16) for i in (before, after))
    different = np.abs(a - b) > 12
    if different.sum() < 4:
        return False
    return int(different.any(axis=0).sum()) > 2  # a blinking text cursor is only a thin line


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s.lower().replace("&", " and "))).strip()


def _click(hwnd, name: str):
    import uiautomation as auto
    want = _norm(name)
    if not want:
        return None
    root = auto.ControlFromHandle(hwnd)
    best, deadline = None, time.time() + 4
    for control, depth in auto.WalkControl(root, includeTop=False, maxDepth=60):
        if time.time() > deadline:
            break
        try:
            if control.ControlTypeName not in CLICKABLE:
                continue
            have = _norm(control.Name or "")
            if not have:
                continue
            score = 4 if have == want else 3 if have.startswith(want + " ") else \
                2 if set(want.split()) <= set(have.split()) else 1 if want in have else 0
            if not score or control.IsOffscreen:
                continue
            key = (score, -len(have))
            if best is None or key > best[0]:
                best = (key, control)
                if score == 4:
                    break
        except Exception:
            continue
    if not best:
        return None
    control = best[1]
    label, kind = control.Name, control.ControlTypeName
    if kind in ("EditControl", "ComboBoxControl"):
        control.SetFocus()
    else:
        for getter in ("GetInvokePattern", "GetSelectionItemPattern", "GetTogglePattern"):
            try:
                pattern = getattr(control, getter)()
                if pattern:
                    {"GetInvokePattern": lambda p: p.Invoke(), "GetSelectionItemPattern": lambda p: p.Select(),
                     "GetTogglePattern": lambda p: p.Toggle()}[getter](pattern)
                    break
            except Exception:
                continue
        else:
            back = win32_cursor()
            control.Click(simulateMove=False)
            user32.SetCursorPos(*back)
    return label


def click(hwnd, name: str):
    """Press the button, link, tab or menu item with that name. Returns its real name, or None."""
    return ui.run(_click, hwnd, name).result()
