"""Watches the keyboard for a double tap of Ctrl and prints "wake" for the overlay, and for Ctrl+Alt+S,
"save this for later", and prints "save".

It runs as its own small process: a keyboard hook in the busy overlay process could make typing lag.
Only Ctrl pressed and released on its own counts, so Ctrl+C, Ctrl+C never wakes Caramel.
It reads no other keys and keeps nothing. It exits when the overlay that started it exits.
"""

import ctypes
import ctypes.wintypes as w
import os
import queue
import sys
import threading

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_KEYBOARD_LL = 13
DOWN, UP = {0x100, 0x104}, {0x101, 0x105}  # key down and key up, with or without Alt
CTRL = {0x11, 0xA2, 0xA3}
TAP_MS = 350  # longer than this is holding Ctrl, not tapping it
GAP_MS = 450  # the most time between the two taps


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", w.DWORD), ("scanCode", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, w.WPARAM, w.LPARAM)
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, w.HINSTANCE, w.DWORD]
user32.SetWindowsHookExW.restype = w.HHOOK
user32.CallNextHookEx.argtypes = [w.HHOOK, ctypes.c_int, w.WPARAM, w.LPARAM]
user32.CallNextHookEx.restype = LRESULT
kernel32.GetModuleHandleW.restype = w.HMODULE
kernel32.OpenProcess.restype = w.HANDLE


class DoubleTap:
    def __init__(self):
        self.down = self.chord = False
        self.down_at = self.last_tap = 0

    def __call__(self, key: int, is_down: bool, ms: int) -> bool:
        """Feed one key event. True when it completes a double tap of Ctrl."""
        if key in CTRL:
            if is_down:
                if not self.down:  # holding a key repeats key-down: only the first counts
                    self.down, self.down_at, self.chord = True, ms, False
                return False
            if not self.down:
                return False
            self.down = False
            if self.chord or ms - self.down_at > TAP_MS:
                self.last_tap = 0
                return False
            if self.last_tap and ms - self.last_tap <= GAP_MS:
                self.last_tap = 0
                return True
            self.last_tap = ms
            return False
        if is_down:  # any other key: a shortcut, or typing
            self.chord = self.down
            self.last_tap = 0
        return False


def main():
    events = queue.Queue()
    tap = DoubleTap()

    @HOOKPROC
    def hook(code, kind, data):
        if code == 0 and (kind in DOWN or kind in UP):
            k = ctypes.cast(data, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if not k.flags & 0x10 and tap(k.vkCode, kind in DOWN, k.time):  # 0x10: a program typed it, not you
                events.put("wake")
            if k.vkCode == 0x53 and kind in DOWN and not k.flags & 0x10 and \
                    user32.GetAsyncKeyState(0x11) & 0x8000 and user32.GetAsyncKeyState(0x12) & 0x8000 and \
                    not user32.GetAsyncKeyState(0x10) & 0x8000:  # Ctrl+Alt+S
                events.put("save")
                return 1  # the app in front doesn't also get it
        return user32.CallNextHookEx(None, code, kind, data)

    def tell():  # printing happens here, so the hook returns at once
        while True:
            what = events.get()
            try:
                print(what, flush=True)
            except OSError:
                os._exit(0)

    def watch_parent(pid: int):
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if handle:
            kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)
        os._exit(0)

    threading.Thread(target=tell, daemon=True).start()
    if len(sys.argv) > 1:
        threading.Thread(target=watch_parent, args=(int(sys.argv[1]),), daemon=True).start()
    if not user32.SetWindowsHookExW(WH_KEYBOARD_LL, hook, kernel32.GetModuleHandleW(None), 0):
        print(f"error {ctypes.get_last_error()}", flush=True)
        return
    print("ready", flush=True)
    msg = w.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


if __name__ == "__main__":
    main()
