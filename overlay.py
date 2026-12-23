"""Maya, the voice helper on your desktop: a small helper that floats over your screen.

Double-tap Ctrl (or click the caramel chip) and say what you need:
  "open Notepad", "remind me in 10 minutes to stretch", "what are my reminders?", or just ask something.
It also serves the call and podcast page at http://127.0.0.1:7861, with the same voice, so they share the GPU.

Run it with pythonw (start_overlay.bat does) so there is no console window. It logs to overlay.log.
"""

import argparse
import asyncio
import json
import ctypes
import ctypes.wintypes
import difflib
import math
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import traceback
from collections import Counter, deque
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
from num2words import num2words

ROOT = Path(__file__).resolve().parent
PORT = 7861
VOICE, TONE = "caramel-2-female", "normal"
LISTEN_FIRST, LISTEN_AFTER = 8, 6  # seconds to wait for you to start talking
END_FRAMES = 22  # about 0.7 s of silence ends what you say: requests often have a pause in them
EARLY_FRAMES = 5  # after 0.16 s of quiet Whisper starts on what you said so far, while the pause goes on
QUICK_FRAMES = 9  # a whole command that needs no model ("new tab", "volume up") runs after 0.3 s of quiet
EARLY_MAX = 4 * 16000 // 512  # only short requests are written down early: long ones are rarely commands
QUICK = {"keys", "volume", "media", "window", "switch", "open"}  # done on this computer, no model needed
UNFINISHED = re.compile(r"\b(?:and|then|to|the|a|an|with|in|on|for|of|my|this|that|open)$")
HISTORY_IDLE = 600  # after 10 quiet minutes, small talk starts fresh
SLEPT = timedelta(minutes=3)  # a longer gap in the clock means the laptop slept; shorter naps get no hello
UNSURE, UNSURE_SECONDS = -0.8, 4  # her ears guessing at several seconds of sound: people talking nearby, a film.
# Real requests scored -0.28 to -0.65, a conversation across the room -0.85 and lower.
# Acting while you're still talking: "open notepad and..." opens Notepad at the "and". The idea is from OpenDive
# (github.com/sahilmahendrakar/opendive). Only opening an app is done early: anything else waits for the whole sentence.
HEAD_FIRST, HEAD_EVERY, HEAD_TRIES = 34, 14, 4  # first look after 1.1 s, then every 0.45 s while it may still come
HEAD_START = re.compile(r"^(?:(?:okay|ok|so|hey|maya|now|please|just|can you|could you|will you|go ahead and|i want you to)[, ]+)*"
                        r"(?:open|launch)(?: up)? (?:the |my )?([\w .+-]{2,30}?),? (?:and|then)\b")
HEAD_MAYBE = re.compile(r"^(?:(?:okay|ok|so|hey|maya|now|please|just|can|could|will|you|go|ahead|and|i|want|to)\b[, ]*)*"
                        r"(?:(?:open|launch)\b(?!.*\b(?:and|then)\b).*)?$")
VOICED_FRAMES = 8  # at least a quarter second of voice, so a click or a cough isn't a request
from tasks import PHANTOMS  # what Whisper writes when it hears only noise
import commands as maya_commands  # what the trained model may ask for
import lessons  # what you teach her by correcting her
import followup  # "add it to my tasks": what "it" means
EXAMPLES = ("Say \u201copen Notepad\u201d, \u201cnew tab\u201d, \u201cstart typing\u201d, "
            "\u201csummarize this\u201d, \u201cclick send\u201d, or ask me something.")

AMBER, AMBER_DEEP, BURNT, BURNT_SOFT, SALT = "#e7a33e", "#d98d22", "#431407", "#6a2a0c", "#fffaf0"
STRAND = ("#431407", "#8a3a0d", "#f6c877")

CHAT = """You are Maya, a small, warm voice helper that floats on the user's Windows desktop. Everything you write is spoken out loud.
Answer in one or two short sentences of plain spoken English: no lists, no markdown, no emoji. Write numbers as words.
What you read is a speech transcript, so it can contain mishearings. If something makes no sense, ask.
You can open, close and switch apps, find and open files, remember facts the user tells you, press shortcuts like new tab or save, control music, type what the user says, read or summarize what is on the screen, rewrite selected text, click buttons by name, change the volume, keep reminders and keep a task list. Those requests are handled by simple rules before they reach you. If a request like that reached you, it wasn't understood: ask the user to say it simply, like "open Notepad", "new tab", "type hello", "summarize this", "click send" or "remind me in ten minutes to stretch".
You can also look things up on the web and check the weather, when the user asks a question about news, prices, results or the weather. You can look at the screen and describe pictures, charts and icons when the user says "look at my screen", and click things you see, like "click the gear icon". You can read the user's WhatsApp when they ask, like "check my WhatsApp" or "check the project group, what's left to do". In this conversation you can't see the screen, and you can't reach email. Never claim that you did something. If you don't know, say so.
When the user asks for a joke, tell one. When they ask you to roast someone, tease that person in one funny, kind sentence."""
THINKING = re.compile(r"(?:(?:okay|ok|alright|hmm|so|well)[, ]+)*(?:let's see\b|let me (?:see|think)\b|the user\b|i need to figure out)", re.I)
LOST = "Sorry, I didn't catch what you'd like me to do. Can you say it another way?"
LOST_MESSAGE = "I didn't get who to message, or what to say. Try, message Sam that I'll be late."
CLAIMS = re.compile(r"^(?:okay|ok|sure|yes|alright|done)?[\s,.!]*(?:i|i've|i'm|i'll|we|we'll|maya)(?: have| has| am| is| will| just| "
                    r"going to)*(?: now)? (?:click|sent|send|open|typ|check|add|set |play|clos|messag|call(?!\w* you\b)|press|"
                    r"creat|sav|delet|remov|book|connect|repl)\w*", re.I)
ABOUT_HERSELF = re.compile(r"^(?:okay|ok|sure|yes)?[\s,.!]*maya (?:can|will|has|is going to)\b", re.I)  # she says "I"
STOP_TYPING = re.compile(r"\b(?:stop|done|finish(?:ed)?|that's all|that is all|enough)\b")
SEND_NOW = re.compile(r"(?:(?:okay|ok|now|and|so|please|yes|just|you can) )*(?:(?:click|press|hit|tap)(?: on)? )?(?:the )?send"
                      r"(?: (?:it|this|that|button|(?:the |this |that )?message))?(?: now| please)*")


HINTS = "Open Notepad. Close Notepad. Calculator, Google Chrome, WhatsApp, VS Code, File Explorer"
JUST_TELL = re.compile(r"^[^.!?]{0,40}[,.!?]\s*(?:just |please |so |and )*((?:tell|give|sing) (?:me|us)\b.{3,80})$", re.I)


def hollow(answer: str, said: str) -> bool:
    """The small chat model, given a request it can't do, repeats it or says it did it. That's worse than no answer."""
    if THINKING.match(answer.strip()):
        return True
    echo, heard = (" ".join(re.findall(r"[\w']+", x.lower())) for x in (answer, said))
    if len(echo.split()) >= 3 and f" {echo} " in f" {heard} ":
        return True
    asked = re.search(r"\b(?:what|who|how|can|do|does|are|is) (?:you|maya|else)\b|\bwhat can\b", said, re.I)
    if ABOUT_HERSELF.match(answer.strip()) and not asked:
        return True
    return bool(CLAIMS.match(answer.strip())) or (len(said.split()) > 2 and lessons.alike(
        re.sub(r"[^\w ]", "", answer), re.sub(r"[^\w ]", "", said)) > 0.7)


SCREEN = """You are Maya, a small, warm voice helper on the user's Windows desktop. Everything you write is spoken out loud.
Below is {where}. Do what the user asks about it in two to four short sentences of plain spoken English: no lists, no markdown, no emoji, no code.
Answer only from the text. If the answer isn't in it, say so."""
LOOK = """You are Maya, a small, warm voice helper on the user's Windows desktop, looking at a picture of {where}. Everything you write is spoken out loud.
Answer the user's question about the picture in one to three short sentences of plain spoken English: no lists, no markdown, no emoji.
Say only what you can see. If you can't tell, say so."""
POINT = "Locate {what} in the image, output its bbox coordinates using JSON format."  # Qwen's own wording
DESCRIBED = re.compile(r"\b(?:icon|logo|image|picture|symbol|arrow|red|green|blue|yellow|orange|purple|black|white|grey|"
                       r"gray|round|square|big|small|little|top|bottom|left|right|corner|first|second|third|last)\b")
RISKY_CLICK = re.compile(r"\b(?:delete|remove|send|pay|buy|purchase|order|checkout|submit|post|publish|uninstall|format|"
                         r"erase|discard|reset|transfer|sign out|log ?out|install|accept|allow|confirm|unsubscribe|"
                         r"close|trash|bin)\b", re.I)
READER = "qwen2.5:3b"  # reads text off the screen when every search site fails: see web_answer
ROUTER = """You turn a misheard voice request into commands for a desktop helper called Maya. The text is a speech transcript, so words can be wrong: "tumorize" means summarize, "my uh" or "mia" is the name Maya.
Reply with JSON only: {"commands": ["...", "..."]}, one command per step, written exactly in these forms:
open <app> | close <app> | switch to <app> | new tab | close tab | save this | undo that | select all | copy that | paste it | scroll down | press enter | minimize this | next song | pause the music | volume up | volume down | set volume to <number> | mute | search for <words> | type <text> | start typing | stop typing | summarize this | read this | what does this say | make this <how> | translate this to <language> | click <button name> | look at my screen | remind me <when> to <task> | add <task> to my tasks | what are my tasks | find my <file> | open my <file> | remember that <fact> | what do you remember | what's the weather in <place> | look up <question> | add the word <name>
If the user is chatting, asking a question or the request fits none of these, reply {"commands": []}.
"Here", "this" and "in here" mean the app the user is already in: don't open a new one.
Examples:
"so the screen you're seeing please summarize" -> {"commands": ["summarize this"]}
"write hello world in here" -> {"commands": ["type hello world"]}
"clear the box out" -> {"commands": ["select all", "press delete"]}
"put a fresh line in" -> {"commands": ["press enter"]}
"could you put the sound a bit louder" -> {"commands": ["volume up"]}
"get me to my email in chrome" -> {"commands": ["open chrome"]}
"fire up notepad and write hello world" -> {"commands": ["open notepad", "type hello world"]}
"why is the sky blue" -> {"commands": []}
"I had a long day" -> {"commands": []}
"we should build a robot for farmers" -> {"commands": []}"""
WEB = """You are Maya, a voice helper; your words are spoken aloud. Today is {today}; the user is in India.
Answer from the search results in two or three short spoken sentences, with the concrete facts they give: names, numbers, prices, dates. No lists, links or markdown, and don't mention the results themselves. If they don't answer it, say you couldn't find it."""
REWRITE = """You rewrite text exactly as the user asks: fix it, shorten it, change its tone, translate it.
Reply with only the new text, ready to paste: no quotes, no tags, no notes, nothing before or after it.
Keep the meaning, names and numbers, and keep the original language unless asked to translate.
Don't add anything that wasn't there: no greeting, no sign-off, no thank you, no new sentences."""


COMPOSE = """You write what the user asks for, ready to use as it is. Reply with only the text itself: no "here is",
no notes, no markdown. Separate paragraphs with an empty line. Unless they ask for another length, an essay or article
has 3 short paragraphs and an email or letter is under 100 words. Don't invent names, numbers, dates or
reasons: if one is needed, write it in square brackets, like [name] or [reason]."""


# ---- Sound in and out ----------------------------------------------------------------

class Mic:
    """The microphone, open only while Maya is listening."""

    def __init__(self, loop, device=None):
        self.loop, self.device = loop, device
        self.frames = asyncio.Queue()
        self.stream, self.level, self.hold = None, 0.0, False

    def start(self):
        import sounddevice as sd
        if self.stream is None:
            self.stream = sd.InputStream(samplerate=16000, channels=1, dtype="float32", blocksize=512,
                                         device=self.device, callback=self._heard)
            self.stream.start()

    def _heard(self, data, frames, at, status):
        x = data[:, 0].copy()
        self.level = min(1.0, float(np.sqrt(np.mean(x * x))) * 8)
        if not self.hold:
            self.loop.call_soon_threadsafe(self.frames.put_nowait, x)

    def drain(self):
        while not self.frames.empty():
            self.frames.get_nowait()

    def stop(self):
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None
        self.level = 0.0
        self.drain()


class Player:
    """The speakers. It waits for a quarter second of sound before it starts, so the voice never runs dry."""
    PREBUFFER = 12000

    def __init__(self, loop, rate: int):
        self.loop, self.rate = loop, rate
        self.lock = threading.Lock()
        self.chunks, self.pos, self.queued = deque(), 0, 0
        self.flowing = self.ending = False
        self.empty = asyncio.Event()
        self.empty.set()
        self.stream, self.level = None, 0.0

    def open(self):
        import sounddevice as sd
        if self.stream is None:
            self.stream = sd.OutputStream(samplerate=self.rate, channels=1, dtype="float32", callback=self._play)
            self.stream.start()

    def close(self):
        self.stop()
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None

    def feed(self, audio: np.ndarray):
        self.open()
        with self.lock:
            self.chunks.append(audio.astype(np.float32))
            self.queued += len(audio)
            self.ending = False
        self.empty.clear()

    async def finish(self):
        """Play what is left, and return when it has all come out."""
        with self.lock:
            self.ending = True
        while True:
            await self.empty.wait()
            with self.lock:
                if not self.chunks:
                    return
            self.empty.clear()

    def stop(self):
        with self.lock:
            self.chunks.clear()
            self.pos = self.queued = 0
            self.flowing = self.ending = False
        self.empty.set()

    def _play(self, out, frames, at, status):
        out.fill(0)
        n, done = 0, False
        with self.lock:
            if not self.flowing and self.queued and (self.queued >= self.PREBUFFER or self.ending):
                self.flowing = True
            if self.flowing:
                while n < frames and self.chunks:
                    c = self.chunks[0]
                    take = min(frames - n, len(c) - self.pos)
                    out[n:n + take, 0] = c[self.pos:self.pos + take]
                    n, self.pos = n + take, self.pos + take
                    if self.pos >= len(c):
                        self.chunks.popleft()
                        self.pos = 0
                self.queued -= n
                if not self.chunks:
                    self.flowing = False
                    done = self.ending
        self.level = min(1.0, float(np.sqrt(np.mean(out[:max(n, 1), 0] ** 2))) * 5)
        if done:
            self.loop.call_soon_threadsafe(self.empty.set)


def chime(rate: int, up: bool = True) -> np.ndarray:
    """Two soft notes: rising when Maya starts listening, falling when it stops."""
    notes = (659.25, 880.0) if up else (880.0, 659.25)
    parts = []
    for f in notes:
        t = np.arange(int(rate * 0.09)) / rate
        parts.append(np.sin(2 * np.pi * f * t) * np.hanning(len(t)) * 0.12)
    return np.concatenate(parts).astype(np.float32)


def say_right(s: str) -> str:
    """Fix what the voice would read badly: "₹3,399" is "3,399 rupees", "FLY91" is "FLY 91"."""
    s = re.sub(r"(?:₹|\bRs\.?|\bINR)\s?([\d,]+(?:\.\d+)?)", r"\1 rupees", s)
    s = re.sub(r"\$\s?([\d,]+(?:\.\d+)?)", r"\1 dollars", s)
    s = re.sub(r"\b([A-Za-z]+)(\d+)\b", r"\1 \2", s)
    return s


def tick_sound(rate: int) -> np.ndarray:
    """One soft high note: done."""
    t = np.arange(int(rate * 0.07)) / rate
    return (np.sin(2 * np.pi * 1046.5 * t) * np.hanning(len(t)) * 0.08).astype(np.float32)


# ---- The brain: listens, understands and answers, on its own thread -----------------------

class Brain:
    def __init__(self, args, post):
        self.args, self.post = args, post
        self.loop = self.session = self.app = None
        self.ready, self.state = False, "loading"
        self.pending = None  # a reminder that is waiting for its time
        self.turns, self.turned_at, self.replies = [], 0.0, []  # the last few (what you said, what Maya said)
        self.last = None  # how the last request went, for "no, I meant..."
        self.outcome, self.guessed, self.lesson = "", "", None  # this request: "failed", what a model took it as
        self.city_ask = None  # (when, the weather request) while she asks which city
        self.head, self.heading = None, None  # the app opened while you were still talking, and the task doing it
        self.wa_about = None  # (when, chat name): who "him" is
        self.wa_yours = False  # the message waiting for your OK was typed by you
        self.maybe, self.meant = "", None  # a guess to ask about; (when, command, what you said) while she waits for yes
        self.in_steps, self.teach_ask = False, None  # teach_ask: (when, request) after "that's wrong"
        self.check_reminder = None  # (when, plan): a reminder read back to you, waiting for yes, no or a new time
        self.last_todo_add = 0.0  # when you last added a task: "and the second one is..." follows it
        self.fired, self.fired_at = None, 0.0  # the last reminder that went off, for "snooze"
        self.history, self.talked = [], 0.0
        self.dictating, self.dictated, self.stop_after = False, 0, False  # taking down a list of tasks
        self.told = (0.0, None)  # when the task list was last read out, and what it was
        self.computer, self.target = None, None  # acting on the app in front of you
        self.typing, self.typed_end, self.last_typed = False, "", ""  # voice typing
        self.by_hand = False  # this request was typed into the panel, not said
        self.found, self.found_at = [], 0.0  # files Maya just found, for "open the second one"
        self.last_web = (0.0, "", "")  # when, what was searched, what Maya answered: for follow-ups
        self.facts_told = None  # the day the morning hello last mentioned things you asked Maya to remember
        self.recorder = None  # taking meeting notes
        self.offered = (0.0, [])  # action items Maya offered to add to your tasks
        self.to_click = None  # (when, window, x, y, name): a click Maya asked you to confirm
        self.agent_hold = None
        self.last_reminder = None
        self.yt_last = None  # (when, query): "play the second video"
        self.photo_at = 0.0  # when a WhatsApp photo was last on show, for "next photo"
        self.played = 0.0  # when you last used the media keys: "stop it" is about the music
        self.wa_ask = None  # (when, {"name", "text"}): a WhatsApp message waiting for who or what
        self.wa_draft = None  # (when, chat name, text): written in WhatsApp, waiting for your OK to send  # (made at, due): "and also at 2 I have another one" uses the same day  # agent mode waiting for your OK: (when, goal, history, step, element name)
        self.offer = None  # (when, plan): a reminder Maya suggested on her own
        self.seen_hits, self.seen_at = [], 0.0  # what "open it" means after "what was that article…"
        self.glance_key, self.glance_since, self.glanced = None, 0.0, {}  # watch mode: the window in front
        self.urls = {}  # browser tab title -> its address
        self.suggested_at, self.suggested = 0.0, {}  # quiet suggestions: when the last one was, and which
        self.task_time = {}  # task id -> seconds spent on windows that look like it, today
        self.timers = {"whatsapp": 0.0, "embed": 0.0, "told": time.time(), "profile": time.time()}
        self.wa_waiting, self.watch_told_day = [], None

    # Called from the window -------------------------------------------------------------

    def run(self):
        threading.Thread(target=lambda: asyncio.run(self.main()), name="brain", daemon=True).start()

    def call(self, name: str, *args):
        if self.loop:
            self.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(getattr(self, name)(*args)))

    def level(self) -> float:
        if not self.ready:
            return 0.0
        return self.player.level if self.state == "speaking" else self.mic.level if self.state in (
            "listening", "hearing") else 0.0

    def set(self, state: str):
        self.state = state
        self.post("state", state)

    # Starting -------------------------------------------------------------------------------

    async def main(self):
        self.loop = asyncio.get_running_loop()
        try:
            await self.load()
        except Exception as exc:
            traceback.print_exc()
            self.post("fatal", f"Maya couldn't start: {exc}")
            return
        if self.args.welcome:
            await self.welcome()
        asyncio.ensure_future(self.watch_activity())
        await self.keep_time()

    async def welcome(self, back: bool = False):
        """Say hello after you sign in to Windows, or come back after sleep: the day, the time, what is on today."""
        if self.on_call():
            return
        todo = self.todo.open_items()
        when, what = self.told
        if todo and (time.time() - when > 3 * 3600 or not {i["id"] for i in todo} <= set(what or [])):
            self.told = (time.time(), [i["id"] for i in todo])  # once in a while, not after every short break
        else:
            todo = []
        now = datetime.now()
        said, shown = self.tasks.welcome_words(self.args.name, now, self.reminders.upcoming(), back, todo,
                                                self.args.say_name)
        facts = self.memory.for_today(now) if self.facts_told != now.date() else []
        if facts:  # once a day: "Don't forget, your standup is at 10."
            self.facts_told = now.date()
            said[-1:-1] = [f"Don't forget, {self.yours(f['text'])}." for f in facts]
            shown += "\n" + "\n".join(f"\u2022 {self.yours(f['text'])[:1].upper()}{self.yours(f['text'])[1:]}"
                                       for f in facts)
        if self.watching.watching() and self.watch_told_day != now.date():  # once a day: say she's watching
            self.watch_told_day = now.date()
            try:
                await asyncio.wait_for(self.check_whatsapp(quiet=True), 8)
            except Exception:
                pass
            waiting = self.wa_waiting
            if waiting:
                names = self.tasks.spoken_list([c["name"] for c in waiting[:3]])
                said[-1:-1] = [f"{'One WhatsApp chat is' if len(waiting) == 1 else f'{len(waiting)} WhatsApp chats are'} "
                               f"waiting for your reply, from {names}."]
                self.owed.mark(waiting, now)
            said.append("I'm watching your screen today to help you. Say, stop watching, any time.")
        print(f"Welcome: {' '.join(said)}", flush=True)
        self.session = asyncio.ensure_future(self.converse(intro=said, show=shown))

    async def load(self):
        with socket.socket() as s:  # another copy, or the call window, would need a second copy of the voice
            s.settimeout(0.5)
            if s.connect_ex(("127.0.0.1", self.args.port)) == 0:
                raise RuntimeError("Call Caramel is already running in another window. "
                                   "Close that window, then start the overlay again.")
        import aiohttp
        from aiohttp import web

        import assistant
        import computer
        import tasks
        import web as net
        self.tasks, self.assistant, self.computer, self.net = tasks, assistant, computer, net
        assistant.raise_priority()
        self.apps, self.reminders, self.todo = tasks.Apps(), tasks.Reminders(), tasks.TodoList()
        self.memory = tasks.Memory()
        self.lessons = lessons.Lessons()
        import activity
        import meeting
        self.activity_mod, self.meeting = activity, meeting
        self.activity = activity.ActivityLog()
        import aboutme
        import later
        import watch
        import whatsapp
        self.aboutme, self.later, self.watch, self.whatsapp = aboutme, later, watch, whatsapp
        import agent
        self.agent_mod, self.ring = agent, None
        self.watching = watch.Settings()
        self.glimpses, self.saved, self.owed = watch.Glimpses(), later.Saved(), whatsapp.Replies()
        self.post("watching", self.watching.watching())
        import voicelog
        self.voicelog = voicelog.VoiceLog()
        self.post("keep_voice", self.watching["keep_voice"])
        self.words = tasks.Words()
        apps = self.loop.run_in_executor(None, self.apps.load)
        self.models = await self.loop.run_in_executor(None, assistant.Models, self.args.model)
        self.vad = assistant.SpeechDetector()
        self.http = aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver()),
                                          timeout=aiohttp.ClientTimeout(total=None, sock_read=120))
        # Opening apps, volume, reminders and tasks don't need the chat model, so it isn't loaded until you
        # chat, and Ollama gives its 2 GB of RAM back after 5 quiet minutes.
        self.models.keep_alive = "5m"
        self.app = assistant.make_app(self.models, self.args.port, self.args.podcast_model, preload=False)
        self.web = web.AppRunner(self.app)
        await self.web.setup()  # this also loads the local model
        await web.TCPSite(self.web, "127.0.0.1", self.args.port).start()
        from caramel import SAMPLE_RATE
        self.mic = Mic(self.loop, self.args.mic)
        self.player = Player(self.loop, SAMPLE_RATE)
        try:
            await apps
        except Exception as exc:
            print(f"Couldn't read the Start menu: {exc}", flush=True)
        self.ready = True
        self.set("sleeping")
        print("Ready. Double-tap Ctrl to talk.", flush=True)

    async def close(self):
        if self.session:
            self.session.cancel()
        if self.recorder:
            self.recorder.stop()  # what was heard stays in notes/, in the "(live)" file
        if self.ready:
            self.activity.flush()
            self.mic.stop()
            self.player.close()
            await self.http.close()
            await self.web.cleanup()  # gives the local model's memory back

    def on_call(self) -> bool:
        return bool(self.app and self.app["line"]["busy"])

    # Waking up ---------------------------------------------------------------------------------

    async def wake(self):
        if not self.ready:
            self.post("note", "Still waking up. It takes about half a minute after starting.")
            return
        if self.on_call():
            self.post("note", "You're on a call in the browser. I'll be back when it ends.")
            return
        old = self.session
        if old and not old.done():
            was_listening = self.state in ("listening", "hearing")
            await self.end_session()
            if was_listening:  # double-tapping again while I listen puts me back to sleep
                return
        self.session = asyncio.ensure_future(self.converse())

    async def typed(self, text: str):
        if not self.ready:
            self.post("note", "Still waking up. Try again in a few seconds.")
            return
        await self.end_session()
        self.session = asyncio.ensure_future(self.converse(typed=text))

    async def sleep(self):
        await self.end_session()

    async def end_session(self):
        if self.session and not self.session.done():
            self.session.cancel()
            await asyncio.gather(self.session, return_exceptions=True)

    # A conversation: listen, answer, and listen again for a moment ------------------------------

    async def converse(self, typed: str = None, intro=None, show: str = None):
        self.by_hand = bool(typed)
        try:
            if typed:
                self.post("heard", typed)
                await self.handle_turn(typed)
                return
            self.mic.start()
            self.player.feed(chime(self.player.rate))
            if intro:
                await self.speak(intro, show=show, fresh=show is not None)
            else:
                self.post("hello", EXAMPLES)
                self.mic.hold = True  # don't mistake the chime for your voice
                await asyncio.sleep(0.25)
                self.mic.drain()
                self.mic.hold = False
            follow, noises = bool(intro), 0
            while True:
                audio, text = await self.listen(12 if self.dictating or self.typing else
                                                LISTEN_AFTER if follow else LISTEN_FIRST)
                if audio is None:
                    break
                self.set("thinking")
                early = text is not None
                if not early:
                    text = await self.models.transcribe(audio, check=True)  # no hint words: on a noise, Whisper would say them
                sure = getattr(text, "sure", 0.0)
                print(f"Heard: {text!r} ({len(audio) / 16000:.1f}s{', early' if early else ''}, sure {sure:.2f})", flush=True)
                raw = text
                text, fixed = self.words.fix(text)  # your own names, spelled your way
                # Kept for tuning Maya's ears to your voice, also when they got stuck on it (-3)
                if self.watching["keep_voice"] and (re.search(r"\w", raw) or sure < -2):
                    took = "" if self.dictating or self.typing else self.tasks.understand(text)["do"]
                    self.loop.run_in_executor(None, self.voicelog.add, audio, raw, text, took)
                if fixed:
                    print(f"Fixed words: {fixed}", flush=True)
                if self.tasks.is_noise(text, len(audio) / 16000) and not self.answers(text):
                    text = ""
                elif sure < UNSURE and len(audio) / 16000 >= UNSURE_SECONDS and not (
                        self.typing and len(text.split()) <= 6 and STOP_TYPING.search(text.lower())):
                    print("Not acted on: too unsure of the words", flush=True)
                    self.post("note", "I couldn't make that out, so I left it. Say it again if it was for me.")
                    text = ""
                elif not self.by_hand and (again := await self.listen_again(audio, text)):
                    text = again
                if not re.search(r"\w", text):
                    noises += 1
                    if noises >= 2:
                        break
                    continue
                self.post("heard", text)
                if self.tasks.BYE.match(self.tasks.clean(text)) and not self.dictating and not self.typing:
                    self.post("reply", "Okay.", True)
                    break
                started = time.monotonic()
                await self.handle_turn(text)
                print(f"Handled in {time.monotonic() - started:.1f}s", flush=True)
                follow = True
                if self.stop_after:
                    break
            self.player.feed(chime(self.player.rate, up=False))
            await self.player.finish()
        except asyncio.CancelledError:
            self.player.stop()
            raise
        except Exception as exc:
            traceback.print_exc()
            self.post("reply", f"Something went wrong: {exc}", True)
        finally:
            if self.dictating and self.dictated:
                print(f"Saved {self.dictated} task(s) by dictation", flush=True)
            if not typed:  # typing tasks one message at a time keeps the list open
                self.dictating = False
            if self.typing and not typed:
                print(f"Voice typing ended", flush=True)
                self.typing = False
            self.stop_after = False
            self.mic.stop()
            self.player.close()
            self.set("sleeping")

    async def listen(self, timeout: float):
        """What you say next, as (audio, text). Writing it down starts during the pause at the end, so the words are
        usually ready when the pause is over; text is None if it couldn't start early. A whole command that
        needs no model ends the pause after 0.3 s instead of 0.7 s."""
        from assistant import MAX_TURN_FRAMES, PRE_ROLL, START_FRAMES
        self.mic.drain()
        self.vad.reset()
        self.set("listening")
        recent, turn, loud, quiet, voiced = deque(maxlen=PRE_ROLL), None, 0, 0, 0
        early, tries = None, 0  # the task writing down what you said so far, and how often it started
        checked = None  # the early answer already asked whether it's a quick command
        self.head, self.heading = None, None
        looks, look_at = (HEAD_TRIES if self.waiting() else 0), HEAD_FIRST
        quick_ok = not (self.dictating or self.typing or self.pending or self.wa_draft or self.wa_ask)
        give_up = time.monotonic() + timeout

        def ready():  # the early words, once they're written down
            if early and early.done() and not early.cancelled() and early.exception() is None:
                return early.result()
            return None

        while True:
            try:
                x = await asyncio.wait_for(self.mic.frames.get(), 1.0)
            except asyncio.TimeoutError:
                x = None
            if turn is None and time.monotonic() > give_up:
                return None, None
            if x is None or len(x) != 512:
                continue
            p = self.vad(x)
            if turn is None:
                recent.append(x)
                loud = loud + 1 if p > 0.5 else 0
                if loud >= START_FRAMES:
                    turn, voiced, quiet = list(recent), loud, 0
                    self.set("hearing")
                continue
            turn.append(x)
            voiced += p > 0.5
            quiet = quiet + 1 if p < 0.35 else 0
            if early and p > 0.5:  # you went on talking: the early words were only half of it
                early = None
            if looks < HEAD_TRIES and p > 0.5 and voiced >= HEAD_FIRST // 2 and len(turn) >= look_at + PRE_ROLL and \
                    (self.heading is None or self.heading.done()):
                if self.heading and not self.heading.result():
                    looks = HEAD_TRIES  # it isn't about opening an app, or that's done
                else:
                    looks, look_at = looks + 1, len(turn) - PRE_ROLL + HEAD_EVERY
                    self.heading = asyncio.ensure_future(self.head_start(np.concatenate(turn)))
            if quiet == EARLY_FRAMES and not early and tries < 2 and len(turn) <= EARLY_MAX \
                    and voiced >= VOICED_FRAMES:
                tries += 1
                early = asyncio.ensure_future(self.models.transcribe(np.concatenate(turn), check=True))
                early_at = time.monotonic()
                early.add_done_callback(lambda f, at=early_at: print(
                    f"Early words in {(time.monotonic() - at) * 1000:.0f} ms", flush=True))
            if quiet >= QUICK_FRAMES and quick_ok and early is not checked and (text := ready()) is not None:
                checked = early  # look at each early answer once
                if self.quick(text):
                    print(f"Quick command after {quiet * 32} ms of quiet", flush=True)
                    return np.concatenate(turn), text
            if quiet >= END_FRAMES or len(turn) >= MAX_TURN_FRAMES:
                if voiced >= VOICED_FRAMES:
                    if early and quiet >= END_FRAMES:
                        try:
                            await asyncio.wait_for(asyncio.shield(early), 2)
                        except Exception:
                            pass
                    return np.concatenate(turn), (ready() if quiet >= END_FRAMES else None)
                turn, loud, early, tries = None, 0, None, 0  # just a noise: keep listening
                recent.clear()
                self.set("listening")

    def doubtful(self, text: str) -> bool:
        """Do these words make no sense as they are: an app that isn't there, weather "in that way"?"""
        tasks = self.tasks
        for part in tasks.steps(text) or [text]:
            i = tasks.understand(part)
            name = i.get("name") or ""
            if i["do"] in ("open", "close", "switch") and name and not i.get("this") and not self.apps.find(name) and \
                    not tasks.find_windows(name, self.apps)[0]:
                return True
            if i["do"] == "chat" and self.apps.heard_in(part):
                return True
        return False

    async def listen_again(self, audio, text: str) -> str:
        """Words that make no sense get a second listen, with the names of apps and your own words as a hint.
        Whisper does it, as Nano takes no hint; the first time, it only starts loading. Not always: with a hint,
        Whisper hears words from it in silence. "" keeps the first words."""
        if self.waiting() or not re.search(r"\w", text) or len(audio) > 16000 * 12:
            return ""
        try:
            if not await self.loop.run_in_executor(None, self.doubtful, text):
                return ""
            hint = ", ".join([HINTS] + self.words.all()[:12]) + "."
            new = self.words.fix(await self.models.transcribe(audio, hint))[0]
            if not new:
                return ""
            plain = [re.sub(r"\b(?:open|close|the|so|and)\b|[^a-z0-9]", "", x.lower()) for x in (text, new)]
            alike = max(difflib.SequenceMatcher(None, *x).ratio() for x in (plain, [self.tasks.sound_bones(p) for p in plain]))
            good = plain[0] != plain[1] and alike >= 0.55 and self.tasks.understand(new)["do"] != "chat" and \
                not await self.loop.run_in_executor(None, self.doubtful, new)
            print(f"Listened again: {new!r} ({'used' if good else 'not used'}, {alike:.2f} alike)", flush=True)
            return new if good else ""
        except Exception as exc:
            print(f"Listen again: {exc!r}", flush=True)
            return ""

    async def head_start(self, audio) -> bool:
        """You're still talking. If it starts with "open <app> and", open it now. True: worth looking again."""
        try:
            t = self.tasks.clean(self.words.fix(await self.models.transcribe(audio))[0])
            if not (m := HEAD_START.match(t)):
                return bool(HEAD_MAYBE.match(t))
            said = m[1].strip()
            if any(i["heard"].startswith(("open", "launch")) for i in self.lessons.items):
                return False  # you taught her something about opening: the whole sentence decides
            found = await self.loop.run_in_executor(None, self.apps.find, said)
            if not found or found[0] not in ("app", "command") or not self.tasks.sure_app(said, found):
                return False
            kind, name, target = found
            before = self.computer.foreground() or self.target
            head = {"at": time.time(), "name": name, "target": target, "before": before,
                    "was": self.computer.title(before) if before else ""}
            await self.loop.run_in_executor(None, self.tasks.Apps.launch, kind, target)
            self.head = head
            print(f"Head start: opened {name} while you were talking ({t!r})", flush=True)
            self.post("note", f"Opening {name}\u2026")
        except Exception as exc:
            print(f"Head start: {exc!r}", flush=True)
        return False

    def quick(self, text: str) -> bool:
        """Is this a whole command Maya can do at once, without a model? Then there's no point waiting."""
        t = self.tasks.clean(self.words.fix(text)[0])
        if not t or len(t.split()) > 6 or UNFINISHED.search(t) or t in PHANTOMS:
            return False
        try:
            return self.tasks.understand(t).get("do") in QUICK
        except Exception:
            return False

    async def speak(self, sentences, show: str = None, fresh: bool = True):
        """Say sentences out loud as they come. While Maya talks the mic is ignored, so it doesn't hear itself."""
        if isinstance(sentences, str):
            sentences = [sentences]
        self.mic.hold = True
        said = []
        try:
            async for s in self._each(sentences):
                text = self.assistant.speakable(say_right(s))
                if not re.search(r"\w", text):
                    continue
                said.append(s.strip())
                self.replies.append(s.strip())
                self.post("reply", show or " ".join(said), fresh and len(said) == 1)
                async for pcm in self.models.speak(text, VOICE, TONE):
                    if self.state != "speaking":
                        self.set("speaking")
                    self.player.feed(np.frombuffer(pcm, "<i2").astype(np.float32) / 32768)
            await self.player.finish()
            await asyncio.sleep(0.25)  # let the room go quiet before listening again
        finally:
            self.mic.drain()
            self.mic.hold = False
        return " ".join(said)

    @staticmethod
    async def _each(sentences):
        if hasattr(sentences, "__aiter__"):
            async for s in sentences:
                yield s
        else:
            for s in sentences:
                yield s

    # Understanding a request ----------------------------------------------------------------

    async def handle_turn(self, text: str):
        """Handle what you said, and keep it with Maya's reply: follow-ups like "add it to my tasks" need them."""
        self.replies, self.outcome, self.guessed, self.lesson, self.maybe = [], "", "", None, ""
        said, before, fixed = text, self.last, None
        if self.heading and not self.heading.done():  # don't open the same app twice
            await asyncio.wait([self.heading], timeout=3)
        try:
            if not self.waiting():
                fixed = await self.correction(text)
                if fixed == "":
                    return  # it was about the last request, and that's dealt with
                if fixed is None:
                    means, self.lesson = self.lessons.apply(text)
                    if self.lesson:
                        print(f"Lesson: {self.lesson['heard']!r} means {means or 'just talk'!r}", flush=True)
                        if not means:
                            return self.post("reply", "Okay, that wasn't for me.", True)
                text = fixed or means or text
                if text != said:
                    self.post("heard", text)
            await self.handle(text)
        finally:
            if self.head:
                print(f"Head start: {self.head['name']} wasn't in the whole sentence", flush=True)
            self.head = None
            if fixed != "":
                do = lessons.do_of(text)
                self.last = {"at": time.time(), "said": said, "do": do, "guessed": self.guessed, "lesson": self.lesson,
                             "failed": self.outcome == "failed"}
                if fixed is None and not self.lesson:
                    self.learn_from_repeat(before, self.last, text)
            if time.time() - self.turned_at > 300:
                self.turns = []  # five quiet minutes: "it" can't mean anything from back then
            self.turns = self.turns[-2:] + [(text, " ".join(self.replies))]
            self.turned_at = time.time()

    # Learning from corrections (lessons.py) ------------------------------------------------------

    def waiting(self) -> bool:
        """Is Maya waiting for an answer, or writing down what you say? Then a "no" isn't a correction."""
        now = time.time()
        return bool(self.dictating or self.typing or self.pending or any(
            x and now - x[0] < s for x, s in ((self.check_reminder, 120), (self.wa_draft, 180), (self.wa_ask, 90),
                                              (self.agent_hold, 90), (self.to_click, 60), (self.meant, 60), (self.city_ask, 60))))

    def answers(self, text: str) -> bool:
        """Is this short "okay" or "thank you", which is often only noise, the answer to what she just asked?"""
        if self.dictating or self.typing or not self.waiting():
            return False
        said = self.tasks.clean(text)
        return said == "okay" or bool(self.wa_ask and self.wa_ask[1]["name"] and
                                      said in ("thank you", "thanks", "thank you very much", "i'm sorry"))

    async def correction(self, text: str):
        """If this corrects the last request: the request you meant, or "" once it's dealt with. None if it isn't one."""
        fix, book = lessons.read(text), self.lessons
        prev = self.last if self.last and time.time() - self.last["at"] < 90 else None
        ask, self.teach_ask = self.teach_ask, None
        if ask and time.time() - ask[0] < 60:  # the answer to "what should I have done?"
            t = self.tasks.clean(text)
            if (fix and fix["kind"] == "talk") or re.match(r"(?:nothing|no(?:thing)?|leave it|forget it)$", t):
                return await self.just_talk(ask[1])
            answer = fix if fix and fix["kind"] == "fix" else {"to": t}
            if new := lessons.corrected(ask[1]["said"], answer):
                self.learn(ask[1], new)
                return new
        if not fix:
            return None
        if fix["kind"] == "list":
            items = [i for i in book.items if i["sure"]]
            if not items:
                await self.speak("Nothing yet. When I get something wrong, say, no, I meant, and then what you wanted.")
            else:
                n = "one thing" if len(items) == 1 else f"{len(items)} things"
                await self.speak(f"You've taught me {n}. The latest is on the screen.", show="\n".join(
                    f"\u2022 \u201c{i['heard']}\u201d \u2192 {i['means'] or 'not for me'}" for i in items[:-9:-1]))
            return ""
        if fix["kind"] == "forget":
            gone = book.forget(fix["all"])
            await self.speak("There was nothing to forget." if not gone else "Okay, I forgot everything you taught me."
                             if fix["all"] else f"Okay, I forgot what {gone[0]['heard']} means.")
            return ""
        if fix["kind"] == "teach":
            when, do = fix["when"], fix["do"]
            if not when or not do or (lessons.do_of(do) == "chat"):
                await self.speak("I can only learn things I know how to do. Say, when I say work mode, open notepad.")
            elif book.learn(when, do, "taught", True):
                print(f"Taught: {when!r} means {do!r}", flush=True)
                self.post("mood", "happy")
                await self.speak(f"Got it. When you say {when}, I'll do that.", show=f"\u201c{when}\u201d \u2192 {do}")
            else:
                await self.speak("I already do that.")
            return ""
        if not prev:
            return None
        if fix["kind"] == "talk":
            return await self.just_talk(prev)
        if fix["kind"] == "wrong":
            self.teach_ask = (time.time(), prev)
            await self.speak("Sorry about that. What should I have done?")
            return ""
        if new := lessons.corrected(prev["said"], fix):
            self.learn(prev, new, explicit=fix["meant"])
            return new
        return None

    async def just_talk(self, prev: dict) -> str:
        self.learn(prev, "")
        await self.speak("Okay, sorry. I'll leave it.")
        return ""

    def learn(self, prev: dict, means: str, explicit: bool = True):
        """Keep a correction. What the rules understood well isn't replaced the first time: maybe you changed your mind."""
        if prev["lesson"]:
            self.lessons.drop(prev["lesson"])  # she did what a lesson said, and that was wrong
        clear = prev["do"] != "chat" and not prev["guessed"] and not prev["failed"] and not prev["lesson"]
        if clear and (not means or lessons.alike(prev["said"], means) < 0.5 or
                      lessons.digits(prev["said"]) != lessons.digits(means)):
            return
        if item := self.lessons.learn(prev["said"], means, "fixed" if means else "talk",
                                      sure=not clear and (explicit or lessons.alike(prev["said"], means) >= 0.5)):
            print(f"Learned: {item['heard']!r} means {means or 'just talk'!r}{'' if item['sure'] else ' (if it happens again)'}",
                  flush=True)
            if item["sure"] and means:
                self.post("note", f"Learned: \u201c{item['heard']}\u201d means \u201c{means}\u201d.")

    def learn_from_repeat(self, before: dict, now: dict, text: str):
        """You said it, nothing happened, you said it another way and it worked: the first way probably meant the same.
        Only a guess, so it counts once it has happened twice."""
        if not before or now["at"] - before["at"] > 45 or now["failed"] or (now["do"] == "chat" and not now["guessed"]):
            return
        missed = before["failed"] or (before["do"] == "chat" and not before["guessed"])
        means = now["guessed"] or text
        if missed and 0.6 <= lessons.alike(lessons.key(before["said"]), lessons.key(text)) < 1 and \
                lessons.do_of(means) not in lessons.EXACT:
            if item := self.lessons.learn(before["said"], means, "repeat", sure=False):
                print(f"Learned: {item['heard']!r} may mean {means!r} ({item['count']}x)", flush=True)

    async def rewrite(self, text: str) -> str:
        """The follow-up as a request that makes sense on its own, or "" if the model couldn't, or made things up."""
        started = time.time()
        try:
            out = "".join([p async for p in self.models.think(self.http, followup.build(self.turns, text), limit=100,
                                                              fmt="json", temperature=0)])
        except Exception as exc:
            print(f"Rewrite failed: {exc!r}", flush=True)
            return ""
        raw = followup.parse(out)
        new = followup.check(raw, self.turns, text)
        print(f"Rewrite: {text!r} -> {raw!r}{'' if new or not raw else ' (rejected: new words)'} "
              f"({time.time() - started:.1f}s)", flush=True)
        return new

    async def handle(self, text: str):
        tasks, t = self.tasks, self.tasks.clean(text)
        busy = self.dictating or self.typing or self.pending or (self.fired and time.time() - self.fired_at < 900)
        if self.found and time.time() - self.found_at < 180 and not busy and (pick := tasks.pick_file(t)):
            return await self.open_found(*pick)
        if self.offer and time.time() - self.offer[0] < 900 and not busy and re.match(
                r"(?:yes|yeah|yep|sure|ok(?:ay)?|please|go ahead|do it|remind me|set it|set the reminder)\b", t) and \
                not re.search(r"\b(?:no|don't|do not|not)\b", t):
            plan, self.offer = self.offer[1], None
            return await self.confirm(plan)
        if self.seen_hits and time.time() - self.seen_at < 300 and not busy and (m := re.fullmatch(
                r"(?:open|show|bring up|go to) (?:it|that|that one|this one|the (\w+)(?: one)?)(?: please)?", t)):
            return await self.open_seen(m[1] or "first")
        if self.city_ask:
            (when, asked), self.city_ask = self.city_ask, None
            city = re.sub(r"^(?:(?:in|for|it's|its|i said|i meant|the city is|weather in)\s+)+", "", t).strip(" .!?")
            if time.time() - when < 60 and not busy and re.fullmatch(r"[a-z][a-z' -]{2,30}", city) and \
                    len(city.split()) <= 3 and tasks.understand(text)["do"] in ("chat", "weather") and \
                    not re.match(r"(?:no|nothing|never|leave|forget|cancel|stop)\b", city):
                return await self.weather({**asked, "place": city.title()})
        if self.wa_draft and time.time() - self.wa_draft[0] < 180 and not busy:
            when, name, draft = self.wa_draft
            new = tasks.understand(text)
            if new["do"] == "wa_send" and not new["text"] and (new.get("typed") or new["name"] in tasks.THEM) and \
                    re.search(r"\bsend\b", t) and not re.search(r"\b(?:no|don't|do not|not|wait|stop|but)\b", t):
                self.wa_draft = None  # "yes, message him and send", "please check and send it"
                return await self.wa_send_now(name, draft)
            if new["do"] == "wa_send" and not new.get("typed"):
                self.wa_draft = None  # another message, not an answer about this one
                if new["name"] in tasks.THEM and new["name"] != "here":
                    new["name"] = name  # "message him that..." right after a message to Sam
                return await self.wa_send(new)
            if len(t.split()) <= 8 and (SEND_NOW.fullmatch(t) or re.match(  # "send Sam a file" isn't a yes
                    r"(?:yes|yeah|yep|sure|ok(?:ay)?|go ahead|do it|please)\b", t)) and \
                    not re.search(r"\b(?:no|don't|do not|not|wait|stop|but|change|instead|actually|first)\b", t):
                self.wa_draft = None
                return await self.wa_send_now(name, draft)
            if re.match(r"(?:no|nope|don't|do not|cancel|stop|wait|never ?mind|leave it|delete it)\b", t):
                self.wa_draft = None
                if self.wa_yours:  # you wrote it yourself: it's not hers to delete
                    return await self.speak("Okay, I didn't send it. It's still in the message box.")
                return await self.wa_discard(name)
        if self.wa_ask and time.time() - self.wa_ask[0] < 90 and not busy and \
                (new := tasks.understand(text))["do"] == "wa_send" and not new.get("typed"):
            plan, self.wa_ask = self.wa_ask[1], None  # "message Sam that I'm late", said as the answer
            if plan["name"] and (not new["name"] or new["name"] in tasks.THEM):
                new["name"] = plan["name"]
            return await self.wa_send({**new, "text": new["text"] or plan["text"], "tries": plan.get("tries", 0)})
        if self.wa_ask and not self.wa_ask[1]["name"] and (len(t.split()) > 5 or tasks.understand(text)["do"] != "chat"):
            self.wa_ask = None  # that's not a name
        if self.wa_ask and time.time() - self.wa_ask[0] < 90 and not busy and \
                not re.match(r"(?:no|cancel|stop|never ?mind|leave it)\b", t):
            plan, self.wa_ask = dict(self.wa_ask[1]), None
            if not plan["name"]:
                plan["name"] = tasks.spoken_name(text)
            else:
                plan["text"] = tasks.say_time(re.sub(r"^(?:say(?: to (?:him|her|them))?|tell (?:him|her|them)|write|that)\s+"
                                                     r"(?:(?:that|like)\s+)?", "", text.strip(), flags=re.I).rstrip("."))
            return await self.wa_send(plan)
        if self.check_reminder and time.time() - self.check_reminder[0] < 120:
            plan, self.check_reminder = self.check_reminder[1], None
            due, _ = tasks.when(tasks.digits(t), datetime.now())
            if due and not re.match(r"(?:yes|yeah|yep|sure|ok(?:ay)?|right|correct)\b", t):
                plan["due"] = due  # "no, at 7", "make it Wednesday at 10:30"
                return await self.confirm(plan)
            if re.match(r"(?:yes|yeah|yep|sure|ok(?:ay)?|right|correct|that's right|exactly|perfect|set it|do it|please)\b",
                        t) and not re.search(r"\b(?:no|don't|do not|not|wrong|wait)\b", t):
                return await self.confirm(plan)
            if re.match(r"(?:no|nope|wrong|not|don't|do not|cancel|wait|never ?mind)\b", t):
                self.pending = plan  # keep what it's about, ask again for when
                return await self.speak("Okay. When should it be? Say the day and the time.")
        if self.agent_hold and time.time() - self.agent_hold[0] < 90 and not busy:
            held, self.agent_hold = self.agent_hold, None
            if re.match(r"(?:yes|yeah|yep|sure|ok(?:ay)?|go ahead|do it|send it|please|continue|carry on)\b", t) and \
                    not re.search(r"\b(?:no|don't|do not|not|wait|stop)\b", t):
                return await self.agent({"goal": held[1]}, held[2], approved=held[3])
            if re.match(r"(?:no|nope|don't|do not|cancel|stop|wait|never ?mind|leave it)\b", t):
                return await self.speak("Okay, I stopped there. The rest is yours.")
        if self.meant:
            (when, line, said), self.meant = self.meant, None
            if time.time() - when < 60 and not busy:
                if re.match(r"(?:yes|yeah|yep|sure|ok(?:ay)?|right|correct|exactly|do it|please|go ahead)\b", t) and \
                        not re.search(r"\b(?:no|don't|do not|not|wait|stop)\b", t):
                    if lessons.do_of(line) not in lessons.EXACT:  # one message isn't a habit
                        self.lessons.learn(said, line, "fixed", True)
                        print(f"Learned: {said!r} means {line!r}", flush=True)
                    self.guessed = line
                    return await self.handle_one(line, routed=True)
                if re.fullmatch(r"(?:no|nope|nah|wrong|not that)", t):
                    self.teach_ask = (time.time(), {"at": time.time(), "said": said, "do": "chat", "guessed": "",
                                                    "failed": True, "lesson": None})
                    return await self.speak("Okay. What should I do instead?")
                if (fix := lessons.read(text)) and fix["kind"] == "fix" and (new := lessons.corrected(said, fix)):
                    self.lessons.learn(said, new, "fixed", True)  # "no, open the calculator"
                    text, t = new, tasks.clean(new)
        if self.to_click and time.time() - self.to_click[0] < 60 and not busy:
            when, hwnd, x, y, name = self.to_click
            self.to_click = None
            if re.match(r"(?:yes|yeah|yep|sure|ok(?:ay)?|go ahead|do it|click it|please)\b", t) and \
                    not re.search(r"\b(?:no|don't|do not|not|wait|stop)\b", t):
                return await self.click_there(hwnd, x, y, name)
            if re.match(r"(?:no|nope|don't|do not|cancel|stop|wait|never ?mind)\b", t):
                return await self.speak("Okay, I won't click it.")
        if not busy and self.offered[1] and time.time() - self.offered[0] < 300 and re.match(
                r"(?:yes|yeah|yep|sure|ok(?:ay)?|please|go ahead|do it|add (?:them|those|these|it|all)|put them)\b", t) \
                and not re.search(r"\b(?:no|don't|do not|not)\b", t):
            return await self.add_offered()
        if not busy and self.turns and time.time() - self.turned_at < 300 and \
                followup.needs_rewrite(t, (before := tasks.understand(text)), self.turns) and \
                (new := await self.rewrite(text)) and tasks.clean(new) != t and \
                followup.same_kind(before["do"], tasks.understand(new)["do"]):
            text, t = new, tasks.clean(new)  # "add it to my tasks" -> "add call the bank to my tasks"
            self.post("heard", text)
        if not busy and re.search(r"\btyping\b", t) and (
                into := await self.loop.run_in_executor(None, tasks.typing_in, text, self.apps)):
            app, words = into
            there = await self.loop.run_in_executor(None, tasks.find_windows, app, self.apps)
            return await self.run_steps([f"{'switch to' if there[0] else 'open'} {app}",
                                         f"type {words}" if words else "start typing"])
        if not busy and (photo := tasks.photo_request(t)) and await self.wa_photo(photo):
            return
        if not busy and tasks.understand(text)["do"] not in self.WHOLE and (parts := tasks.steps(text)):
            return await self.run_steps(parts)
        return await self.handle_one(text)

    async def handle_one(self, text: str, routed: bool = False):
        tasks, now = self.tasks, datetime.now()
        t = tasks.clean(text)
        if self.fired and time.time() - self.fired_at < 900:  # answering a reminder that just went off
            asked = tasks.understand(text)["do"]
            if tasks.SNOOZE.search(t) or (asked == "chat" and tasks.when(tasks.digits(t), now)[0]):
                return await self.snooze(text)  # "snooze", or just "five minutes"
            if tasks.DONE.match(t):
                return await self.dismiss(say=True)
        if self.dictating:
            return await self.take_down(text)
        if self.typing:
            return await self.type_along(text)
        if self.pending:  # "When should I remind you?"
            due, _ = tasks.when(tasks.digits(t), now)
            plan, self.pending = self.pending, None
            if due:
                plan["due"], plan["_checked"] = due, True  # you just said the time: no need to read it back
                return await self.confirm(plan)
            asked = plan.get("_asked", 0)
            if asked < 2 and len(t.split()) <= 6 and tasks.understand(text)["do"] == "chat":
                plan["_asked"] = asked + 1  # "so add it, um": not an answer, and not a new request either
                self.pending = plan
                return await self.speak("Sorry, what time? Say something like, at 8 in the morning.")
        intent = tasks.understand(text)
        if intent["do"] == "chat" and self.last_todo_add and time.time() - self.last_todo_add < 180 and \
                re.match(r"(?:and |so |okay |also )*(?:the )?(?:(?:second|third|fourth|fifth|next|last) (?:one|task|thing)|"
                         r"another(?: one| task)?|one more(?: task| thing)?)\b", t) and (item := tasks.clean_task(t, text)):
            intent = {"do": "todo_add", "items": [item]}  # "and second one is to prepare for the interviews"
        print(f"Understood: {intent['do']}" + (f" {intent.get('name') or intent.get('query') or intent.get('goal') or ''}"
                                               if intent["do"] != "chat" else ""), flush=True)
        if intent["do"] == "open":
            found = await self.loop.run_in_executor(None, self.apps.find, intent["name"])
            if found:
                kind, name, target = found
                head, self.head = self.head, None
                if head and head["target"] == target:  # it's opening already
                    there = await self.opened(kind, name, head["before"], head["was"], 10 if self.in_steps else 4)
                    print(f"Check: {name} {'is open' if there else 'has not shown up yet'} "
                          f"({time.time() - head['at']:.1f}s after the head start)", flush=True)
                    if there:
                        return await self.done(f"Opened {name}")
                before = self.computer.foreground() or self.target
                was = self.computer.title(before) if before else ""
                await self.loop.run_in_executor(None, tasks.Apps.launch, kind, target)
                print(f"Opened {kind} {name} ({target})", flush=True)
                self.post("mood", "happy")
                check = asyncio.ensure_future(self.opened(kind, name, before, was, 10 if self.in_steps else 4))
                try:
                    await self.speak("I'm opening Gmail. I can't check your mail by myself yet, so once it's up, say, "
                                     "what's on my screen." if intent.get("mail") else
                                     f"Sure, I'm opening {name} now.")  # short lines make the voice stumble
                    there = await check
                finally:
                    check.cancel()
                print(f"Check: {name} {'is open' if there else 'has not shown up yet'}", flush=True)
                if not there and kind != "site":
                    if self.in_steps:
                        self.outcome = "failed"
                        return await self.speak(f"{name} didn't open.")
                    self.late = asyncio.ensure_future(self.still_opening(kind, name, before, was))
                return
            if chat := await self.chat_called(intent["name"]):
                return await self.open_chat(*chat)
            if not routed and (steps := tasks.open_and_type(text)) and \
                    await self.loop.run_in_executor(None, self.apps.find, tasks.understand(steps[0]).get("name", "")):
                return await self.run_steps(steps)
            if not routed and len(intent["name"].split()) > 1:  # "open notepad and write hello": several steps
                commands = await self.route(text)
                if commands and commands != [text]:
                    self.guessed = " and then ".join(commands)
                    return await (self.run_steps(commands) if len(commands) > 1 else
                                  self.handle_one(commands[0], routed=True))
            if intent["sure"]:  # no app by that name: maybe a file, by its name
                words = [w for w in re.findall(r"[a-z0-9]+", intent["name"]) if w not in tasks.FILE_STOP]
                found = await self.loop.run_in_executor(None, lambda: tasks.search_files(words, contents=False)) \
                    if 0 < len(words) <= 3 else []
                if found:
                    mine = "my " if re.search(r"\bmy\b", t) else ""
                    return await self.files({"label": mine + intent["name"], "open": True}, found)
                self.outcome = "failed"
                return await self.speak(f"I couldn't find {intent['name']} on this computer.")
        elif intent["do"] == "remind":
            recent = self.last_reminder if self.last_reminder and time.time() - self.last_reminder[0] < 180 else None
            plan = tasks.plan_reminder(intent.get("text") or text, now, recent[1] if recent and re.match(r"(?:and |so )?also\b|and\b",
                                                                                  t) else None)
            plan["task"] = re.sub(r",?\s*(?:so (?:that )?)?when (?:you|i) (?:open|start|turn on) (?:your|my) "
                                  r"(?:laptop|computer|pc)\b.*$", "", plan["task"]).strip(" ,.")
            if re.fullmatch(r"(?:(?:add|put|set|keep|save) )?(?:it|that|this|them|these)(?: (?:in|to|as|into) "
                            r"(?:the |your |a )?(?:reminders?|alarms?))?(?: .{0,40})?", plan["task"]) or \
                    re.fullmatch(r"(?:add|put|set|keep|save) (?:it|that|this|them|these)\b.*", plan["task"]):
                fresh = [i["text"] for i in self.todo.open_items()
                         if now - datetime.fromisoformat(i["added"]) < timedelta(minutes=15)]
                if fresh:  # "add it in reminders": the tasks you just told me
                    plan["task"], plan["link"] = tasks.spoken_list(fresh[-3:]), "about"
            if plan["due"] is None:
                self.pending = plan
                return await self.speak("When should I remind you?")
            return await self.confirm(plan)
        elif intent["do"] == "list":
            return await self.list_reminders()
        elif intent["do"] == "todo_dictate":
            self.dictating, self.dictated = True, 0
            n = len(self.todo.open_items())
            already = f" You already have {n} on the list." if n else ""
            return await self.speak(f"Sure, go ahead and tell me your tasks.{already} Say that's all when you're done.")
        elif intent["do"] == "todo_add":
            self.last_todo_add = time.time()
            new = self.todo.add(intent["items"], now)
            self.post("todo", len(self.todo.open_items()))
            if not new:
                return await self.speak(f"{intent['items'][0][:1].upper()}{intent['items'][0][1:]} is already on your list.")
            if len(new) > 1:
                return await self.speak(f"Okay, I added {len(new)} tasks: {tasks.spoken_list([i['text'] for i in new])}.",
                                        show="Added:\n" + "\n".join(f"\u2022 {i['text']}" for i in new))
            return await self.speak(f"Okay, I added {new[0]['text']} to your tasks.")
        elif intent["do"] == "todo_list":
            return await self.read_todo()
        elif intent["do"] == "todo_clear":
            n = len(self.todo.open_items())
            self.todo.remove([i["id"] for i in self.todo.open_items()])
            return await self.speak(f"Okay, I cleared all {n} tasks from your list." if n else "Your task list is already empty.")
        elif intent["do"] == "todo_done":
            item = self.todo.pick(intent["text"]) if intent["text"] else None
            if item:
                self.todo.remove([item["id"]])
                self.post("mood", "happy")
                left = len(self.todo.open_items())
                rest = "That was the last one, your list is empty!" if not left else \
                    (f"There is one task left on your list." if left == 1 else
                     f"There are {num2words(left)} tasks left on your list.")
                return await self.speak([f"Nice work! I crossed off {item['text']}.", rest])
            if re.search(r"\b" + tasks.LIST + r"\b", t):
                return await self.speak("I couldn't find that one on your list. Say, what are my tasks, to hear them.")
        elif intent["do"] == "close":
            return await self.close_app(intent)
        elif intent["do"] == "clear_text":
            return await self.clear_text(intent["name"])
        elif intent["do"] == "volume":
            return await self.volume(intent)
        elif intent["do"] == "cancel":
            return await self.cancel(text)
        elif intent["do"] in ("keys", "media", "window", "switch", "web", "find", "type", "type_mode", "click"):
            return await self.act(intent)
        elif intent["do"] == "compose":
            if intent["app"]:
                return await self.run_steps([f"open {intent['app']}", f"type {intent['what']}"])
            return await self.compose(intent["what"], into_window=routed or intent["typed"])
        elif intent["do"] == "screen" and intent["how"] == "ask" and intent["source"] == "auto" and \
                self.web_follow_up(t) and not re.search(r"\b(?:screen|page|window|selected|selection|error|email|"
                                                        r"document|article|code|message)\b", t):
            return await self.web_answer(text, text)  # "which airline is that?" after a flight answer
        elif intent["do"] == "screen":
            return await self.screen(intent)
        elif intent["do"] == "look":
            return await self.look(intent)
        elif intent["do"] == "file":
            return await self.files(intent)
        elif intent["do"] in ("remember", "forget", "recall"):
            return await self.remember(intent)
        elif intent["do"] == "weather":
            return await self.weather(intent)
        elif intent["do"] == "web_answer":
            return await self.web_answer(intent["query"], intent["request"])
        elif intent["do"] in ("notes_start", "notes_stop", "notes_read"):
            return await getattr(self, intent["do"])(intent)
        elif intent["do"] in ("save_later", "saved_list", "saved_open", "saved_remove", "watch", "whatsapp",
                              "whatsapp_chat", "recall_seen", "recall_at", "about_me", "agent", "youtube",
                              "voice_log", "wa_send"):
            return await getattr(self, {"whatsapp": "whatsapp_check", "watch": "watch_mode"}.get(intent["do"], intent["do"]))(intent)
        elif intent["do"] == "activity":
            said, shown = self.activity_mod.report(self.activity, intent["day"], intent["what"], intent["week"])
            return await self.speak(said, show=shown)
        elif intent["do"].startswith("words_"):
            return await self.my_words(intent)
        elif intent["do"] == "chat" and re.fullmatch(r"(?:and |then |now |okay |ok )*(?:same|sent|sand|sen)(?: it)?", t) and \
                self.whatsapp.in_front():
            return await self.wa_send({"do": "wa_send", "name": "", "text": "", "typed": True})  # "and send", misheard
        elif intent["do"] == "chat" and re.fullmatch(
                r"(?:please |okay |ok |just )*(?:stop|pause)(?: (?:it|that|this|playing))?(?: now| please)*", t):
            if time.time() - max(self.played, self.yt_last[0] if self.yt_last else 0) < 1800:
                return await self.act({"do": "media", "key": "play_pause", "label": "Play / pause"})
            return await self.speak("Okay.")
        elif intent["do"] == "chat" and self.web_follow_up(t):
            return await self.web_answer(text, text)
        elif intent["do"] == "chat" and not routed and len(t.split()) <= 25:
            commands = await self.route(text)
            self.guessed = " and then ".join(commands)
            if not commands and self.maybe:
                line, self.maybe = self.maybe, ""
                self.meant = (time.time(), line, text)
                return await self.speak(f"Did you mean, {line}?")
            if len(commands) > 1:
                return await self.run_steps(commands)
            if commands:
                return await self.handle_one(commands[0], routed=True)
        await self.chat(text)

    async def take_down(self, text: str):
        """While you list your tasks: each thing you say is saved at once, until you say that's all."""
        tasks = self.tasks
        if tasks.FINISHED_DICTATING.match(tasks.clean(text)):
            self.dictating, self.stop_after = False, True
            n, total = self.dictated, len(self.todo.open_items())
            if not n:
                return await self.speak("Okay, no new tasks.")
            saved = "one task" if n == 1 else f"{n} tasks"
            return await self.speak([f"Got it, I saved {saved}.",
                                     f"I'll remind you of {'it' if total == 1 else f'all {total}'} when you're back. "
                                     "Have a good rest!"])
        items = tasks.split_tasks(text)
        if not items:
            return await self.speak("Sorry, I didn't catch a task there. What else?")
        new = self.todo.add(items, datetime.now())
        self.dictated += len(new)
        self.post("todo", len(self.todo.open_items()))
        print(f"Task(s) added: {items}", flush=True)
        self.post("mood", "happy")
        got = f"Got it, {tasks.spoken_list(items)}." if len(items) <= 2 else f"Got it, {len(items)} tasks."
        await self.speak(got + " What else?", show="Saved:\n" + "\n".join(f"\u2022 {i}" for i in items) +
                         "\n\nSay \u201cthat's all\u201d when you're done.")

    async def read_todo(self):
        items = self.todo.open_items()
        if not items:
            return await self.speak("Your task list is empty. Say, note down my tasks, to add some.")
        names = [i["text"] for i in items]
        count = "one task" if len(items) == 1 else f"{len(items)} tasks"
        more = [f"And {len(items) - 6} more on the screen."] if len(items) > 6 else []
        self.told = (time.time(), [i["id"] for i in items])
        await self.speak([f"You have {count}: {self.tasks.spoken_list(names[:6])}."] + more,
                         show="\n".join(f"\u2022 {n[:1].upper()}{n[1:]}" for n in names[:12]))

    async def close_app(self, intent: dict):
        tasks = self.tasks
        if intent["this"]:
            import win32gui
            import win32process
            h = win32gui.GetForegroundWindow()
            mine = h and win32process.GetWindowThreadProcessId(h)[1] == os.getpid()
            name = "" if mine else await self.loop.run_in_executor(None, tasks.window_name, h)
            if not name:
                return await self.speak("Click the window you want to close first, then double-tap Control "
                                        "and say, close this window.")
            hits = [h]
        else:
            hits, name = await self.loop.run_in_executor(None, tasks.find_windows, intent["name"], self.apps)
            if not hits:  # maybe a website in a browser tab: "close YouTube"
                try:
                    tab = await asyncio.wait_for(self.on_ui(tasks.close_tab, intent["name"]), 10)
                except Exception as exc:
                    print(f"Close tab failed: {exc!r}", flush=True)
                    tab = ""
                if tab:
                    print(f"Closed tab {tab!r}", flush=True)
                    self.post("mood", "happy")
                    return await self.speak(f"Sure, I closed the {name} tab.")
                self.outcome = "failed"
                if near := await self.loop.run_in_executor(None, tasks.near_window, intent["name"]):
                    self.meant = (time.time(), f"close {near}", f"close {intent['name']}")
                    return await self.speak(f"I don't see {name} open. Did you mean, close {near}?")
                return await self.speak(f"I don't see {name} open right now.")
        await self.loop.run_in_executor(None, tasks.close_windows, hits)
        print(f"Closed {len(hits)} window(s) of {name}", flush=True)
        self.post("mood", "happy")
        many = f"all {len(hits)} {name} windows" if len(hits) > 1 else name
        await self.speak(f"Sure, I'm closing {many} now.")
        import win32gui
        end = time.monotonic() + 2.5
        while (left := [h for h in hits if win32gui.IsWindow(h) and win32gui.IsWindowVisible(h)]) and time.monotonic() < end:
            await asyncio.sleep(0.2)
        print(f"Check: {len(left)} of {len(hits)} still open", flush=True)
        if left:  # most likely "do you want to save?": that answer is yours, she never forces a window shut
            self.outcome = "failed"
            await self.loop.run_in_executor(None, self.computer.bring, left[0])
            await self.speak(f"{name} is still open. It may be asking if you want to save, so have a look.")

    async def volume(self, intent: dict):
        if not hasattr(self, "sound"):
            self.sound = self.tasks.Volume()
        run = lambda name, *a: asyncio.wrap_future(self.sound.run(name, *a))  # noqa: E731
        level, muted = await run("get")
        how = intent["how"]
        if how == "get":
            return await self.speak(f"The sound is muted, and the volume is set to {level} percent." if muted
                                    else f"The volume is at {level} percent right now.")
        if how == "mute":
            await self.speak("Okay, I'm muting the sound now.")
            await run("mute", True)
            return self.post("reply", "Muted. Say \u201cunmute\u201d to turn the sound back on.", True)
        if how == "unmute":
            await run("mute", False)
            return await self.speak(f"Okay, the sound is back on, at {level} percent.")
        new = intent["amount"] if how == "set" else level + intent["amount"] * (1 if how == "up" else -1)
        new = max(0, min(100, new))
        if new == level and not muted:
            edge = "the maximum" if level == 100 else "zero" if level == 0 else f"{level} percent"
            return await self.speak(f"The volume is already at {edge}.")
        if new == 0:  # say it first: afterwards you couldn't hear it
            await self.speak("Okay, I'm turning the volume all the way down.")
            await run("set", 0)
            return self.post("reply", "Volume: 0%", True)
        await run("set", new)
        print(f"Volume {level} -> {new}", flush=True)
        self.post("mood", "happy")
        await self.speak(f"Okay, the volume is now {new} percent.")

    async def confirm(self, plan: dict):
        tasks, now = self.tasks, datetime.now()
        if not plan.get("_checked") and (why := tasks.unsure(plan, now)):
            print(f"Reading back a reminder ({why}): {plan['task']!r} at {plan['due']}", flush=True)
            plan["_checked"] = True
            self.check_reminder = (time.time(), plan)
            what = "a reminder " + tasks.describe(plan) if plan["task"] else "an alarm"
            when, shown = tasks.say_when(plan["due"], now), tasks.show_when(plan["due"], now)
            day = f", that's {plan['due'].strftime('%A')}" if why == "late" else ""
            return await self.speak(f"Just to check: {what}, {when}{day}. Shall I set it?",
                                    show=f"{what[:1].upper()}{what[1:]}, {shown}{day}?\nSay yes, no, or a new time.")
        moved = []
        if re.search(r"\bwake (?:you )?up\b", plan.get("task") or ""):  # one wake-up a day: a new time moves it
            moved = [r for r in self.reminders.upcoming() if re.search(r"\bwake\b", r["task"] or "")
                     and datetime.fromisoformat(r["due"]).date() == plan["due"].date()]
            self.reminders.remove([r["id"] for r in moved])
            if moved:
                print(f"Moved wake-up from {[r['due'] for r in moved]}", flush=True)
        r = self.reminders.add(plan, now)
        self.last_reminder = (time.time(), plan["due"])
        when, shown = tasks.say_when(plan["due"], now), tasks.show_when(plan["due"], now)
        what = tasks.describe(r)
        if plan.get("also_task") and r["task"]:  # "...and put it in my tasks"
            self.todo.add([r["task"][:1].upper() + r["task"][1:] + f" ({shown})"], now)
            self.post("todo", len(self.todo.open_items()))
            await self.speak(f"Okay, I'll remind you {what} {when}, and I've added it to your tasks.",
                             show=f"I'll remind you {what}, {shown}.\nAdded to your tasks.")
            return
        self.post("reminders", len(self.reminders.upcoming()))
        self.post("mood", "happy")
        if moved:
            before = tasks.clock_words(datetime.fromisoformat(moved[0]["due"]))
            await self.speak(f"Okay, I moved your wake-up from {before} to {tasks.clock_words(plan['due'])}.",
                             show=f"Wake-up moved to {shown}.")
        elif what:
            await self.speak(f"Okay, I'll remind you {what} {when}.",
                             show=f"I'll remind you {what}, {shown}.")
        else:
            await self.speak(f"Okay, timer set. I'll tell you {when}.", show=f"Timer set for {shown}.")

    async def list_reminders(self):
        tasks, now = self.tasks, datetime.now()
        items = self.reminders.upcoming()
        if not items:
            return await self.speak("You don't have any reminders.")
        n = len(items)
        lines = [f"{tasks.describe(r) or 'a timer'}, {tasks.say_when(datetime.fromisoformat(r['due']), now)}."
                 for r in items[:5]]
        shown = "\n".join(f"{(r['task'] or 'Timer')[:1].upper()}{(r['task'] or 'Timer')[1:]}, "
                          f"{tasks.show_when(datetime.fromisoformat(r['due']), now)}" for r in items[:5])
        intro = f"You have {'one reminder' if n == 1 else f'{n} reminders'}."
        more = [f"And {n - 5} more."] if n > 5 else []
        await self.speak([intro] + [s[:1].upper() + s[1:] for s in lines] + more, show=shown)

    async def cancel(self, text: str):
        items = self.reminders.upcoming()
        if not items:
            return await self.speak("You don't have any reminders to cancel.")
        picked = self.reminders.pick(text)
        if not picked:
            return await self.speak("Which one? Say something like, cancel the reminder to call mom.")
        self.reminders.remove([r["id"] for r in picked])
        self.post("reminders", len(self.reminders.upcoming()))
        if len(picked) > 1:
            return await self.speak(f"Okay, I cancelled all {len(picked)} reminders.")
        what = self.tasks.describe(picked[0])
        await self.speak(f"Okay, I cancelled the reminder {what}." if what else "Okay, I cancelled the timer.")

    async def chat(self, text: str):
        tasks = self.tasks
        if time.time() - self.talked > HISTORY_IDLE:
            self.history = []
        ask = m[1] if (m := JUST_TELL.match(text.strip())) else text  # "not bad, just tell me a joke": it repeats that
        self.history = self.history[-8:] + [{"role": "user", "content": ask}]
        now = datetime.now().strftime("%A, %B %d, %Y, %I:%M %p")
        facts = self.memory.all()
        known = [{"role": "system", "content": "Things the user asked you to remember, in their words:\n" +
                  "\n".join(f"- {f['text']}" for f in facts[-30:])}] if facts else []
        learned = self.aboutme.facts()
        if learned:
            known.append({"role": "system", "content": "What you have learned about the user from their laptop:\n" +
                          "\n".join(f"- {f}" for f in learned)})
        names = self.words.all()
        if names:
            known.append({"role": "system", "content": "Names the user uses, spelled right: " + ", ".join(names[:60])})
        messages = ([{"role": "system", "content": CHAT}] + known + self.history[:-1] +
                    [{"role": "system", "content": f"It is now {now}."}, self.history[-1]])
        try:
            said = await self.think_aloud(messages, 120, check=lambda first: "" if not hollow(first, text) else
                                          LOST_MESSAGE if re.search(r"\b(?:message|whatsapp|reply|text)\b", text, re.I)
                                          else LOST)
            print(f"Chat: {(said or '')[:120]!r}", flush=True)
        except Exception as exc:
            print(f"Chat failed: {exc!r}", flush=True)
            said = await self.speak("I can't reach the local model right now. Opening apps and reminders still work.")
        if said in (LOST, LOST_MESSAGE):  # left in, the small model copies it, even for "tell me a joke"
            self.history.pop()
        else:
            self.history.append({"role": "assistant", "content": said})
        self.talked = time.time()

    async def think_aloud(self, messages: list, limit: int, intro: str = None, watch: bool = False,
                          model: str = None, check=None) -> str:
        """Speak the model's answer sentence by sentence: it writes the next sentence while this one is
        spoken. intro is said while the model is still reading. With watch, moving the mouse stops it.
        check(first sentence) may give other words to say instead of the whole answer."""
        queue_ = asyncio.Queue(maxsize=8)

        async def write():
            buffer, opening = "", True
            try:
                async for piece in self.models.think(self.http, messages, limit=limit, model=model):
                    buffer += piece
                    while True:
                        sentence, buffer = self.assistant.take_sentence(buffer, opening)
                        if not sentence:
                            break
                        opening = False
                        await queue_.put(sentence)
                if buffer.strip():
                    await queue_.put(buffer)
                await queue_.put(None)
            except Exception as exc:
                await queue_.put(exc)

        async def sentences():
            first = True
            while (item := await queue_.get()) is not None:
                if isinstance(item, Exception):
                    raise item
                if first and check and (instead := check(item)):
                    yield instead
                    return
                first = False
                yield item

        writer = asyncio.ensure_future(write())
        self.set("thinking")
        try:
            if intro:
                await self.speak(intro)
                self.set("thinking")
            if watch:
                return await self.speak_watched(sentences())
            return await self.speak(sentences())
        finally:
            writer.cancel()

    async def speak_watched(self, sentences, show: str = None) -> str:
        """Speak something long. Moving the mouse stops it, like taking the wheel back."""
        c = self.computer
        start, talk = c.win32_cursor(), asyncio.ensure_future(self.speak(sentences, show=show))
        while not talk.done():
            await asyncio.wait({talk}, timeout=0.1)
            if not talk.done() and c.mouse_moved(start, 60):
                talk.cancel()
                await asyncio.gather(talk, return_exceptions=True)
                self.player.stop()
                self.stop_after = True
                print("Stopped: the mouse moved", flush=True)
                self.post("note", "Stopped. You moved the mouse.")
                return ""
        return talk.result()

    # The app in front of you ---------------------------------------------------------------------

    def aim(self):
        """The window a request is about: the last app you used. None if it has closed."""
        import win32gui
        c = self.computer
        front = c.foreground()
        if front:
            self.target = front
        return self.target if self.target and win32gui.IsWindow(self.target) else None

    async def done(self, label: str, keep_listening: bool = True):
        """A quick action needs no words: a soft tick, Maya smiles, and the panel says what happened."""
        self.post("reply", label, True)
        self.post("mood", "happy")
        self.player.feed(tick_sound(self.player.rate))
        await self.player.finish()
        if not keep_listening:
            self.stop_after = True

    async def act(self, intent: dict):
        c, run, how = self.computer, self.loop.run_in_executor, intent["do"]
        if how == "media":  # the music app needn't be in front
            await run(None, c.press, [intent["key"]])
            self.played = time.time()
            print(f"Media key {intent['key']}", flush=True)
            return await self.done(intent["label"])
        if how == "web":
            import urllib.parse
            q = intent["query"].strip(" .?!")
            await run(None, c.open_url, "https://www.google.com/search?q=" + urllib.parse.quote_plus(q))
            self.post("mood", "happy")
            return await self.speak(f"Sure, I'm searching the web for {q} now.", show=f"Searching for \u201c{q}\u201d")
        if how == "switch":
            hits, name = await run(None, self.tasks.find_windows, intent["name"], self.apps)
            if not hits:
                self.outcome = "failed"
                return await self.speak(f"I don't see {name} open right now.")
            if not await run(None, c.bring, hits[0]) and not await run(None, c.bring, hits[0]):
                self.outcome = "failed"
                return await self.speak(f"{name} is open, but Windows won't let me bring it to the front.")
            self.target = hits[0]
            return await self.done(f"Switched to {name}")
        if how == "type_mode":
            if self.by_hand:
                return await self.speak("Voice typing works with your voice. Double-tap Control and say, start typing.")
            hwnd = self.aim()
            if not hwnd:
                return await self.speak("Click where you want the text first, then ask me again.")
            self.typing, self.typed_end, self.last_typed = True, "", ""
            await self.speak("Okay, I'll type what you say. Say stop typing when you're done.",
                             show="Typing what you say into " + (c.title(hwnd) or "your app")[:60] +
                             ".\n\nSay \u201cnew line\u201d, \u201cscratch that\u201d or \u201cstop typing\u201d.")
            return
        hwnd = self.aim()
        if not hwnd and how != "keys":
            return await self.speak("Click the app you want first, then ask me again.")
        if how == "keys":
            if hwnd and not await run(None, c.bring, hwnd):
                return await self.speak("I couldn't bring that window to the front.")
            await run(None, c.press, intent["keys"])
            print(f"Pressed {'+'.join(intent['keys'])} in {c.title(hwnd)!r}", flush=True)
            return await self.done(intent["label"], keep_listening=intent["keys"] != ["win", "l"])
        if how == "window":
            await run(None, c.show, hwnd, intent["how"])
            return await self.done({"minimize": "Minimized", "maximize": "Maximized", "restore": "Restored"}[intent["how"]])
        if how == "find":
            if not await run(None, c.bring, hwnd):
                return await self.speak("I couldn't bring that window to the front.")
            await run(None, c.press, ["ctrl", "f"])
            await asyncio.sleep(0.25)  # the find box opens
            await run(None, c.type_text, intent["text"])
            return await self.done(f"Looking for \u201c{intent['text']}\u201d")
        if how == "type":
            if not await self.type_into(hwnd, intent["text"]):
                self.outcome = "failed"
                return await self.speak("I typed it, but nothing showed up. Click where you want the text, then ask me "
                                        "again.")
            return await self.done(f"Typed: {intent['text']}")
        if how == "click":
            if not await run(None, c.bring, hwnd):
                return await self.speak("I couldn't bring that window to the front.")
            before = await run(None, c.capture, hwnd)
            try:
                label = await asyncio.wait_for(run(None, c.click, hwnd, intent["name"]), 8)
            except Exception as exc:
                print(f"Click failed: {exc!r}", flush=True)
                label = None
            if not label:  # no button by that name: look for it instead
                return await self.click_by_sight(hwnd, intent.get("what") or intent["name"], intent["name"])
            print(f"Clicked {label!r}", flush=True)
            await self.done(f"Clicked \u201c{label.strip()[:60]}\u201d")
            return await self.check_click(hwnd, before, label.strip()[:40])

    # Seeing: the vision model looks at a picture of the window --------------------------------

    async def look(self, intent: dict):
        """Answer a question about what the window in front looks like: pictures, charts, colours, icons."""
        c, run = self.computer, self.loop.run_in_executor
        hwnd = self.aim()
        image = await run(None, c.capture, hwnd) if hwnd else None
        where = f"the window titled \"{c.title(hwnd)}\"" if image is not None else "the user's whole screen"
        if image is None:
            image = await run(None, c.whole_screen)
        picture = await run(None, c.shrink, image)
        print(f"Looking at {where} ({image.width}x{image.height})", flush=True)
        messages = [{"role": "system", "content": LOOK.replace("{where}", where)},
                    {"role": "user", "content": intent["request"], "images": [picture]}]
        self.post("reply", "Looking\u2026", True)
        try:
            return await self.think_aloud(messages, 160, intro="Let me take a look.", watch=True,
                                          model=self.args.vision_model)
        except Exception as exc:
            print(f"Look failed: {exc!r}", flush=True)
            return await self.speak("Sorry, I couldn't look at the screen just now.")

    async def point(self, image, what: str, side: int = 768):
        """Where the vision model sees `what` in the picture, in its pixels: (x, y, name), or None."""
        picture = await self.loop.run_in_executor(None, self.computer.shrink, image, side)
        messages = [{"role": "user", "content": POINT.replace("{what}", what), "images": [picture]}]
        try:
            out = "".join([p async for p in self.models.think(self.http, messages, limit=80, temperature=0,
                                                              model=self.args.vision_model)])
        except Exception as exc:
            print(f"Point failed: {exc!r}", flush=True)
            return None
        m = re.search(r'"bbox_2d"\s*:\s*\[\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)', out)
        if not m:
            print(f"Point: nothing found in {out[:120]!r}", flush=True)
            return None
        x1, y1, x2, y2 = (float(v) for v in m.groups())  # 0 to 1000 across the picture
        if not (0 <= x1 < x2 <= 1000 and 0 <= y1 < y2 <= 1000):
            return None
        label = re.search(r'"label"\s*:\s*"([^"]{1,40})"', out)
        return (x1 + x2) / 2000 * image.width, (y1 + y2) / 2000 * image.height, label[1] if label else what

    async def click_by_sight(self, hwnd, what: str, name: str = ""):
        """Click something Windows can't name, like a button drawn in a web page or an icon.
        A label is found by reading the window's text, which is exact; an icon by the vision model."""
        c, run = self.computer, self.loop.run_in_executor
        started = time.time()
        image = await run(None, c.capture, hwnd)
        if image is None:
            return await self.speak("I can't see that window. Click it first, then ask me again.")
        l, t, r, b = await run(None, c.window_box, hwnd)
        spot, how = None, "text"
        if name and not DESCRIBED.search(what):
            found = await run(None, c.find_text, image, name)
            spot = (*found, name) if found else None
        if not spot:
            how = "sight"
            self.post("reply", f"Looking for {what}\u2026", True)
            finding = asyncio.ensure_future(self.point(image, what))
            await self.speak(f"Let me look for {what}.")
            spot = await finding
        if not spot:
            return await self.speak(f"I couldn't see {what} in this window.")
        x, y, label = spot
        sx, sy = round(l + x * (r - l) / image.width), round(t + y * (b - t) / image.height)
        print(f"Found {what!r} as {label!r} by {how} at {sx},{sy} ({time.time() - started:.1f}s)", flush=True)
        if RISKY_CLICK.search(f"{what} {label}"):  # deleting, sending, paying: ask first
            self.to_click = (time.time(), hwnd, sx, sy, label)
            return await self.speak(f"I found {label}. Should I click it?")
        return await self.click_there(hwnd, sx, sy, label)

    async def click_there(self, hwnd, x: int, y: int, name: str):
        c, run = self.computer, self.loop.run_in_executor
        if not await run(None, c.bring, hwnd):
            return await self.speak("I couldn't bring that window to the front.")
        await asyncio.sleep(0.15)
        before = await run(None, c.capture, hwnd)
        why = await run(None, c.click_at, hwnd, x, y)
        if why == "covered":
            return await self.speak(f"Something is covering {name}, so I didn't click. Move it aside and ask again.")
        if why == "frame":
            return await self.speak("That's the window's own close or minimize button, so I didn't click it. "
                                    "Say close this window if that's what you want.")
        if why:
            return await self.speak("That spot is outside the window, so I didn't click.")
        print(f"Clicked {name!r} at {x},{y}", flush=True)
        await self.done(f"Clicked {name[:60]}")
        return await self.check_click(hwnd, before, name[:40])

    # Checking her own work -----------------------------------------------------------------------

    async def opened(self, kind: str, name: str, before, was: str, seconds: float) -> bool:
        """Wait until what she opened is in front of you. If it was open already but behind, bring it forward."""
        c, run, started = self.computer, self.loop.run_in_executor, time.monotonic()
        while (gone := time.monotonic() - started) < seconds:
            await asyncio.sleep(0.25)
            front = c.foreground()
            if front and (front != before or (kind == "site" and c.title(front) != was)):
                self.target = front
                return True
            if kind != "site":
                hits, _ = await run(None, self.tasks.find_windows, name, self.apps)
                if hits and (front in hits or (gone > 1.5 and await run(None, c.bring, hits[0]))):
                    self.target = front if front in hits else hits[0]
                    return True
        return False

    async def still_opening(self, kind: str, name: str, before, was: str):
        """A slow app: don't keep you waiting, but say so if it never comes."""
        last = self.last
        there = await self.opened(kind, name, before, was, 20)
        print(f"Check: {name} {'is open now' if there else 'never opened'}", flush=True)
        if not there:
            self.post("note", f"{name} hasn't opened. It may still be starting, or something stopped it.")
            if last:
                last["failed"] = True

    async def check_click(self, hwnd, before, name: str):
        """Did the click do anything? Any change in the window counts."""
        c, run = self.computer, self.loop.run_in_executor
        for wait in (0.2, 0.8):
            await asyncio.sleep(wait)
            if c.foreground() != hwnd or c.changed(before, await run(None, c.capture, hwnd)):
                return
        print(f"Check: nothing changed after clicking {name!r}", flush=True)
        self.outcome = "failed"
        await self.speak(f"I clicked {name}, but I can't see that anything changed.")

    async def field(self):
        """The text in the box with the cursor, or None if it can't be read."""
        try:
            if self.whatsapp.in_front():  # its box can't be read the usual way
                here, text = await asyncio.wait_for(self.on_ui(self.whatsapp.box_state), 3)
                return text if here else None
            return await asyncio.wait_for(self.on_ui(self.computer._uia_field), 2)
        except Exception:
            return None

    async def type_into(self, hwnd, text: str) -> int:
        """Type, then look if it arrived. If it didn't, try once more letter by letter. 0 means it isn't there."""
        c, run = self.computer, self.loop.run_in_executor
        if not await run(None, c.bring, hwnd):
            return 0
        before = await self.field()
        n = await run(None, c.type_text, text)
        there = c.arrived(text, before, await self.field())
        if there is False:  # some apps are slow to take a paste, and some don't take it at all
            await asyncio.sleep(0.6)
            there = c.arrived(text, before, await self.field())
        if there is False:
            print("Check: the text didn't arrive, typing it another way", flush=True)
            await run(None, c.type_keys, text)
            await asyncio.sleep(0.3)
            there = c.arrived(text, before, await self.field())
        print(f"Check: typed text { {True: 'arrived', False: 'did not arrive', None: 'could not be checked'}[there]}", flush=True)
        return 0 if there is False else n

    async def compose(self, what: str, into_window: bool):
        """Write something new, like an essay about AI: typed where your cursor is, a paragraph at a time while
        the model is still writing. If you didn't say to type it, it goes on the clipboard instead."""
        hwnd = self.aim() if into_window else None
        self.set("thinking")
        self.post("reply", f"Writing {what}\u2026", True)
        done, buffer, missed = "", "", False
        messages = [{"role": "system", "content": COMPOSE}, {"role": "user", "content": f"Write {what}."}]

        async def put(piece):
            nonlocal done, missed, hwnd
            piece = re.sub(r"\*\*|__|^#+\s*", "", piece, flags=re.M)
            done += piece
            if hwnd and await self.type_into(hwnd, piece) < len(piece):
                hwnd, missed = None, True  # keep writing: all of it goes on the clipboard instead

        try:
            async for p in self.models.think(self.http, messages, limit=500):
                buffer += p
                while (cut := buffer.find("\n\n")) >= 0:
                    piece, buffer = buffer[:cut + 2], buffer[cut + 2:]
                    if piece.strip():
                        await put(piece)
            if buffer.count(" ") > 3 and not re.search(r"[.!?\"')]\s*$", buffer) and re.search(r"[.!?]\s", buffer):
                buffer = buffer[:max(m.end() for m in re.finditer(r"[.!?](?=\s)", buffer))]  # cut off mid-sentence
            if buffer.strip():
                await put(buffer.rstrip())
        except Exception as exc:
            print(f"Writing failed: {exc!r}", flush=True)
            if not done:
                return await self.speak("Sorry, I couldn't write that just now.")
            return await self.speak("I had to stop partway. What I wrote so far is there." if hwnd else
                                    "I had to stop partway.", show=done[:700])
        print(f"Wrote {len(done)} characters", flush=True)
        self.post("mood", "happy")
        if hwnd:
            return await self.speak("Done, I've written it. Have a read, as I can get facts wrong.")
        await self.loop.run_in_executor(None, self.computer.set_clipboard, done)
        if missed:
            self.outcome = "failed"
            return await self.speak("I wrote it, but it wouldn't go into that window. It's on your clipboard, so you can "
                                    "paste it where you want.", show=done[:700])
        await self.speak("Done. It's on your clipboard, ready to paste.", show=done[:700])

    async def type_along(self, text: str):
        """Voice typing: each thing you say is typed where your cursor is, until you say stop typing."""
        tasks, t = self.tasks, self.tasks.clean(text)
        if m := re.match(r"(?:(?:okay|ok|so|now|and|please),? )*stop typing,? (?:and |then )+(.{3,})$", t):
            self.typing = False  # "stop typing and close notepad"
            return await self.handle(m[1])
        want = tasks.understand(text) if len(t.split()) <= 5 else {"do": ""}
        if want["do"] == "close" and want["name"] and (await self.loop.run_in_executor(
                None, tasks.find_windows, want["name"], self.apps))[0]:
            self.typing = False  # "close notepad", said while typing into it
            return await self.handle(t)
        if len(t.split()) <= 6 and STOP_TYPING.search(t):
            self.typing, self.stop_after = False, True
            return await self.done("Stopped typing")
        hwnd = self.aim()
        if not hwnd:
            self.typing = False
            return await self.speak("The window I was typing into has closed, so I stopped typing.")
        if SEND_NOW.fullmatch(t) and (self.whatsapp.in_front() or hwnd == self.whatsapp.window()):
            self.typing = False  # "send" is what to do with the message, not a part of it
            return await self.wa_send({"name": "", "text": "", "typed": True})
        if re.fullmatch(r"(?:and|so|but|the|a|uh|um|hmm|you|oh)", t):
            return  # a breath or a noise, not something to type
        spoken = t.split() or [""]
        if re.fullmatch(r"(?:scratch that|delete that|undo that|remove that)", t) or (  # "remove send", after typing "Send"
                self.last_typed and re.fullmatch(r"scratch|delete|remove|erase|cut", spoken[0]) and set(spoken) <=
                set(tasks.clean(self.last_typed).split()) | {"scratch", "delete", "remove", "erase", "cut", "the", "word", "last"}):
            if self.last_typed and await self.loop.run_in_executor(None, self.computer.bring, hwnd):
                n, press = len(self.last_typed), self.computer.press
                await self.loop.run_in_executor(None, lambda: [press(["backspace"]) for _ in range(n)])
                self.typed_end = ""
                self.last_typed = ""
                return self.post("reply", "Deleted the last part.", True)
            return
        words = re.sub(r"\b(?:uh|um|uhm|erm)\b[,.]?\s*", "", text.strip(), flags=re.I).strip()  # spoken fillers
        # "okay, type like I want to..." -> "I want to...": the instruction isn't part of the text
        words = re.sub(r"^(?:(?:okay|ok|so|now|and)[,.]?\s+)*(?:(?:please\s+)?(?:type|write)(?:\s+(?:this|that|like|out|down|"
                       r"it))*[,:.]?\s+)", "", words, flags=re.I)
        if not words:
            return
        words = tasks.say_time(words)
        words = re.sub(r"[\s,.]*\bnew paragraph\b[\s,.]*", "\n\n", words, flags=re.I)
        words = re.sub(r"[\s,.]*\b(?:new line|next line)\b[\s,.]*", "\n", words, flags=re.I)
        if not words.strip("\n"):
            out = words
        elif self.typed_end and not self.typed_end.endswith(("\n", " ")) and not words.startswith("\n"):
            out = " " + words
        else:
            out = words
        n = await self.type_into(hwnd, out)
        self.last_typed = out[:n]
        self.typed_end = out[:n][-1:] or self.typed_end
        self.post("reply", "Typed: " + out.strip(), True)
        if n < len(out):
            self.typing = False

    async def clear_text(self, name: str):
        """Empty the box you're writing in. Undo brings it back, and it only happens where the cursor is in text."""
        c, run = self.computer, self.loop.run_in_executor
        hwnd = self.aim()
        if name:
            hits, name = await run(None, self.tasks.find_windows, name, self.apps)
            if not hits:
                self.outcome = "failed"
                return await self.speak(f"I don't see {name} open right now.")
            hwnd = hwnd if hwnd in hits else hits[0]
        if not hwnd or not await run(None, c.bring, hwnd):
            return await self.speak("Click in the text first, then ask me again.")
        await asyncio.sleep(0.2)
        if c.foreground() != hwnd or not await self.on_ui(c.in_text_box):  # never another window's text
            self.outcome = "failed"
            return await self.speak("I'm not sure the cursor is in the text. Click in it, then ask me again.")
        await run(None, c.press, ["ctrl", "a"])
        await run(None, c.press, ["delete"])
        await asyncio.sleep(0.3)
        left = await self.field()
        print(f"Cleared the text: {'empty now' if left is not None and not left.strip() else 'not sure it worked'}", flush=True)
        if left is not None and left.strip():
            self.outcome = "failed"
            return await self.speak("I tried to clear it, but there's still text there.")
        await self.speak("Cleared. Say undo if you want it back.")

    async def screen(self, intent: dict):
        """Read, explain or rewrite text: what you selected, what you copied, or what the window shows."""
        c, run, how = self.computer, self.loop.run_in_executor, intent["how"]
        hwnd, text, source = self.aim(), "", intent["source"]
        if source == "clipboard":
            text = await run(None, c.get_clipboard)
            if not text.strip():
                return await self.speak("Your clipboard is empty, or it holds a picture instead of text.")
        elif hwnd:
            text = await run(None, c.copy_selection, hwnd)
            source = "selection" if text else "screen"
            if not text and how == "rewrite":  # (a translation can come from the screen)
                return await self.speak("Select the text you want me to change first, then ask me again.")
            if not text:
                self.post("reply", "Reading " + (c.title(hwnd) or "the window")[:60] + "\u2026", True)
                text = await run(None, c.read_window, hwnd)
        if how == "ask" and source == "screen" and len(re.findall(r"[A-Za-z]{3,}", text)) < 8:
            return await self.look(intent)  # hardly any text: a picture, a chart, a video. Look at it instead
        if not text.strip():
            return await self.speak("I couldn't find any text there. Click the window you mean, then ask again.")
        where = {"selection": "the text the user selected", "clipboard": "the text the user copied",
                 "screen": f"text read off the user's screen, from the window titled \"{c.title(hwnd)}\". "
                           "It was read by text recognition, so it includes menus and buttons and may have small "
                           "mistakes"}[source]
        print(f"Screen {how} from {source}: {len(text)} characters", flush=True)

        if how == "read":
            if source == "screen":  # menus and buttons are one or two words: keep the lines that are prose
                text = "\n".join(l for l in text.splitlines() if len(l.split()) >= 4)
            parts = [p for p in re.split(r"(?<=[.!?])\s+|\n+", text[:3000]) if re.search(r"\w", p)]
            if not parts:
                return await self.speak("I couldn't find any sentences to read there.")
            return await self.speak_watched(parts, show=text[:600] + ("\u2026" if len(text) > 600 else ""))

        if how == "ask":
            messages = [{"role": "system", "content": SCREEN.format(where=where)},
                        {"role": "user", "content": f"<text>\n{text[:2500]}\n</text>\n\n{intent['request']}"}]
            self.post("reply", "Reading\u2026", True)
            return await self.think_aloud(messages, 200, intro="Let me have a look.", watch=True)

        # rewrite: the new text replaces your selection, or goes on the clipboard.
        # translate: it goes on the clipboard, as Maya's voice speaks only English
        messages = [{"role": "system", "content": REWRITE},
                    {"role": "user", "content": f"<text>\n{text[:3000]}\n</text>\n\n{intent['request']}"}]
        self.set("thinking")
        self.post("reply", "Translating\u2026" if how == "translate" else "Rewriting\u2026", True)
        try:
            new = "".join([p async for p in self.models.think(self.http, messages, limit=700)]).strip()
        except Exception as exc:
            print(f"Rewrite failed: {exc!r}", flush=True)
            return await self.speak("I can't reach the local model right now, so I couldn't rewrite it.")
        new = re.sub(r"^\s*<text>\s*|\s*</text>\s*$", "", new).strip()
        if re.match(r"(?:sure|okay|ok|certainly|of course|here(?:'s| is)[^:\n]{0,60}:)[,!.:]?\s", new, re.I) and \
                not re.match(r"(?:sure|okay|ok|certainly|of course)\b", text.strip(), re.I):  # the model talking, not the text
            new = re.sub(r"^here[^:\n]*:\s*|^\S+(?: course)?[^\s]*\s+", "", new, count=1, flags=re.I).strip()
            new = new[:1].upper() + new[1:]
        if len(new) > 2 and new[0] == new[-1] and new[0] in "\"'\u201c" and new.count(new[0]) == 2:
            new = new[1:-1]
        if not new:
            return await self.speak("Sorry, that didn't work. Try asking in a different way.")
        await run(None, c.set_clipboard, new)
        print(f"Rewrote {len(text)} -> {len(new)} characters", flush=True)
        self.post("mood", "happy")
        if how == "translate":
            return await self.speak("Here's the translation. It's on your clipboard, ready to paste.", show=new[:700])
        if source == "selection" and await run(None, c.bring, hwnd):
            await run(None, c.press, ["ctrl", "v"])
            return await self.speak("Done, I replaced the text you selected. Say undo that to get it back.",
                                    show=new[:700])
        await self.speak("Done, the new version is on your clipboard, ready to paste.", show=new[:700])

    # Answers from the web ----------------------------------------------------------------------------

    def web_follow_up(self, t: str) -> bool:
        """A short question just after a web answer is about the same thing: "which one is the cheapest?"."""
        when, _, _ = self.last_web
        return time.time() - when < 300 and bool(self.tasks.ASKING.match(t)) and len(t.split()) <= 12 and \
            not re.search(r"\b(?:you|your|time is it|my )\b", t)

    async def standalone(self, question: str) -> str:
        """Turn a follow-up into a search of its own, using what was searched before."""
        _, before, answer = self.last_web
        messages = [{"role": "system", "content": "Write one short web search query, at most eight words, for "
                     "the user's follow-up question, using the earlier search for context. Don't copy prices or "
                     "numbers from the earlier answer. Reply with the query only, no quotes."},
                    {"role": "user", "content": f"Earlier search: {before}\nEarlier answer: {answer[:300]}\n"
                                                f"Follow-up: {question}"}]
        try:
            q = "".join([p async for p in self.models.think(self.http, messages, limit=30)]).strip().strip('"')
            return q.splitlines()[0][:150] if q else question
        except Exception:
            return f"{before} {question}"

    async def web_answer(self, query: str, request: str):
        net = self.net
        self.set("thinking")
        earlier = ""
        if time.time() - self.last_web[0] < 300 and len(query.split()) <= 12 and \
                re.search(r"\b(?:it|that|this|they|them|those|these|there|he|she|which one|the same|one)\b", query.lower()):
            earlier = getattr(self, "last_sources", "")  # the answer may already be in what was found before
            query = await self.standalone(query)  # "which airline is that?": say what "that" is
        print(f"Web search: {query!r}", flush=True)
        self.post("reply", f"Searching the web for \u201c{query}\u201d\u2026", True)
        search = asyncio.ensure_future(net.look_up(self.http, query))
        try:
            await self.speak("Let me look that up.")  # said while the search runs
            results, texts = await search
        except Exception as exc:
            print(f"Web search failed: {exc!r}", flush=True)
            return await self.speak("I couldn't reach the web right now. Check that you're online.")
        finally:
            search.cancel() if not search.done() else None
        if not results and not await self.loop.run_in_executor(None, self.computer.online):
            return await self.speak("I can't reach the internet right now. Check your connection, then ask again.")
        sources = net.sources_text(results, texts) if results else await self.browser_page(query)
        # Text read off a results page is full of cut-off fragments ("...Mumbai Indians as the only teams to
        # have won..."), which the small model takes at face value; the 3B reads it right. Rare, so worth a load.
        reader = None if results else READER
        if not sources:
            return await self.speak("I couldn't find anything useful about that online.")
        today = datetime.now().strftime("%A, %B %d, %Y")
        messages = [{"role": "system", "content": WEB.format(today=today)},
                    {"role": "user", "content": (f"Earlier results:\n{earlier[:700]}\n\n" if earlier else "") +
                                                f"Search results:\n{sources}\n\nQuestion: {request}" +
                                                ("" if results else "\nAnswer in one short sentence, with only what "
                                                 "the lines clearly say.")}]
        self.last_sources = sources
        try:
            said = await self.think_aloud(messages, 180, watch=True, model=reader)
        except Exception as exc:  # the 3B isn't installed: the everyday model will do
            print(f"Reading with {reader} failed: {exc!r}", flush=True)
            said = await self.think_aloud(messages, 180, watch=True)
        if said:
            self.post("reply", said + ("\n\nFrom " + ", ".join(net.sites(results)) if results else
                                       "\n\nFrom the search page in your browser"), True)
            self.last_web = (time.time(), query, said)
            self.history = self.history[-8:] + [{"role": "user", "content": request},
                                                {"role": "assistant", "content": said}]
            self.talked = time.time()

    BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "arc.exe"}

    async def browser_page(self, query: str) -> str:
        """The last resort when every search site turns Maya away: search in your own browser, which they don't
        block, and read the results page off the screen."""
        import urllib.parse
        c = self.computer
        before = c.foreground()
        print("Every search source failed: using the browser", flush=True)
        opening = asyncio.ensure_future(self.loop.run_in_executor(
            None, c.open_url, "https://www.google.com/search?q=" + urllib.parse.quote_plus(query)))
        await self.speak("The search sites aren't answering me, so I'm looking in your browser.")
        await opening
        hwnd, end = None, time.monotonic() + 8
        while time.monotonic() < end:
            front = c.foreground()
            if front and (front != before or "google" in c.title(front).lower()) and \
                    c.window_exe(front) in self.BROWSERS:
                hwnd = front
                if "google" in c.title(front).lower():
                    break
            await asyncio.sleep(0.25)
        if not hwnd:
            return ""
        await asyncio.sleep(1.5)  # let the results draw
        text = await self.loop.run_in_executor(None, c.read_window, hwnd)
        lines = [l for l in text.splitlines() if len(l.split()) >= 4]  # sentences, not menus and buttons
        return ("Text read off a search results page in the browser by screen recognition. Lines are often cut "
                "off at the start or end, so a line can mention a name that isn't the answer: rely on what several "
                "lines agree on.\n" + "\n".join(lines)[:1500]) if lines else ""

    async def weather(self, intent: dict):
        self.set("thinking")
        if self.tasks.VAGUE_PLACE.match(intent["place"] or "-"):  # "in that way": a city she didn't catch
            self.city_ask = (time.time(), intent)
            return await self.speak("I didn't catch the city. Which one?")
        place = intent["place"] or self.home()
        if intent["place"]:
            self.weather_place = intent["place"]
        intent = {**intent, "place": place}
        try:
            data = await self.net.weather(self.http, place)
        except Exception as exc:
            print(f"Weather failed: {exc!r}", flush=True)
            return await self.speak("I couldn't get the weather right now. Check that you're online.")
        said, shown = self.net.weather_words(data, intent["place"], intent["day"], intent["asked"])
        self.last_web = (time.time(), f"weather {intent['place']}".strip(), " ".join(said))
        await self.speak(said, show=shown)

    def home(self) -> str:
        """Where you are, for the weather: the last place you asked about, or one you asked Maya to remember."""
        if getattr(self, "weather_place", ""):
            return self.weather_place
        for f in reversed(self.memory.all()):
            if m := re.search(r"\b(?:i live in|i'm in|i am in|i stay in|my city is|my home is in|i'm from|i am from)"
                              r"\s+([A-Za-z][A-Za-z .'-]{1,40})", f["text"], re.I):
                return m[1].strip(" .")
        return ""

    # Your own words ------------------------------------------------------------------------------------

    async def my_words(self, intent: dict):
        how, words = intent["do"], self.words
        if how == "words_edit":
            await self.loop.run_in_executor(None, os.startfile, words.path)
            return await self.speak("I've opened your word list. Put one name on each line, then save it.")
        if how == "words_list":
            items = words.all()
            if not items:
                return await self.speak("Your word list is empty. Say, add the word, and then the name.")
            return await self.speak(f"I know {len(items)} of your words: {self.tasks.spoken_list(items[:8])}.",
                                    show="\n".join(f"\u2022 {w}" for w in items))
        if how == "words_add":
            new = words.add(intent["words"])
            self.post("mood", "happy")
            if not new:
                return await self.speak("I already know that one.")
            print(f"Words added: {new}", flush=True)
            return await self.speak(f"Got it, I'll listen for {self.tasks.spoken_list(new)}.",
                                    show="Added: " + ", ".join(new) + "\n\nCheck the spelling: right-click me, "
                                         "Edit my words.")
        gone = words.remove(intent["words"])
        await self.speak(f"Okay, I removed {self.tasks.spoken_list(gone)}." if gone else
                         "That word isn't on your list.")

    # Requests the rules didn't catch, steps in a row ------------------------------------------------

    QUESTION = re.compile(r"^(?:what|why|how|who|whom|whose|when|which|where|is|are|am|was|were|do|does|did|should|"
                          r"shall|tell me|explain|i think|i feel|i'm|i am|i was|you're|you are|hi|hello|hey|good "
                          r"(?:morning|night|evening|afternoon)|thanks|thank you|yes|no|okay|ok)\b")

    # A misheard command still has a command word in it; "I had a long day" has none.
    COMMAND_WORD = re.compile(r"\b(?:open|close|launch|start|run|bring|fire|switch|go|type|write|put|enter|press|"
                              r"click|tap|hit|select|copy|paste|cut|save|undo|redo|delete|clear|erase|scroll|zoom|"
                              r"minimi[sz]e|maximi[sz]e|play|pause|resume|skip|next|previous|volume|sound|louder|"
                              r"quieter|softer|mute|unmute|search|google|look|find|show|read|summar\w*|tumor\w*|"
                              r"sum up|explain|translate|rewrite|rephrase|fix|make|turn|set|remind\w*|remember|"
                              r"note|add|list|tasks?|timer|alarm|file|folder|document|tab|window|screen|page|"
                              r"stop|line|paragraph)\b")
    # The model may only ask for things that are easy to take back: never close, lock, forget or clear.
    ROUTABLE = {"weather", "web_answer", "open", "switch", "keys", "media", "window", "web", "find", "type", "type_mode", "screen", "volume", "look",
                "compose", "remind", "todo_list", "list", "file", "remember", "recall", "click", "youtube", "whatsapp", "whatsapp_chat"}
    # What she won't do on a guess, but may ask about: "Did you mean, close Notepad?"
    ASKABLE = {"wa_send", "close", "agent", "todo_add", "todo_done", "notes_start", "notes_stop"}
    RISKY_KEYS = (["ctrl", "w"], ["win", "l"], ["alt", "f4"])
    # Requests that read like two steps but are one: "open YouTube and play X", "check WhatsApp and any calls"
    WHOLE = {"youtube", "whatsapp", "whatsapp_chat", "remind", "agent", "voice_log", "recall_seen", "web_answer",
             "weather", "todo_add", "notes_start"}

    def may_be_command(self, t: str) -> bool:
        """Questions and small talk go straight to chat; anything else with a command word in it might be a
        misheard command."""
        return 1 <= len(t.split()) <= 25 and not self.QUESTION.match(t) and bool(self.COMMAND_WORD.search(t))

    def safe(self, command: str) -> bool:
        """Whether a model may ask for this."""
        i = self.tasks.understand(command)
        if i["do"] == "screen" and i["how"] == "rewrite":
            return False  # rewriting replaces your text: only when you clearly asked
        return i["do"] in self.ROUTABLE and i.get("keys") not in self.RISKY_KEYS

    async def trained_route(self, text: str):
        """What the trained model makes of it: a command, "" for just talk, or None if it can't help."""
        from assistant import OLLAMA
        try:
            async with self.http.post(f"{OLLAMA}/api/generate", json=maya_commands.request(text)) as r:
                if r.status != 200:  # not installed: the chat model does it, as before
                    return None
                return maya_commands.read_answer((await r.json()).get("response", ""), text)
        except Exception as exc:
            print(f"Trained router failed: {exc!r}", flush=True)
            return None

    async def route(self, text: str) -> list:
        """Ask a local model what a request the rules didn't understand means, as commands they do know. The small
        trained model answers first; the chat model is asked about several steps, or if that one makes no sense."""
        started = time.time()
        likely = self.may_be_command(self.tasks.clean(text))
        if maya_commands.STEPS.search(text) and (likely or not maya_commands.ONE_BREATH.search(text)):
            line = None  # several steps, or a story: the trained model would pick one piece of it
        else:
            line = await self.trained_route(text)
            print(f"Router (trained): {text!r} -> {line if line else 'just talk' if line == '' else 'no idea'} "
                  f"({time.time() - started:.1f}s)", flush=True)
        if line is not None:
            if line and not self.safe(line) and self.tasks.understand(line)["do"] in self.ASKABLE:
                self.maybe = line
            return [line] if line and self.safe(line) else []
        if not likely:
            return []
        messages = [{"role": "system", "content": ROUTER}, {"role": "user", "content": text}]
        try:
            out = "".join([p async for p in self.models.think(self.http, messages, limit=80, fmt="json",
                                                               temperature=0)])
            data = json.loads(out)
        except Exception as exc:
            print(f"Router failed: {exc!r}", flush=True)
            return []
        commands = data.get("commands") if isinstance(data, dict) else None
        if not isinstance(commands, list):
            return []
        commands = [str(c).strip() for c in commands if str(c).strip()][:6]
        commands = ["press enter" if re.fullmatch(r"type\s*(?:\\n|\n)+", c) else c for c in commands]
        if re.search(r"\b(?:here|in here|right here|this app|this window|this one)\b", self.tasks.clean(text)):
            commands = [c for c in commands if self.tasks.understand(c)["do"] != "open"]  # "here": the app in front
        known = [c for c in commands if self.safe(c)]
        print(f"Router: {text!r} -> {commands} ({time.time() - started:.1f}s)", flush=True)
        return known if len(known) == len(commands) else []

    async def run_steps(self, parts: list):
        """Do several things in order. After opening an app, wait for its window before the next step."""
        c = self.computer
        print(f"Steps: {parts}", flush=True)
        for n, part in enumerate(parts, 1):
            self.post("heard", f"Step {n} of {len(parts)}: {part}")
            before, kind = c.foreground() or self.target, self.tasks.understand(part)["do"]
            self.in_steps = True
            try:
                await self.handle_one(part, routed=True)
            finally:
                self.in_steps = False
            if self.stop_after or n == len(parts):
                break
            if self.outcome == "failed":  # the next steps would land in the wrong place
                rest = parts[n:]
                print(f"Steps: stopped after step {n}, not done: {rest}", flush=True)
                return await self.speak("So I stopped there and left the rest.",
                                        show="Not done:\n" + "\n".join(f"\u2022 {r}" for r in rest))
            if kind == "open":
                await asyncio.sleep(0.8)  # it's there (opened() looked): let it finish drawing before keys arrive
            elif kind in ("switch", "web", "file"):
                await self.wait_for_window(before, 8 if kind == "file" else 3)
            else:
                await asyncio.sleep(0.3)

    async def wait_for_window(self, before, seconds: float) -> bool:
        c = self.computer
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            front = c.foreground()
            if front and front != before:
                self.target = front
                await asyncio.sleep(0.8)  # let it finish drawing before keys arrive
                return True
            await asyncio.sleep(0.15)
        return False

    async def youtube(self, intent: dict):
        """Find the top YouTube video for what you asked, and open it playing. "Play the second video" picks from
        the last search, or from the YouTube results page in front of you."""
        import aiohttp
        from urllib.parse import parse_qs, quote_plus, urlparse
        pick = intent.get("pick", 0)
        if pick:
            query = self.yt_last[1] if self.yt_last and time.time() - self.yt_last[0] < 1800 else ""
            hwnd = self.aim()
            if hwnd and "youtube" in self.computer.title(hwnd).lower():  # the results page you're looking at
                url = await self.on_ui(self.watch.browser_url, hwnd) or ""
                query = (parse_qs(urlparse(url if "://" in url else "https://" + url).query).get("search_query")
                         or [query])[0]
            if not query:
                return await self.speak("Which video? Tell me what to play, like play lofi music on YouTube.")
        else:
            query = intent["query"] or "popular songs"
        self.post("reply", f"Finding {query} on YouTube\u2026", True)
        search = f"https://www.youtube.com/results?search_query={quote_plus(query)}"
        url = search
        try:
            async with self.http.get(search, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en",
                                              "Accept-Encoding": "gzip, deflate"},
                                     timeout=aiohttp.ClientTimeout(total=8)) as res:
                page = await res.text()
            ids = list(dict.fromkeys(re.findall(r'"videoRenderer":\{"videoId":"([\w-]{11})"', page))) or \
                list(dict.fromkeys(re.findall(r'"videoId":"([\w-]{11})"', page)))
            if len(ids) >= max(pick, 1):
                url = f"https://www.youtube.com/watch?v={ids[max(pick, 1) - 1]}"
            self.yt_last = (time.time(), query)
        except Exception as exc:
            print(f"YouTube search: {exc!r}", flush=True)
        await self.loop.run_in_executor(None, self.computer.open_url, url)
        print(f"YouTube: {query!r} -> {url}", flush=True)
        self.post("mood", "happy")
        if url == search:
            return await self.speak(f"I've opened YouTube's results for {query}.")
        if pick:
            return await self.speak(f"Playing the {num2words(pick, to='ordinal')} video.")
        return await self.speak(f"Playing {query} on YouTube." if intent["query"] else "Playing some popular songs "
                                "on YouTube.")

    # Agent mode ----------------------------------------------------------------------------------

    async def agent(self, intent: dict, history: list = None, approved: dict = None):
        """Work toward a goal on the computer one step at a time: read the window, ask the model for the next
        step, do it with a gliding mouse and typed keys. Moving the mouse or pressing Esc stops it."""
        A, c, run = self.agent_mod, self.computer, self.loop.run_in_executor
        goal, history = intent["goal"], list(history or [])
        if self.ring is None:
            self.ring = await run(None, A.Ring)
        ring = self.ring
        print(f"Agent: {goal!r}", flush=True)
        if not history and A.SECRET_TEXT.search(goal):
            return await self.speak("That needs a password or a code, and I never type those myself. I can get you "
                                    "to the page, and you fill that part in.")
        if not history:
            self.post("reply", f"Working on it: {goal}\nMove the mouse or press Esc to stop me.", True)
        c.escape_pressed()  # forget an Esc from before
        started, last, repeats, said, pending_note = time.monotonic(), None, 0, None, None
        parked = c.win32_cursor()

        def taken_over():
            now = c.win32_cursor()
            if c.escape_pressed():
                print("Agent: Esc pressed", flush=True)
                return True
            if abs(now[0] - parked[0]) + abs(now[1] - parked[1]) > 30:
                print(f"Agent: the mouse moved from {parked} to {now}", flush=True)
                return True
            return False

        try:
            for n in range(len(history) + 1, A.MAX_STEPS + 1):
                if time.monotonic() - started > A.MAX_SECONDS:
                    return await self.speak("That's taking too long, so I stopped. Tell me the next part and "
                                            "I'll carry on.")
                if taken_over():
                    return await self.speak("You took over, so I stopped.")
                hwnd = self.aim()
                if hwnd:
                    title = c.title(hwnd)
                    app, exe = await run(None, self.activity_mod.app_name, hwnd)
                    site = self.activity_mod.site_of(title, app) if exe in self.activity_mod.BROWSERS else ""
                    if why := self.watch.private(exe, title, site):
                        return await self.speak(f"This looks like {why}, so I'll leave it to you.")
                    elements = await asyncio.wait_for(
                        self.on_ui(A.observe, hwnd, exe in self.activity_mod.BROWSERS), 20)
                else:
                    title, app, exe, elements = "the desktop", "Windows", "", []
                screen = A.describe(title, app, elements)
                if pending_note is not None and history:
                    history[-1] += f" -> {A.changes(pending_note, (title, elements))}"
                    pending_note = None
                if approved:
                    step, approved = approved, None
                    element = next((e for e in elements if e["kind"] == step.get("_kind") and
                                    e["name"] == step.get("_name")), None)
                    if step["do"] in ("click", "type") and step.get("_name") and element is None:
                        return await self.speak("That button isn't there any more, so I stopped.")
                    sure = True
                elif not history and (step := A.first_step(goal, title + " " + " ".join(
                        e["value"] for e in elements[:1] if e["kind"] == "field"), self.apps.find)):
                    element, sure = None, False
                else:
                    self.set("thinking")
                    out = "".join([p async for p in self.models.think(self.http, A.prompt(goal, history, screen),
                                                                       limit=120, fmt="json")])
                    step = A.parse(out)
                    element = elements[step["id"] - 1] if 0 < step.get("id", 0) <= len(elements) else None
                    if step["do"] == "type" and element is None:  # typing where the cursor is
                        element = next((e for e in elements if e["focused"] and e["kind"] in ("field", "dropdown")),
                                       None)
                    if step["do"] == "click" and element is None:
                        history.append(f"click {step.get('id')} -> there is no such number in the list")
                        continue
                    sure = False
                print(f"Agent step {n}: {step}", flush=True)
                if step["do"] == "done":
                    said = step.get("say") or "Done."
                    if history and re.search(A.NO_CHANGE + "$|changed nothing the last time", history[-1]):
                        print("Agent: says done, but the last step changed nothing", flush=True)
                        self.outcome = "failed"
                        return await self.speak("I think that's done, but my last step didn't change anything I could "
                                                "see. Please have a look.")
                    self.post("mood", "happy")
                    return await self.speak(said)
                if step["do"] == "fail":
                    return await self.speak(step.get("say") or "I couldn't finish that one. Could you do that part?")
                if A.secret(step, element):
                    return await self.speak("That needs a password or a code, and I never type those. "
                                            "Could you fill that part in?")
                if last and A.same(step, last) and history and re.search(r"now showing|window is now", history[-1]):
                    self.post("mood", "happy")  # it wants to redo a step that worked: it has nothing left to do
                    return await self.speak("That's done.")
                if not sure and (ask := A.risky(step, element)):
                    if element:
                        step["_kind"], step["_name"] = element["kind"], element["name"]
                    self.agent_hold = (time.time(), goal, history, step)
                    return await self.speak(f"Should I {ask}?")
                if last and A.same(step, last):
                    repeats += 1
                    if repeats >= 2:
                        self.outcome = "failed"
                        return await self.speak("I keep trying the same thing and it isn't working, so I stopped.")
                    if step["do"] in ("click", "press", "type") and history and history[-1].endswith(A.NO_CHANGE):
                        history.append(f"{A.told(step, element)} again -> not done, it changed nothing the last time. "
                                       "Choose a different step")
                        continue
                else:
                    repeats = 0
                last = step
                words = A.told(step, element)
                self.post("heard", f"Step {n}: {words}")
                try:
                    result = await self.agent_do(step, element, hwnd, ring)
                except Exception as exc:  # the window closed under us, a key it didn't know...
                    print(f"Agent step failed: {exc!r}", flush=True)
                    result = "that didn't work"
                parked = c.win32_cursor()
                if result == "stopped":
                    return await self.speak("You took over, so I stopped.")
                if result:
                    history.append(f"{words} -> {result}")
                else:
                    history.append(words)
                    pending_note = (title, elements)  # how it went shows on the next read
                await asyncio.sleep(0.9 if step["do"] in ("click", "type", "press") else 0.3)
            return await self.speak("I've done fifteen steps and I'm not there yet, so I stopped to check with you.")
        except asyncio.TimeoutError:
            return await self.speak("That window is taking too long to read, so I stopped.")
        finally:
            ring.hide()

    async def agent_do(self, step: dict, element, hwnd, ring) -> str:
        """Do one step. Returns "" when it went fine, "stopped" when you took over, or what went wrong."""
        A, c, run = self.agent_mod, self.computer, self.loop.run_in_executor
        do = step["do"]
        if do in ("click", "type") and element:
            if hwnd:
                await run(None, c.bring, hwnd)
            if not (do == "type" and element["focused"]):
                if not await run(None, c.glide, element["x"], element["y"], ring):
                    return "stopped"
                why = await run(None, c.press_here, hwnd, element["x"], element["y"])
                if why and element.get("control") is not None:  # Maya's own window is on top of it: press it by name
                    why = "" if await self.on_ui(self.agent_press, element["control"]) else why
                if why:
                    return f"couldn't click it ({why})"
                ring.click()
                await asyncio.sleep(0.35)
            if do == "click":
                return ""
        if do == "type":
            if element and element["value"]:
                await run(None, c.press, ["ctrl", "a"])  # replace what's in the box
            n = await run(None, c.type_keys, step["text"], c.escape_pressed)
            if n < len(step["text"]):
                return "stopped"
            if step["enter"]:
                await asyncio.sleep(0.2)
                await run(None, c.press, ["enter"])
            return ""
        if do == "press":
            try:
                await run(None, c.press, A.keys_of(step["keys"]))
            except ValueError:
                return f"there's no key called {step['keys']}"
            return ""
        if do == "scroll":
            if hwnd:
                l, t, r, b = c.window_box(hwnd)
                if not await run(None, c.glide, (l + r) // 2, (t + b) // 2, ring):
                    return "stopped"
            await run(None, c.scroll, 5 if step.get("where") == "up" else -5)
            return ""
        if do == "open":
            found = await run(None, self.apps.find, str(step.get("app", "")))
            if not found:
                return f"there's no app called {step.get('app')}"
            before = c.foreground()
            await run(None, self.tasks.Apps.launch, found[0], found[2])
            return "" if await self.wait_for_window(before, 10) else "it didn't open"
        if do == "go":
            url = str(step.get("url", "")).strip()
            if not url:
                return "no address"
            if not re.match(r"https?://", url):
                url = "https://" + url
            _, exe = await run(None, self.activity_mod.app_name, hwnd) if hwnd else ("", "")
            if exe in self.activity_mod.BROWSERS:  # in the browser that's open: the address bar, typed
                await run(None, c.press, ["ctrl", "l"])
                await asyncio.sleep(0.25)
                await run(None, c.type_keys, url, c.escape_pressed)
                await run(None, c.press, ["enter"])
                await asyncio.sleep(1.5)
                return ""
            before = c.foreground()
            await run(None, c.open_url, url)
            return "" if await self.wait_for_window(before, 10) else ""
        if do == "wait":
            await asyncio.sleep(2)
            return ""
        return "nothing to do"

    @staticmethod
    def agent_press(control) -> bool:
        for getter, act in (("GetInvokePattern", "Invoke"), ("GetSelectionItemPattern", "Select"),
                            ("GetTogglePattern", "Toggle")):
            try:
                pattern = getattr(control, getter)()
                if pattern:
                    getattr(pattern, act)()
                    return True
            except Exception:
                continue
        try:
            control.SetFocus()
            return True
        except Exception:
            return False

    # Files ---------------------------------------------------------------------------------------

    async def files(self, intent: dict, found: list = None):
        tasks = self.tasks
        if found is None:
            found = await self.loop.run_in_executor(None, tasks.search_files, intent["words"], intent["exts"],
                                                    intent["since"], intent["until"])
        if not found:
            return await self.speak(f"I couldn't find {self.yours(intent['label'])} in your files.")
        me = (self.args.name or "").lower()
        if me and re.search(r"\bmy\b", intent["label"].lower()):  # "my resume": yours before other people's
            found = sorted(found, key=lambda f: me not in Path(f[0]).name.lower())
        self.found, self.found_at = [p for p, _ in found], time.time()
        title, when = tasks.file_title(found[0][0], spoken=True), tasks.file_when(found[0][1])
        shown = "\n".join(f"{i}. {Path(p).name}  \u2014  {tasks.file_when(w) or ''}" for i, (p, w) in
                          enumerate(found, 1))
        print(f"Found {len(found)} file(s): {found[0][0]}", flush=True)
        if intent["open"]:
            await self.loop.run_in_executor(None, os.startfile, found[0][0])
            self.post("mood", "happy")
            return await self.speak(f"Sure, I'm opening {title} now.", show=shown)
        first = (f"I found {len(found)} files. The top one is {title}, saved {when}." if len(found) > 1
                 else f"I found {title}, saved {when}.")
        await self.speak([first, "Say open it, or show it in the folder."], show=shown)

    async def open_found(self, how: str, index: int):
        if not -len(self.found) <= index < len(self.found):
            return await self.speak(f"I only found {len(self.found)} files.")
        path, self.found_at = self.found[index], time.time()
        if how == "folder":
            await self.loop.run_in_executor(None, subprocess.Popen, ["explorer", "/select,", path])
            return await self.done("Showing it in File Explorer")
        await self.loop.run_in_executor(None, os.startfile, path)
        self.post("mood", "happy")
        await self.speak(f"Sure, I'm opening {self.tasks.file_title(path, spoken=True)} now.")

    # Things to remember ---------------------------------------------------------------------------

    @staticmethod
    def yours(text: str) -> str:
        """Your words, said back to you: "my standup" becomes "your standup"."""
        swap = {"me": "you", "my": "your", "mine": "yours", "myself": "yourself", "i": "you", "i'm": "you're",
                "i've": "you've", "i'll": "you'll", "am": "are", "i'd": "you'd"}
        return re.sub(r"\b(?:me|my|mine|myself|i|i'm|i've|i'll|i'd|am)\b",
                      lambda m: swap[m[0].lower()], text, flags=re.I)

    async def remember(self, intent: dict):
        how = intent["do"]
        if how == "remember":
            self.memory.add(intent["fact"], datetime.now())
            self.post("mood", "happy")
            print(f"Remembered: {intent['fact']}", flush=True)
            return await self.speak(f"Got it, I'll remember that {self.yours(intent['fact'])}.")
        facts = self.memory.all()
        if how == "recall":
            if not facts:
                return await self.speak("You haven't asked me to remember anything yet. Say, remember that, and "
                                        "tell me something.")
            said = [self.yours(f["text"]) for f in facts]
            count = "one thing" if len(facts) == 1 else f"{len(facts)} things"
            return await self.speak([f"You told me {count}."] + [f"{x[:1].upper()}{x[1:]}." for x in said[:6]],
                                    show="\n".join(f"\u2022 {x[:1].upper()}{x[1:]}" for x in said))
        if intent["all"]:
            self.memory.remove([f["id"] for f in facts])
            return await self.speak("Okay, I've forgotten everything you told me to remember.")
        picked = self.memory.pick(intent["text"])
        if not picked:
            gone = self.aboutme.forget(intent["text"], self.args.name)
            if gone:
                return await self.speak(f"Okay, I forgot that: {gone[0]}." if len(gone) == 1 else
                                        f"Okay, I forgot {len(gone)} things about that.")
            return await self.speak("I don't remember anything about that.")
        self.memory.remove([f["id"] for f in picked])
        await self.speak(f"Okay, I forgot that {self.yours(picked[0]['text'])}." if len(picked) == 1 else
                         f"Okay, I forgot {len(picked)} things about that.")

    # Meeting notes -----------------------------------------------------------------------------

    def ask_model(self, messages, limit, fmt=None):
        return self.models.think(self.http, messages, limit=limit, fmt=fmt)

    async def notes_start(self, intent: dict):
        rec = self.recorder
        if rec:
            return await self.speak(f"I'm already taking notes, since {rec.started.strftime('%I:%M %p').lstrip('0')}.")
        loop = self.loop
        rec = self.meeting.Recorder(
            transcribe=lambda audio: asyncio.run_coroutine_threadsafe(self.models.transcribe(audio), loop).result(),
            fix=self.words.fix, mic=self.args.mic, quiet=lambda: self.state == "speaking")
        self.stop_after = True  # don't keep listening: the meeting would sound like requests
        await self.speak(f"Okay, I'm taking notes of this {intent['kind']}. Say, stop taking notes, when it's over.")
        try:
            await self.loop.run_in_executor(None, rec.start, intent["kind"])
        except Exception as exc:
            traceback.print_exc()
            return await self.speak(f"Sorry, I couldn't start listening: {exc}")
        self.recorder = rec
        self.post("recording", True)
        print(f"Taking notes ({'mic and speakers' if rec.speakers else 'mic only'})", flush=True)

    async def notes_stop(self, intent: dict):
        rec = self.recorder
        if not rec:
            return await self.speak("I'm not taking notes right now. Say, take notes, when a meeting starts.")
        self.recorder = None
        rec.stop()
        self.post("recording", False)
        self.stop_after = True
        minutes = max(1, round(rec.minutes()))
        await self.speak(f"Okay, I stopped after {num2words(minutes)} minute{'s' if minutes != 1 else ''}. "
                         "I'll tell you when the notes are ready.")
        asyncio.ensure_future(self.write_notes(rec))

    async def write_notes(self, rec):
        """Sum up the meeting in the background, save it, and say so when you're free."""
        await self.loop.run_in_executor(None, rec.done.wait, 300)
        text = rec.transcript()
        started = time.time()
        if len(text) < 120:
            notes = {"title": f"Short {rec.label}", "summary": "", "points": [], "decisions": [], "actions": []}
        else:
            self.post("note", "Writing up your meeting notes\u2026")
            try:
                notes = await self.meeting.sum_up(self.ask_model, text)
            except Exception as exc:
                traceback.print_exc()
                notes = {"title": f"{rec.label.title()} notes", "summary": f"(Couldn't sum up: {exc})",
                         "points": [], "decisions": [], "actions": []}
        path = await self.loop.run_in_executor(None, self.meeting.save, rec, notes)
        print(f"Notes saved: {path} ({time.time() - started:.0f}s to sum up)", flush=True)
        if len(text) < 120:
            said = [f"I hardly heard anything in that {rec.label}, so there's nothing to sum up. "
                    "I saved what I heard in your notes folder."]
            shown = text or "Nothing was heard."
        else:
            said, shown = self.notes_words(notes, ready=True)
        while (self.session and not self.session.done()) or self.on_call():
            await asyncio.sleep(2)  # wait until you're done talking to me
        self.session = asyncio.ensure_future(self.converse(intro=said, show=shown))

    def notes_words(self, notes: dict, ready: bool = False, actions_only: bool = False) -> tuple:
        notes = dict(notes, title=notes["title"].replace("&", "and"))
        low = lambda x: x if x[1:2].isupper() else x[:1].lower() + x[1:]  # noqa: E731 mid-sentence, but keep "QA"
        actions = [a if isinstance(a, dict) else {"task": a, "who": ""} for a in notes["actions"]]
        items = [a["task"] + (f" ({a['who']})" if a["who"] else "") for a in actions]
        said = [] if actions_only else [f"Your notes on {notes['title']} are ready." if ready else
                                        f"Your last notes are {notes['title']}{notes.get('when', '')}."]
        if notes["summary"] and not actions_only:
            said += [s for s in re.split(r"(?<=[.!?])\s+", notes["summary"]) if s][:3]
        if notes["decisions"] and not actions_only:
            said.append("You decided: " + self.tasks.spoken_list([low(d) for d in notes["decisions"][:3]]) + ".")
        if items:
            one = "There is one action item" if len(items) == 1 else f"There are {num2words(len(items))} action items"
            said.append(f"{one}: {self.tasks.spoken_list([low(a['task']) + (' for ' + a['who'] if a['who'] else '') for a in actions[:5]])}.")
            said.append("Should I add them to your tasks?" if len(items) > 1 else "Should I add it to your tasks?")
            self.offered = (time.time(), items)
        elif actions_only:
            said.append("There were no action items.")
        shown = notes["title"] + "\n" + "\n".join(f"\u2022 {i}" for i in items[:8]) if items else \
            notes["title"] + ("\n" + notes["summary"] if notes["summary"] else "")
        return said, shown

    async def notes_read(self, intent: dict):
        if intent.get("so_far") and self.recorder:
            text = self.recorder.transcript()
            if len(text) < 120:
                return await self.speak("Not much has been said yet.")
            await self.speak("One moment, I'm going over it.")
            notes = await self.meeting.sum_up(self.ask_model, text[-10000:])
            said = [s for s in re.split(r"(?<=[.!?])\s+", notes["summary"]) if s][:3] or \
                [self.tasks.spoken_list(notes["points"][:3]) + "."]
            return await self.speak(said)
        path = await self.loop.run_in_executor(None, self.meeting.latest)
        if not path:
            return await self.speak("You don't have any meeting notes yet. Say, take notes, when a meeting starts.")
        if intent.get("open"):
            subprocess.Popen(["notepad.exe", str(path)])
            return await self.speak("Okay, I'm opening your last meeting notes.")
        notes = await self.loop.run_in_executor(None, self.meeting.read_notes, path)
        day = notes["when"].split(",")[0]
        notes["when"] = "" if not day else ", from today" if day == datetime.now().strftime("%A %d %B %Y") else \
            f", from {day.rsplit(' ', 1)[0]}"
        notes["actions"] = [{"task": re.sub(r"\s*\([^)]*\)$", "", a), "who": (re.search(r"\(([^)]*)\)$", a) or ["", ""])[1]}
                            for a in notes["actions"]]
        said, shown = self.notes_words(notes, actions_only=intent.get("actions", False))
        await self.speak(said, show=shown)

    async def add_offered(self):
        items, self.offered = self.offered[1], (0.0, [])
        new = self.todo.add(items, datetime.now())
        self.post("todo", len(self.todo.open_items()))
        self.post("mood", "happy")
        n = len(new)
        await self.speak("They're already on your list." if not n else
                         "Okay, I added it to your tasks." if n == 1 else f"Okay, I added {num2words(n)} tasks.")

    # What you did today -------------------------------------------------------------------------

    async def watch_activity(self):
        """Every five seconds: which app is in front, for the activity log. With watch mode on, also what is
        on it, now and then, for the memory of your day and for suggestions."""
        act, c = self.activity_mod, self.computer

        def look():
            hwnd = c.foreground()
            if not hwnd or not unlocked():
                return None
            title = c.title(hwnd)
            app, exe = act.app_name(hwnd)
            if not app:
                return None
            idle = idle_seconds()
            watching = act.WATCHING.search(f"{title} {app}") or self.recorder
            if idle > act.IDLE and not (watching and idle < (3 * 3600 if self.recorder else 2700)):
                return None
            site = act.site_of(title, app) if exe in act.BROWSERS else ""
            self.activity.note(app, site, title)
            return {"hwnd": hwnd, "title": title, "app": app, "exe": exe, "site": site, "idle": idle}

        while True:
            try:
                front = await self.loop.run_in_executor(None, look)
                if front:
                    await self.glance(front)
                await self.now_and_then(front)
            except Exception as exc:
                if type(exc).__name__ != "COMError":  # the window closed or redrew while she read it: next time
                    traceback.print_exc()
                print(f"Watch: {exc!r}", flush=True)
            await asyncio.sleep(5)

    def on_ui(self, fn, *args):
        """Run an accessibility call on its own thread, and wait for it here."""
        return asyncio.wrap_future(self.computer.ui.run(fn, *args))

    async def glance(self, w: dict):
        """Keep what's on the window in front: when it has been there a few seconds, then once a minute."""
        if not self.watching.watching() or w["idle"] > 60:
            return
        if self.watch.private(w["exe"], w["title"], w["site"]) or \
                self.watching.skipped(w["app"], w["site"], w["title"]):
            return
        key, now = (w["hwnd"], w["title"]), time.time()
        if key != self.glance_key:
            self.glance_key, self.glance_since = key, now
            return
        if now - self.glance_since < 4 or now - self.glanced.get(key, 0) < 60:
            return
        self.glanced[key] = now
        if len(self.glanced) > 300:
            self.glanced = dict(list(self.glanced.items())[-150:])
        if await self.on_ui(self.watch.password_box):
            return
        run, c = self.loop.run_in_executor, self.computer
        if w["exe"].startswith("whatsapp"):
            text = await self.on_ui(self.whatsapp.open_chat_text)
        else:
            text = await run(None, c.read_window, w["hwnd"])
        url = ""
        if w["exe"] in self.activity_mod.BROWSERS:
            url = self.urls.get(w["title"]) or await self.on_ui(self.watch.browser_url, w["hwnd"])
            self.urls[w["title"]] = url
            if len(self.urls) > 300:
                self.urls = dict(list(self.urls.items())[-150:])
        g = await run(None, self.glimpses.add, w["app"], w["site"], w["title"], text, url)
        if g:
            await self.notice(w, g, text)

    async def notice(self, w: dict, g: dict, text: str):
        """Something worth a quiet suggestion on this window: an error, or work on one of your tasks."""
        if err := self.watch.error_in(w["app"], w["title"], text):
            sig = re.sub(r"\d+|'[^']*'|\"[^\"]*\"", "", err)[:80]
            if time.time() - self.suggested.get(("error", sig), 0) > 1800:
                if await self.suggest(f"I see an error in {w['app']}: {err[:90]}\n\nSay \u201cexplain this error\u201d "
                                      "if you want help with it."):
                    self.suggested[("error", sig)] = time.time()
            return
        item = self.watch.task_match(self.todo.open_items(), w["title"], text)
        if item:
            spent = self.task_time.get(item["id"], 0) + 60
            self.task_time[item["id"]] = spent
            key = ("task", item["id"], date.today())
            if spent >= 600 and key not in self.suggested:
                if await self.suggest(f"Looks like you're working on \u201c{item['text']}\u201d.\n\nWhen it's done, say "
                                      f"\u201cI finished {item['text']}\u201d and I'll tick it off."):
                    self.suggested[key] = time.time()

    async def suggest(self, text: str, offer: dict = None) -> bool:
        """Show a suggestion quietly on the panel, not out loud. At most one every 12 minutes, and never while
        you talk to Maya, are on a call or in a meeting, or watch something full screen."""
        now = time.time()
        if not self.watching["suggest"] or now - self.suggested_at < 720:
            return False
        if (self.session and not self.session.done()) or self.on_call() or self.recorder:
            return False
        front = self.computer.foreground()
        if front and self.watch.is_fullscreen(front):
            return False
        self.suggested_at = now
        if offer:
            self.offer = (now, offer)
        print(f"Suggestion: {text!r}", flush=True)
        self.post("suggest", text)
        return True

    async def now_and_then(self, front):
        """The slower jobs of watch mode: WhatsApp every 5 minutes, meaning search, a note that Maya is
        watching every two hours, and once a night, what she learned about you."""
        now, t = time.time(), self.timers
        active = front is not None and front["idle"] < 120
        if not self.watching.watching():
            return
        if now - t["whatsapp"] > 300 and active and not self.watching.skipped("whatsapp", "", ""):
            t["whatsapp"] = now
            await self.check_whatsapp()
        if now - t["embed"] > 600:
            t["embed"] = now
            await self.embed_some()
        if now - t["told"] > 2 * 3600 and active and not (self.session and not self.session.done()):
            t["told"] = now
            self.post("note", "I'm watching your screen to help you. Say \u201cstop watching\u201d to turn it off, "
                              "or \u201cpause watching for an hour\u201d.")
        if now - t["profile"] > 600:
            t["profile"] = now
            await self.learn_about_you()

    async def check_whatsapp(self, quiet: bool = False):
        """Read the chat list. Suggest a reply you owe, or a reminder for a meeting someone mentioned."""
        try:
            got = await asyncio.wait_for(self.on_ui(self.whatsapp.read), 20)
        except Exception as exc:
            print(f"WhatsApp: {exc!r}", flush=True)
            return None
        if not got:
            return None
        chats, opened = got
        now = datetime.now()
        names = [self.args.name, self.args.say_name]
        self.wa_waiting = self.owed.waiting(chats, now, names)
        if quiet:
            return chats
        new = self.owed.new(self.wa_waiting)
        if new:
            first = new[0]
            more = f"\n\nAlso waiting: {', '.join(c['name'] for c in new[1:4])}." if len(new) > 1 else ""
            text = (f"You haven't replied to {first['name']} since {first['stamp'] or 'earlier'}:\n"
                    f"\u201c{first['preview'][:110]}\u201d{more}")
            if await self.suggest(text):
                self.wa_about = (time.time(), first["name"])  # "reply to him that..."
                self.owed.mark(new, now)
                return chats
        when = lambda x, n: self.tasks.when(self.tasks.digits(x), n)  # noqa: E731
        for who, text, due in self.whatsapp.meetings(chats, opened, now, when):
            key = ("meet", who, text[:60])
            if key in self.suggested or any(abs((datetime.fromisoformat(r["due"]) - due).total_seconds()) < 3600
                                            for r in self.reminders.upcoming()):
                continue
            at = due - timedelta(minutes=15) if due - now > timedelta(minutes=30) else due
            plan = {"due": at, "task": f"the {('meeting' if 'meet' in text.lower() else 'call')} with {who}",
                    "link": "about", "timer": False}
            if await self.suggest(f"{who} mentioned: \u201c{text[:100]}\u201d\n\nShould I remind you "
                                  f"{self.tasks.say_when(at, now)}? Double-tap Control and say \u201cyes, remind me\u201d.",
                                  offer=plan):
                self.suggested[key] = time.time()
            break
        return chats

    async def embed_some(self):
        """Meaning search needs a vector for each glimpse. A few at a time, so the CPU stays free."""
        today = date.today()
        pending = await self.loop.run_in_executor(None, self.glimpses.unembedded, today, 24)
        if not pending:
            return
        try:
            vecs = await self.watch.embed(self.http, [f"{g['title']}\n{g['text'][:800]}" for _, g in pending])
        except Exception as exc:
            print(f"Embedding: {exc!r}", flush=True)
            return
        await self.loop.run_in_executor(None, self.glimpses.keep_vectors, today,
                                        [(i, v) for (i, _), v in zip(pending, vecs)])

    def day_summary(self, day: date) -> str:
        """One day on the laptop, in a few hundred words: for learning about you."""
        spans = self.activity.spans_for(day, day)
        apps, sites = self.activity_mod.totals(spans)
        lines = [f"{day:%A %d %B %Y}."]
        if spans:
            first = datetime.fromtimestamp(min(s["s"] for s in spans))
            last = datetime.fromtimestamp(max(s["e"] for s in spans))
            lines.append(f"Active from {first:%H:%M} to {last:%H:%M}, "
                         f"{self.activity_mod.length(sum(apps.values()))} in all.")
            for app, secs in list(apps.items())[:8]:
                top = [x for x in list(sites.get(app, {}))[:4] if x != "other sites"]
                lines.append(f"{app}: {self.activity_mod.short(secs)}" + (f" (mostly {', '.join(top)})" if top else ""))
        seen = self.glimpses.day(day)
        titles = Counter(g["title"] for g in seen if g["title"])
        if titles:
            lines.append("Windows looked at most: " + "; ".join(t[:70] for t, _ in titles.most_common(25)))
        chats = Counter(m[1] for g in seen if (m := re.match(r"WhatsApp chat with (.+)", g["text"])))
        if chats:
            lines.append("WhatsApp chats: " + ", ".join(n for n, _ in chats.most_common(8)))
        saved = [i["title"][:60] for i in self.saved.all() if i["when"].startswith(day.isoformat())]
        if saved:
            lines.append("Saved for later: " + "; ".join(saved[:6]))
        return "\n".join(lines)

    async def learn_about_you(self, day: date = None, force: bool = False) -> list:
        """Once a night (or the next time Maya runs): update about_me.md from the day."""
        now = datetime.now()
        if day is None:
            day = now.date() if now.hour >= 22 else now.date() - timedelta(days=1)
            if self.watching["profile_day"] >= day.isoformat() and not force:
                return []
        if (self.session and not self.session.done()) or self.recorder:
            return []
        summary = await self.loop.run_in_executor(None, self.day_summary, day)
        if summary.count("\n") < 2:
            self.watching["profile_day"] = day.isoformat()
            return []
        try:
            added = await self.aboutme.learn(self.ask_model, summary, self.args.name)
        except Exception as exc:
            print(f"Learning failed: {exc!r}", flush=True)
            return []
        self.watching["profile_day"] = day.isoformat()
        print(f"Learned about you from {day}: {added}", flush=True)
        return added

    # Save for later ------------------------------------------------------------------------------

    async def save_now(self):
        """Control+Alt+S: save what's in front, without a word."""
        if self.ready:
            await self.save_later({"task": False, "when": "", "silent": True})

    async def save_later(self, intent: dict):
        c, run, act = self.computer, self.loop.run_in_executor, self.activity_mod
        hwnd = self.aim()
        if not hwnd:
            say = "Click the window you want to save first, then ask me again."
            return self.post("note", say) if intent.get("silent") else await self.speak(say)
        title = c.title(hwnd)
        app, exe = await run(None, act.app_name, hwnd)
        site = act.site_of(title, app) if exe in act.BROWSERS else ""
        url = await self.on_ui(self.watch.browser_url, hwnd) if exe in act.BROWSERS else ""
        secret = self.watch.private(exe, title, site)
        text, image = "", None
        if not secret:
            if exe.startswith("whatsapp"):
                text = await self.on_ui(self.whatsapp.open_chat_text)
            else:
                text = await run(None, c.read_window, hwnd)
            image = await run(None, c.capture, hwnd)
        item = await run(None, self.saved.add, app, title, url, self.watch.redact(text), image)
        name = self.later.label(item)
        print(f"Saved for later: {title!r} ({url or app})", flush=True)
        self.post("mood", "happy")
        said = []
        if intent.get("task"):
            task = await self.task_from(item)
            self.todo.add([task], datetime.now())
            self.post("todo", len(self.todo.open_items()))
            said.append(f"Okay, I added a task: {task}.")
        else:
            said.append(f"Saved {name} for later.")
        if intent.get("when"):
            now = datetime.now()
            due, _ = self.tasks.when(self.tasks.digits(intent["when"]), now)
            if due:
                self.reminders.add({"due": due, "task": f"come back to {name}", "link": "to", "timer": False}, now)
                self.post("reminders", len(self.reminders.upcoming()))
                said.append(f"I'll remind you {self.tasks.say_when(due, now)}.")
        asyncio.ensure_future(self.describe_saved(item))
        if intent.get("silent"):
            return self.post("note", "Saved for later: " + name)
        await self.speak(" ".join(said))

    async def describe_saved(self, item: dict):
        """A few words on what a saved thing is, for the list and for finding it again."""
        if not item["text"].strip():
            return
        messages = [{"role": "system", "content": "Say in at most eight words what this page or chat is about, like "
                     "\"Kubernetes autoscaling tutorial\" or \"Rahul asking for the pitch deck\". "
                     "Reply with those words only."},
                    {"role": "user", "content": f"Title: {item['title']}\n\n{item['text'][:1200]}"}]
        try:
            out = "".join([p async for p in self.ask_model(messages, 30)]).strip().strip('".')
        except Exception:
            return
        if 3 <= len(out) <= 80:
            await self.loop.run_in_executor(None, lambda: self.saved.update(item["id"], summary=out))

    async def task_from(self, item: dict) -> str:
        """A short to-do from a saved window: "Reply to Rahul about the deck"."""
        messages = [{"role": "system", "content": "Write one short to-do, at most eight words, starting with a verb, "
                     "for what the user should do about this page or chat. Reply with the to-do only."},
                    {"role": "user", "content": f"Title: {item['title']}\n\n{item['text'][:1200]}"}]
        try:
            out = "".join([p async for p in self.ask_model(messages, 30)]).strip().strip('".')
        except Exception:
            out = ""
        if not (3 <= len(out) <= 80):
            out = "look at " + self.later.label(item)
        return out[:1].lower() + out[1:]

    async def saved_list(self, intent: dict):
        items = self.saved.all()
        if not items:
            return await self.speak("You haven't saved anything yet. Say, save this for later, or press Control Alt S.")
        now = datetime.now()
        names = [self.later.label(i) for i in items]
        count = "one thing" if len(items) == 1 else f"{len(items)} things"
        show = "\n".join(f"{n + 1}. {name}  \u00b7 {self.tasks.show_when(datetime.fromisoformat(i['when']), now)}"
                         for n, (name, i) in enumerate(zip(names[:10], items)))
        self.seen_hits = [{"title": i["title"], "url": i["url"], "app": i["app"], "shot": i.get("shot", "")}
                          for i in items[:10]]
        self.seen_at = time.time()
        await self.speak([f"You saved {count}. The newest: {self.tasks.spoken_list(names[:4])}.",
                          "Say, open the first one, or open the one about something."], show=show)

    async def saved_open(self, intent: dict):
        said = intent["text"]
        item = self.saved.pick(f"number {said}" if said.isdigit() else said)
        if not item:
            return await self.speak("I couldn't find that in what you saved. Say, what did I save, to hear the list.")
        return await self.open_thing({"title": item["title"], "url": item["url"], "app": item["app"],
                                      "shot": item.get("shot", "")})

    async def open_thing(self, thing: dict):
        """Open a saved or remembered window: its web address, the app with that window, or its picture."""
        c, run = self.computer, self.loop.run_in_executor
        name = re.split(r"\s[-\u2013\u2014|]\s", thing["title"])[0][:60] or thing["app"]
        if thing.get("url"):
            await run(None, c.open_url, thing["url"])
            return await self.speak(f"Opening {name}.")
        h = await run(None, self.watch.find_window, thing["title"])
        if not h and "whatsapp" in thing["app"].lower():
            h = self.whatsapp.window()
        hits = [h] if h else []
        if hits:
            await run(None, c.bring, hits[0])
            return await self.speak(f"Here's {name}.")
        if thing.get("shot") and os.path.exists(thing["shot"]):
            os.startfile(thing["shot"])
            return await self.speak(f"That window is closed, so here's the picture I kept of {name}.")
        return await self.speak(f"{name} isn't open any more.")

    async def open_seen(self, which: str):
        n = self.later.NTH.get(which, 0)
        hits = self.seen_hits
        if not hits or not -len(hits) <= n < len(hits):
            return await self.speak("I don't have that one.")
        return await self.open_thing(hits[n])

    async def saved_remove(self, intent: dict):
        if intent.get("all"):
            items = self.saved.all()
            await self.loop.run_in_executor(None, self.saved.remove, [i["id"] for i in items])
            return await self.speak(f"Okay, I deleted all {len(items)} saved things." if items else "There's nothing saved.")
        item = self.saved.pick(intent["text"] or "last")
        if not item:
            return await self.speak("I couldn't find that in what you saved.")
        await self.loop.run_in_executor(None, self.saved.remove, [item["id"]])
        await self.speak(f"Okay, I deleted {self.later.label(item)}.")

    # Watch mode, by voice ------------------------------------------------------------------------

    async def watch_mode(self, intent: dict):
        s, how, now = self.watching, intent["how"], datetime.now()
        if how == "status":
            if not s["on"]:
                return await self.speak("No, I'm not watching your screen. Say, start watching, to turn it on.")
            if time.time() < s["paused_until"]:
                until = datetime.fromtimestamp(s["paused_until"]).strftime("%I:%M %p").lstrip("0")
                return await self.speak(f"I'm paused until {until}.")
            skip = f" I don't watch {self.tasks.spoken_list(s['skip'])}." if s["skip"] else ""
            return await self.speak([f"Yes, I'm watching your screen to help you.{skip}",
                                     "I skip passwords, banking and private windows, and nothing leaves your laptop. "
                                     "Say, stop watching, to turn it off."])
        if how == "on":
            s["on"], s["paused_until"] = True, 0
            self.post("watching", True)
            return await self.speak("Okay, I'm watching your screen again. I skip passwords, banking and private windows.")
        if how == "off":
            s["on"] = False
            self.post("watching", False)
            return await self.speak("Okay, I've stopped watching your screen. Say, start watching, to turn it back on.")
        if how == "pause":
            due, _ = self.tasks.when(self.tasks.digits("in " + re.sub(r"^(?:the next|next)\s+", "", intent["for"])), now)
            due = due or now + timedelta(hours=1)
            s["paused_until"] = due.timestamp()
            self.post("watching", False)
            self.loop.call_later(max(1, due.timestamp() - time.time()) + 1, lambda: self.post("watching", s.watching()))
            return await self.speak(f"Okay, I'll stop watching until {due.strftime('%I:%M %p').lstrip('0')}.")
        if how == "skip":
            what = intent["what"].lower()
            if what not in s["skip"]:
                s["skip"] = s["skip"] + [what]
            return await self.speak(f"Okay, I won't watch {what} any more.")
        if how == "unskip":
            what = intent["what"].lower()
            s["skip"] = [x for x in s["skip"] if x != what]
            return await self.speak(f"Okay, I'll watch {what} again.")
        if how == "suggest_off":
            s["suggest"] = False
            return await self.speak("Okay, no more suggestions. I'll still remember what you work on.")
        if how == "suggest_on":
            s["suggest"] = True
            return await self.speak("Okay, I'll suggest things now and then, quietly on my panel.")

    # WhatsApp, by voice --------------------------------------------------------------------------

    async def whatsapp_check(self, intent: dict):
        if not self.whatsapp.window():
            return await self.speak("WhatsApp isn't open, so I can't check it. Open WhatsApp and ask me again.")
        self.post("reply", "Checking WhatsApp\u2026", True)
        chats = await self.check_whatsapp(quiet=True)
        if chats is None:
            return await self.speak("I couldn't read WhatsApp just now. Try again in a moment.")
        if intent.get("ask"):
            lines = "\n".join(f"{c['name']}{' (group)' if c['group'] else ''}, {c['stamp']}: "
                              f"{(c['sender'] + ': ') if c['sender'] and c['group'] else ''}{c['preview'][:160]}"
                              for c in chats[:25] if not c["self"])
            said = await self.think_aloud([{"role": "system", "content":
                "You are Maya, a voice helper; your words are spoken aloud. Below is the newest message of each of the "
                "user's recent WhatsApp chats. Answer the question in one to three short sentences, only from these "
                "messages, and say who wrote it and when. If none of them is about it, say so. No lists, no markdown, "
                "never read out phone numbers."}, {"role": "user", "content": f"{lines}\n\nQuestion: {intent['ask']}"}], 140)
            self.history = self.history[-6:] + [{"role": "user", "content": f"Check WhatsApp: {intent['ask']}"},
                                                {"role": "assistant", "content": said or ""}]
            self.talked = time.time()
            return said
        waiting, now = self.wa_waiting, datetime.now()
        self.owed.mark(waiting, now)
        groups = sum(c["unread"] for c in chats if c["group"] and not c["muted"])
        said, shown = [], []
        if len(waiting) == 1:
            self.wa_about = (time.time(), waiting[0]["name"])
        if waiting:
            one = "One chat is" if len(waiting) == 1 else f"{num2words(len(waiting)).capitalize()} chats are"
            said.append(f"{one} waiting for your reply.")
            for c in waiting[:3]:
                said.append(f"{c['name']}, since {c['stamp'] or 'earlier'}: {c['preview'][:90]}")
            shown = [f"\u2022 {c['name']} ({c['stamp']}): {c['preview'][:70]}" for c in waiting[:8]]
        else:
            said.append("You're all caught up. Nobody is waiting for a reply from you.")
        if groups:
            said.append(f"And there are {groups} unread messages in your groups.")
        # So a follow-up like "which of these are important?" knows what "these" are
        everything = [f"{c['name']}{' (group)' if c['group'] else ''}, {c['stamp']}: "
                      f"{(c['sender'] + ': ') if c['sender'] and c['group'] else ''}{c['preview'][:120]}"
                      for c in chats[:15] if not c["self"]]
        self.history = self.history[-6:] + [
            {"role": "user", "content": "Check my WhatsApp."},
            {"role": "assistant", "content": " ".join(said) + "\nRecent chats (newest first):\n" + "\n".join(everything)}]
        self.talked = time.time()
        await self.speak(said, show="\n".join(shown) or said[0])

    async def whatsapp_chat(self, intent: dict):
        """One chat or group by name: open it in WhatsApp (in the background) and answer about it."""
        if not self.whatsapp.window():
            return await self.speak("WhatsApp isn't open, so I can't check it. Open WhatsApp and ask me again.")
        self.post("reply", f"Opening {intent['name']} on WhatsApp\u2026", True)
        try:
            got = await asyncio.wait_for(self.on_ui(self.whatsapp.open_named, intent["name"]), 25)
        except Exception as exc:
            print(f"WhatsApp chat: {exc!r}", flush=True)
            got = None
        if got is None:
            return await self.speak("I couldn't read WhatsApp just now. Try again in a moment.")
        chat, messages = got
        if chat is None:
            return await self.speak(f"I couldn't find a chat called {intent['name']} in your recent WhatsApp chats. "
                                    "Scroll to it or open it once, and ask me again.")
        name = chat["name"]
        self.wa_about = (time.time(), name)
        if not messages:
            who = f"{chat['sender']} said" if chat["sender"] and not chat["mine"] else "the last message was"
            return await self.speak(f"I couldn't open {name}, but in the list {who}: {chat['preview'][:150]}")
        lines = "\n".join(f"{'Me' if mine else '-'}: {text} ({at})" for mine, text, at in messages)
        ask = intent["ask"] or "What's going on in this chat, and is anything waiting on me?"
        messages_ = [{"role": "system", "content": "You are Maya, a voice helper; your words are spoken aloud. Below "
                      f"are the latest messages in the user's WhatsApp {'group' if chat['group'] else 'chat'} "
                      f"\"{name}\", oldest first. Lines starting with \"Me:\" are the user's own messages. Answer "
                      "the user's question in two or three short sentences, from these messages only. Name who said "
                      "what when it helps. If the messages don't answer it, say so. No lists, no markdown, never "
                      "read out phone numbers."},
                     {"role": "user", "content": f"{lines[-2600:]}\n\nQuestion: {ask}"}]
        said = await self.think_aloud(messages_, 140)
        self.history = self.history[-6:] + [
            {"role": "user", "content": f"Check {name} on WhatsApp. {intent['ask']}".strip()},
            {"role": "assistant", "content": f"{said}\nLatest messages there:\n{lines[-1200:]}"}]
        self.talked = time.time()
        self.post("reply", f"{name} \u00b7 WhatsApp\n\n{said or ''}".strip(), True)
        return said

    async def chat_called(self, said: str):
        """(chat name, what else you asked) if "open Sam Carter and see the photo" names one of your recent chats."""
        m = re.fullmatch(r"(.+?)(?:'s chat)?(?: and (?:then )?((?:see|show|check|look at|open|read)\b.*))?", said)
        if not m or len(m[1].split()) > 4 or not self.whatsapp.window():
            return None
        try:
            got = await asyncio.wait_for(self.on_ui(self.whatsapp.read), 20)
        except Exception as exc:
            print(f"WhatsApp chats: {exc!r}", flush=True)
            return None
        chat = self.whatsapp.clear_chat(got[0], m[1]) if got else None
        return (chat["name"], m[2] or "") if chat else None

    async def open_chat(self, name: str, rest: str):
        """Bring a chat up in WhatsApp."""
        try:
            got = await asyncio.wait_for(self.on_ui(self.whatsapp.open_named, name), 25)
        except Exception as exc:
            print(f"WhatsApp open: {exc!r}", flush=True)
            got = None
        if not got or not got[0]:
            self.outcome = "failed"
            return await self.speak(f"I couldn't open {name} on WhatsApp just now.")
        self.wa_about = (time.time(), name)
        await self.loop.run_in_executor(None, self.computer.bring, self.whatsapp.window())
        print("Opened a WhatsApp chat", flush=True)
        if re.search(r"\b(?:photos?|pictures?|images?|pics?|videos?)\b", rest):
            how, _ = await self.on_ui(self.whatsapp.open_photo)
            if not how:
                self.photo_at = time.time()
                return await self.done("Opened the photo")
            return await self.speak(f"Here's {name} on WhatsApp, but I don't see a photo in the latest messages.")
        return await self.done(f"Opened {name}")

    async def wa_photo(self, plan: dict) -> bool:
        """Open a photo in a WhatsApp chat, or move between photos. False if this isn't about WhatsApp: then it's a file."""
        wa, run = self.whatsapp, self.loop.run_in_executor
        hwnd = wa.window()
        here = bool(hwnd) and (wa.in_front() or (self.target == hwnd and self.computer.foreground() in (None, 0, hwnd)))
        if plan.get("move"):
            if not hwnd or not (here or time.time() - self.photo_at < 600):
                return False
            how = await self.on_ui(wa.move_photo, plan["move"])
            if how == "none":
                return False
            self.photo_at = time.time()
            await (self.speak("That's the last one that way.") if how == "end" else
                   self.speak("The photo didn't close.") if how == "stuck" else
                   self.done({"close": "Closed the photo", "next": "Next photo"}.get(plan["move"], "Previous photo")))
            return True
        name = plan["name"]
        if not hwnd:
            if plan["sure"]:
                await self.speak("WhatsApp isn't open. Open WhatsApp and ask me again.")
            return plan["sure"]
        if name:
            chat = await self.chat_called(name)
            if not chat:
                if plan["sure"]:
                    await self.speak(f"I couldn't find {name} in your recent WhatsApp chats.")
                return plan["sure"]
            name = chat[0]
            self.post("reply", f"Opening {name} on WhatsApp\u2026", True)
            try:
                got = await asyncio.wait_for(self.on_ui(wa.open_named, name), 25)
            except Exception as exc:
                print(f"WhatsApp photo: {exc!r}", flush=True)
                got = None
            if not got or not got[0]:
                self.outcome = "failed"
                await self.speak(f"I couldn't open {name} on WhatsApp just now.")
                return True
            self.wa_about = (time.time(), name)
        elif not (here or plan["sure"] or (self.wa_about and time.time() - self.wa_about[0] < 180)):
            return False
        await run(None, self.computer.bring, hwnd)
        how, there = await self.on_ui(wa.open_photo, plan["back"], plan["theirs"])
        print(f"WhatsApp photo: {how or 'open'}, {there} in the chat", flush=True)
        if how:
            self.outcome = "failed"
            await self.speak("The photo didn't open. Try clicking it." if how == "stuck" else
                             "I don't see a photo in the latest messages there. Scroll up to it and ask me again."
                             if not there else f"I only see {num2words(there)} there.")
            return True
        self.photo_at = time.time()
        await self.done("Opened the photo")
        return True

    async def wa_who(self, word: str) -> str:
        """Who "him" or "here" is: the chat you're looking at, or the person you last talked about. "" if there's no telling."""
        try:
            chats, (opened, _) = await asyncio.wait_for(self.on_ui(self.whatsapp.read), 20)
        except Exception as exc:
            print(f"WhatsApp who: {exc!r}", flush=True)
            return ""
        chat = self.whatsapp.best_chat(chats, opened) if opened else None
        if word == "here":
            return chat["name"] if chat else ""
        person = chat["name"] if chat and not chat["self"] and (word == "them" or not chat["group"]) else ""
        if person and (self.whatsapp.in_front() or self.target == self.whatsapp.window()):
            return person
        recent = self.wa_about if self.wa_about and time.time() - self.wa_about[0] < 900 else None
        return recent[1] if recent else person

    async def wa_send(self, intent: dict):
        """Write a WhatsApp message in the right chat, then ask before sending it."""
        c, run = self.computer, self.loop.run_in_executor
        name, text = intent.get("name", ""), intent.get("text", "")
        if not self.whatsapp.window():
            return await self.speak("WhatsApp isn't open, so I can't message anyone. Open WhatsApp and ask me again.")
        if intent.get("typed"):  # "send message": the words already in the box
            try:
                got = await asyncio.wait_for(self.on_ui(self.whatsapp.read), 20)
                _, draft = await self.on_ui(self.whatsapp.box_state)
            except Exception as exc:
                print(f"WhatsApp box: {exc!r}", flush=True)
                got, draft = None, ""
            to = got[1][0] if got and got[1] else ""
            if draft.strip() and to:
                self.wa_draft, self.wa_yours = (time.time(), to, draft.strip()), True
                return await self.speak(f"To {to}: {draft.strip()[:200]}. Should I send it?",
                                        show=f"To {to}:\n{draft.strip()}\n\nSay \u201cyes\u201d to send or \u201cno\u201d to delete it.")
        if name in self.tasks.THEM:
            name = await self.wa_who(name)
        if not name:
            self.wa_ask = (time.time(), {"name": "", "text": text})
            return await self.speak("Who should I message?")
        if not text:
            self.wa_ask = (time.time(), {"name": name, "text": ""})
            return await self.speak(f"What should I say to {name}?")
        self.post("reply", f"Opening {name} on WhatsApp\u2026", True)
        try:
            got = await asyncio.wait_for(self.on_ui(self.whatsapp.open_named, name), 25)
        except Exception as exc:
            print(f"WhatsApp send: {exc!r}", flush=True)
            got = None
        if got is None:
            return await self.speak("I couldn't reach WhatsApp just now. Try again in a moment.")
        chat, _ = got
        if chat is None:
            tries = intent.get("tries", 0) + 1
            if tries > 2:
                return await self.speak(f"I couldn't find {name} either. Open their chat once, and ask me again.")
            self.wa_ask = (time.time(), {"name": "", "text": text, "tries": tries})  # keep what to say
            return await self.speak(f"I couldn't find {name} in your recent chats. Say the name again, or open the chat "
                                    "and say, here.")
        self.wa_about = (time.time(), chat["name"])
        why = await self.wa_write(text)
        if why:
            return await self.speak(f"I opened {chat['name']}, but {why} So I didn't write anything. Click "
                                    "WhatsApp once and ask me again.")
        self.wa_draft, self.wa_yours = (time.time(), chat["name"], text), False
        print(f"WhatsApp draft for a chat ({len(text)} characters): in the box", flush=True)
        return await self.speak(f"I've written to {chat['name']}: {text}. Should I send it?",
                                show=f"To {chat['name']}:\n{text}\n\nSay \u201cyes\u201d to send or \u201cno\u201d to delete it.")

    async def wa_write(self, text: str) -> str:
        """Put text in the open chat's message box, checking every step. Returns "" or what went wrong, as a
        sentence. Keys only ever go to WhatsApp: if it isn't in front, nothing is typed."""
        import win32gui
        c, run = self.computer, self.loop.run_in_executor
        hwnd = self.whatsapp.window()
        if not hwnd:
            return "WhatsApp closed."
        why = ""
        for attempt in range(3):
            if attempt:
                await asyncio.sleep(0.6)  # WhatsApp may still be drawing the chat it just opened
            if not (await run(None, c.bring, hwnd) or self.whatsapp.in_front()):
                why = "Windows wouldn't let me bring WhatsApp to the front."
                print(f"WhatsApp write, try {attempt + 1}: not in front", flush=True)
                continue
            await asyncio.sleep(0.25)
            await self.on_ui(self.whatsapp.focus_box)
            await asyncio.sleep(0.2)
            here, had = await self.on_ui(self.whatsapp.box_state)
            if not here:
                why = "I couldn't put the cursor in the message box."
                print(f"WhatsApp write, try {attempt + 1}: cursor not in the box", flush=True)
                continue
            if not self.whatsapp.in_front():
                why = "another window came in front."
                continue
            if had.strip():
                await run(None, c.press, ["ctrl", "a"])  # replace an old draft
            await run(None, c.type_text, text)
            await asyncio.sleep(0.35)
            here, now = await self.on_ui(self.whatsapp.box_state)
            if text[:20].strip().lower() in now.lower():
                return ""
            why = "the text didn't show up in the message box."
            print(f"WhatsApp write, try {attempt + 1}: text not in the box after pasting "
                  f"(keys go to {self.whatsapp.keys_go_to()})", flush=True)
        return why

    async def wa_send_now(self, name: str, text: str):
        import win32gui
        c, run = self.computer, self.loop.run_in_executor
        hwnd = self.whatsapp.window()
        if not hwnd:
            return await self.speak("WhatsApp closed, so I couldn't send it.")
        here, now = False, ""
        if self.whatsapp.in_front() or await run(None, c.bring, hwnd):
            await asyncio.sleep(0.25)
            await self.on_ui(self.whatsapp.focus_box)
            await asyncio.sleep(0.15)
            here, now = await self.on_ui(self.whatsapp.box_state)
        if not here or text[:20].strip().lower() not in now.lower():  # the draft went missing: write it again
            print(f"WhatsApp send: draft {'missing' if here else 'not reachable'}, writing it again", flush=True)
            if why := await self.wa_write(text):
                return await self.speak(f"I couldn't send it: {why} Nothing was sent.")
        if not self.whatsapp.in_front():  # Enter only ever goes to WhatsApp
            return await self.speak("WhatsApp went behind another window, so I didn't press send.")
        for attempt in range(3):
            await run(None, c.press, ["enter"])
            print(f"WhatsApp send: pressed enter (keys go to {self.whatsapp.keys_go_to()})", flush=True)
            await asyncio.sleep(1.2)
            _, left = await self.on_ui(self.whatsapp.box_state)
            if text[:20].strip().lower() not in left.lower():
                last = await self.on_ui(self.whatsapp.last_sent)
                words = re.findall(r"\w+", text.lower())[:4]
                if last and all(w in last.lower() for w in words):
                    self.post("mood", "happy")
                    return await self.done(f"Sent to {name}")
                break
            # The message is still in the box, so Enter never reached it and it's safe to press it again
            print("WhatsApp send: the message is still in the box", flush=True)
            if attempt == 2:
                return await self.speak("WhatsApp didn't take the Enter key. Your message is still in the box, not sent.")
            await self.on_ui(self.whatsapp.focus_box)
            await asyncio.sleep(0.3)
            if not self.whatsapp.in_front():
                return await self.speak("WhatsApp went behind another window, so I didn't press send.")
        return await self.speak(f"I pressed send, but I can't see it in the chat yet. Please check {name} on WhatsApp.")

    async def wa_discard(self, name: str):
        c, run = self.computer, self.loop.run_in_executor
        hwnd = self.whatsapp.window()
        if hwnd:
            await run(None, c.bring, hwnd)
            await asyncio.sleep(0.3)
            if await self.on_ui(self.whatsapp.focus_box):
                await run(None, c.press, ["ctrl", "a"])
                await run(None, c.press, ["backspace"])
        return await self.speak("Okay, I didn't send it, and I cleared the message box.")

    # What you saw ---------------------------------------------------------------------------------

    async def recall_seen(self, intent: dict):
        today = date.today()
        first = today - timedelta(days=1) if intent["day"] else today - timedelta(days=7)
        last = first if intent["day"] else today
        self.post("reply", "Looking through your day\u2026", True)
        qvec = None
        try:
            v = (await self.watch.embed(self.http, [intent["query"]], "search_query"))[0]
            qvec = np.asarray(v, dtype=np.float32)
            qvec = qvec / (np.linalg.norm(qvec) or 1)
        except Exception as exc:
            print(f"Query embedding: {exc!r}", flush=True)
        hits = await self.loop.run_in_executor(None, lambda: self.glimpses.search(
            intent["query"], first, last, qvec, intent.get("app", ""), 4))
        if not hits:
            off = "" if self.watching["on"] else " I wasn't watching your screen, though."
            return await self.speak(f"I didn't see anything about {intent['query']}.{off}")
        now = datetime.now()
        notes = "\n".join(f"[{self.tasks.show_when(datetime.fromtimestamp(g['t']), now)}, {g['app']}"
                          f"{' ' + g['site'] if g['site'] else ''}] {g['title'][:90]}: "
                          f"{self.watch.snippet(g, intent['query'])}" for g in hits)
        messages = [{"role": "system", "content": "You are Maya, a voice helper; your words are spoken aloud. Below is "
                     "what the user had on their screen. Answer their question in one or two short sentences: which "
                     "one it was, and where and when they saw it. No lists or markdown. If none fits, say so."},
                    {"role": "user", "content": f"{notes[:1500]}\n\nQuestion: {intent['query']}"}]
        self.seen_hits = [{"title": g["title"], "url": g.get("url", ""), "app": g["app"], "shot": ""} for g in hits]
        self.seen_at = time.time()
        show = "\n".join(f"{n + 1}. {g['title'][:60]} \u00b7 "
                         f"{self.tasks.show_when(datetime.fromtimestamp(g['t']), now)}" for n, g in enumerate(hits))
        said = await self.think_aloud(messages, 100)
        self.post("reply", show + "\n\nSay \u201copen it\u201d or \u201copen the second one\u201d.", True)
        return said

    async def recall_at(self, intent: dict):
        m = re.search(r"(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?|\b(noon|midnight|morning|afternoon|evening|lunch)\b",
                      self.tasks.digits(intent["when"]))
        now = datetime.now()
        day = now.date() - timedelta(days=intent["day"])
        if not m:
            return await self.speak("Tell me a time, like, what was I doing at three p.m.")
        if m[4]:
            h, mi = {"noon": 12, "midnight": 0, "morning": 10, "afternoon": 15, "evening": 19, "lunch": 13}[m[4]], 0
        else:
            h, mi = int(m[1]) % 24, int(m[2] or 0)
            if m[3] == "pm" and h < 12:
                h += 12
            elif not m[3] and h < 8:
                h += 12  # "at 3" in a working day is 3 pm
        moment = datetime.combine(day, datetime.min.time()).replace(hour=h, minute=mi)
        seen = await self.loop.run_in_executor(None, self.glimpses.at, moment, 20)
        spans = [s for s in self.activity.spans_for(day, day) if s["s"] - 1200 <= moment.timestamp() <= s["e"] + 1200]
        if not seen and not spans:
            return await self.speak(f"I don't have anything from around {moment.strftime('%I:%M %p').lstrip('0')}.")
        titles = Counter(g["title"] for g in seen) + Counter(s["title"] for s in spans if s.get("title"))
        apps = Counter(g["app"] for g in seen) + Counter(s["app"] for s in spans)
        notes = "Apps: " + ", ".join(a for a, _ in apps.most_common(4)) + "\nWindows: " + \
            "; ".join(t[:80] for t, _ in titles.most_common(6))
        messages = [{"role": "system", "content": "You are Maya, a voice helper; your words are spoken aloud. In one or "
                     "two short sentences, tell the user what they were doing at that time, from the apps and windows "
                     "below. No lists or markdown."},
                    {"role": "user", "content": f"Around {moment:%I:%M %p}:\n{notes}"}]
        return await self.think_aloud(messages, 90)

    # What Maya knows about you ------------------------------------------------------------------

    async def about_me(self, intent: dict):
        if intent.get("learn"):
            self.post("reply", "Learning from today\u2026", True)
            added = await self.learn_about_you(date.today(), force=True)
            return await self.speak(f"Okay, I learned {len(added)} new things about you today." if added else
                                    "I didn't find anything new about you today.")
        if intent.get("open"):
            if not self.aboutme.FILE.exists():
                self.aboutme.write(self.aboutme.read(), self.args.name)
            subprocess.Popen(["notepad.exe", str(self.aboutme.FILE)])
            return await self.speak("Here's what I know about you. Change or delete anything you like, and save.")
        facts = self.aboutme.facts()
        mem = [self.yours(f["text"]) for f in self.memory.all()]
        if not facts and not mem:
            return await self.speak("I'm still getting to know you. Each night I write down what I learned from your "
                                    "day. Ask me again tomorrow.")
        said = ["Here's some of what I know about you."] + [f"{f.rstrip('.')}." for f in facts[:5]]
        if mem:
            said.append(f"And you told me {self.tasks.spoken_list(mem[:2])}.")
        await self.speak(said, show="\n".join(f"\u2022 {f}" for f in facts + mem)[:900] +
                         "\n\nSay \u201copen my profile\u201d to edit it.")

    # Reminders --------------------------------------------------------------------------------

    async def keep_time(self):
        """Check the reminders every second. One that came due while the overlay was off goes off now."""
        tasks, last = self.tasks, datetime.now()
        while True:
            now = datetime.now()
            if now - last > SLEPT:  # the clock jumped: the laptop was asleep
                print(f"Woke up after {now - last}.", flush=True)
                await self.after_sleep()
                now = datetime.now()
            last = now
            due = self.reminders.due(now)
            if due and not (self.session and not self.session.done()):
                r = due[0]
                self.reminders.remove([r["id"]])
                late = (now - datetime.fromisoformat(r["due"])).total_seconds()
                say, show = tasks.reminder_words(r, late)
                self.fired, self.fired_at = r, time.time()
                self.post("card", show, ("Missed at " if late > 120 else "Due ") +
                          datetime.fromisoformat(r["due"]).strftime("%I:%M %p").lstrip("0"))
                self.post("reminders", len(self.reminders.upcoming()))
                print(f"Reminder: {show}", flush=True)
                if not self.on_call():
                    self.session = asyncio.ensure_future(self.converse(intro=say))
            await asyncio.sleep(1)

    async def after_sleep(self):
        """Wait until you have unlocked the laptop, then say welcome back."""
        await self.end_session()
        for _ in range(3600):
            if unlocked():
                break
            await asyncio.sleep(1)
        else:
            return  # an hour at the lock screen: you didn't come back
        await asyncio.sleep(2)  # let the desktop settle
        await self.welcome(back=True)

    async def snooze(self, text: str = "", minutes: int = 10):
        tasks, now = self.tasks, datetime.now()
        if not self.fired:
            return
        due, _ = tasks.when(tasks.digits(tasks.clean(text)), now) if text else (None, [])
        r = self.fired
        plan = {"due": due or now + timedelta(minutes=minutes), "task": r["task"], "link": r["link"],
                "timer": "timer" in r and not r["task"]}
        self.reminders.add(plan, now)
        self.fired = None
        self.post("card_clear")
        self.post("reminders", len(self.reminders.upcoming()))
        if text or self.state != "sleeping":
            await self.speak(f"Okay, I'll remind you again {tasks.say_when(plan['due'], now)}.")

    async def snooze_button(self):
        await self.end_session()
        await self.snooze()
        self.post("reply", "Snoozed for 10 minutes.", True)

    async def dismiss(self, say: bool = False):
        self.fired = None
        self.post("card_clear")
        if say:
            await self.speak("Great.")
        else:
            await self.end_session()

    async def show_todo(self):
        items = self.todo.open_items() if self.ready else []
        text = "\n".join(f"\u2022 {i['text'][:1].upper()}{i['text'][1:]}" for i in items[:12])
        self.post("show", "Tasks", text or "No tasks yet. Say \u201cnote down my tasks\u201d.")

    async def show_saved(self):
        if not self.ready:
            return
        now, items = datetime.now(), self.saved.all()
        text = "\n".join(f"{n + 1}. {self.later.label(i)}  \u00b7 {self.tasks.show_when(datetime.fromisoformat(i['when']), now)}"
                         for n, i in enumerate(items[:10]))
        self.seen_hits = [{"title": i["title"], "url": i["url"], "app": i["app"], "shot": i.get("shot", "")}
                          for i in items[:10]]
        self.seen_at = time.time()
        self.post("show", "Saved for later", text or "Nothing saved yet. Press Ctrl+Alt+S on any window, or say "
                                                   "\u201csave this for later\u201d.")

    async def set_watching(self, on: bool):
        if self.ready:
            self.watching["on"], self.watching["paused_until"] = bool(on), 0
            self.post("watching", bool(on))
            self.post("note", "Watching your screen to help you. I skip passwords, banking and private windows."
                      if on else "Stopped watching your screen.")

    async def set_keep_voice(self, on: bool):
        if self.ready:
            self.watching["keep_voice"] = bool(on)
            self.post("keep_voice", bool(on))
            self.post("note", "I'll keep your last 20 requests on this computer, to tune my hearing to your voice."
                      if on else "I won't keep your recordings any more. Say \u201cdelete my recordings\u201d to "
                      "remove the ones I have.")

    async def clear_voice(self):
        if self.ready:
            n = await self.loop.run_in_executor(None, self.voicelog.clear)
            self.post("note", f"Deleted {n} recording{'s' if n != 1 else ''}." if n else "There were no recordings.")

    async def voice_log(self, intent: dict):
        how = intent["how"]
        if how == "clear":
            n = await self.loop.run_in_executor(None, self.voicelog.clear)
            return await self.speak(f"Done. I deleted {num2words(n)} recording{'s' if n != 1 else ''}." if n else
                                    "There weren't any recordings to delete.")
        self.watching["keep_voice"] = how == "on"
        self.post("keep_voice", how == "on")
        if how == "on":
            return await self.speak("Okay. I'll keep your last twenty requests on this computer, so my hearing can "
                                    "be tuned to your voice.")
        return await self.speak("Okay, I've stopped keeping your recordings. The ones I have are still here until "
                                "you say delete my recordings.")

    async def open_about_me(self):
        if self.ready:
            if not self.aboutme.FILE.exists():
                self.aboutme.write(self.aboutme.read(), self.args.name)
            subprocess.Popen(["notepad.exe", str(self.aboutme.FILE)])

    async def show_reminders(self):
        tasks, now = self.tasks, datetime.now()
        items = self.reminders.upcoming() if self.ready else []
        text = "\n".join(f"{(r['task'] or 'Timer')[:1].upper()}{(r['task'] or 'Timer')[1:]}, "
                         f"{tasks.show_when(datetime.fromisoformat(r['due']), now)}" for r in items[:8])
        self.post("show", "Reminders", text or "No reminders yet. Say \u201cremind me in ten minutes to stretch.\u201d")


def unlocked() -> bool:
    """False while the lock screen or sign-in screen is up."""
    user32 = ctypes.windll.user32
    user32.OpenInputDesktop.restype = ctypes.c_void_p
    desk = user32.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_SWITCHDESKTOP
    if not desk:
        return False
    user32.CloseDesktop(ctypes.c_void_p(desk))
    return True


# ---- The window ------------------------------------------------------------------------

def work_area():
    rect = ctypes.wintypes.RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0)  # SPI_GETWORKAREA
    return rect.left, rect.top, rect.right, rect.bottom


class Window:
    WIDTH, ORB = 380, 64
    STATUS = {"loading": "Waking up", "listening": "Listening", "hearing": "Listening", "thinking": "Thinking",
              "speaking": "Speaking", "sleeping": ""}

    def __init__(self, brain: Brain, events: queue.Queue):
        self.brain, self.events = brain, events
        self.root = root = tk.Tk()
        root.withdraw()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=AMBER)
        root.title("Maya")
        self.s = s = root.winfo_fpixels("1i") / 96
        self.px = lambda v: int(round(v * s))
        self.open = False
        self.card = False
        self.collapse_at = None
        self.level = self.phase = 0.0
        self.last = time.perf_counter()
        self.state = "loading"
        self.dragged = None
        self.text_font = ("Candara", 12)
        self.recording = False
        self.watching = False  # watch mode: a small green dot on Maya, and "Watching" when she's quiet
        left, top, right, bottom = work_area()
        self.anchor = [right - self.px(20), bottom - self.px(20)]  # the window's bottom-right corner

        self.canvas = tk.Canvas(root, bg=AMBER, highlightthickness=0, bd=0, cursor="hand2")
        self.picture, self.photo, self.drawn = self.canvas.create_image(0, 0, anchor="nw"), None, None
        from face import Face
        self.face = Face(still=not animations_on())
        self.panel = tk.Frame(root, bg=AMBER)
        top_row = tk.Frame(self.panel, bg=AMBER)
        top_row.pack(fill="x")
        self.status = tk.Label(top_row, text="", bg=AMBER, fg=BURNT, font=("Candara", 13, "bold"), anchor="w")
        self.status.pack(side="left")
        close = tk.Label(top_row, text="\u2715", bg=AMBER, fg=BURNT, font=("Segoe UI", 11), cursor="hand2",
                         padx=self.px(6))
        close.pack(side="right")
        close.bind("<Button-1>", lambda e: self.hide())
        wrap = self.px(self.WIDTH - 36)
        self.heard = tk.Label(self.panel, text="", bg=AMBER, fg=BURNT_SOFT, font=("Candara", 11, "italic"),
                              anchor="w", justify="left", wraplength=wrap)
        self.reply = tk.Label(self.panel, text="", bg=AMBER, fg=BURNT, font=self.text_font, anchor="w",
                              justify="left", wraplength=wrap)
        self.heard.pack(fill="x", pady=(self.px(2), 0))
        self.reply.pack(fill="x", pady=(self.px(2), self.px(6)))
        self.buttons = tk.Frame(self.panel, bg=AMBER)
        self.button(self.buttons, "Done", lambda: brain.call("dismiss"), solid=True).pack(side="left")
        self.button(self.buttons, "Snooze 10 minutes", lambda: brain.call("snooze_button")).pack(
            side="left", padx=(self.px(8), 0))
        self.entry = tk.Entry(self.panel, bg=SALT, fg=BURNT, insertbackground=BURNT, relief="flat",
                              font=("Candara", 12), highlightthickness=self.px(2), highlightcolor=BURNT,
                              highlightbackground=AMBER_DEEP)
        self.entry.pack(fill="x", ipady=self.px(4))
        self.placeholder = "Type a request, then press Enter"
        self.entry.insert(0, self.placeholder)
        self.entry.configure(fg=BURNT_SOFT)
        self.entry.bind("<FocusIn>", self.entry_focus)
        self.entry.bind("<FocusOut>", self.entry_blur)
        self.entry.bind("<Button-1>", self.entry_click)
        self.entry.bind("<Return>", self.send)
        self.entry.bind("<Escape>", lambda e: self.hide())
        self.hint = tk.Label(self.panel, text="Double-tap Ctrl to talk. Right-click for more.", bg=AMBER,
                             fg=BURNT_SOFT, font=("Candara", 10), anchor="w")
        self.hint.pack(fill="x", pady=(self.px(4), 0))

        self.menu = tk.Menu(root, tearoff=0, bg=SALT, fg=BURNT, activebackground=BURNT, activeforeground=SALT,
                            font=("Candara", 11))
        self.menu.add_command(label="Show tasks", command=lambda: brain.call("show_todo"))
        self.menu.add_command(label="Show reminders", command=lambda: brain.call("show_reminders"))
        self.menu.add_command(label="Save this for later  (Ctrl+Alt+S)", command=lambda: brain.call("save_now"))
        self.menu.add_command(label="Show saved for later", command=lambda: brain.call("show_saved"))
        self.watch_var = tk.BooleanVar(value=False)
        self.menu.add_checkbutton(label="Watch my screen", variable=self.watch_var,
                                  command=lambda: brain.call("set_watching", self.watch_var.get()))
        self.menu.add_command(label="What Maya knows about me…", command=lambda: brain.call("open_about_me"))
        self.voice_var = tk.BooleanVar(value=False)
        self.menu.add_checkbutton(label="Keep my last 20 recordings", variable=self.voice_var,
                                  command=lambda: brain.call("set_keep_voice", self.voice_var.get()))
        self.menu.add_command(label="Delete my recordings", command=lambda: brain.call("clear_voice"))
        self.menu.add_command(label="Edit my words\u2026", command=lambda: os.startfile(ROOT / "words.txt"))
        self.menu.add_command(label="Open the call and podcast page",
                              command=lambda: os.startfile(f"http://127.0.0.1:{brain.args.port}/"))
        self.startup = tk.BooleanVar(value=startup_link().exists())
        self.menu.add_checkbutton(label="Start with Windows", variable=self.startup, command=self.toggle_startup)
        self.menu.add_separator()
        self.menu.add_command(label="Quit Maya", command=self.quit)
        for widget in (root, self.canvas, self.panel, self.status, self.heard, self.reply, self.hint, top_row):
            widget.bind("<Button-3>", lambda e: self.menu.tk_popup(e.x_root, e.y_root))
        for widget in (self.canvas, self.status, top_row):
            widget.bind("<ButtonPress-1>", self.press)
            widget.bind("<B1-Motion>", self.drag)
            widget.bind("<ButtonRelease-1>", self.release)

        self.layout(opened=False)
        root.deiconify()
        root.update_idletasks()
        self.round_corners()
        root.after(30, self.tick)

    def button(self, parent, text, command, solid=False):
        return tk.Button(parent, text=text, command=command, relief="flat", bd=0, cursor="hand2",
                         font=("Candara", 11, "bold"), padx=self.px(14), pady=self.px(3),
                         bg=BURNT if solid else AMBER_DEEP, fg=SALT if solid else BURNT,
                         activebackground=BURNT_SOFT, activeforeground=SALT)

    def round_corners(self):
        """Windows 11 draws smooth rounded corners and a thin burnt border for us."""
        try:
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            dwm = ctypes.windll.dwmapi
            dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(ctypes.c_int(2)), 4)  # round corners
            dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(ctypes.c_int(0x0007146A)), 4)  # border: #6a2a0c
        except Exception:
            pass

    # Shape and place --------------------------------------------------------------------

    def layout(self, opened: bool):
        self.open = opened
        px = self.px
        if opened:
            self.canvas.configure(width=px(self.WIDTH - 32), height=px(64))
            self.canvas.pack_forget()
            self.canvas.pack(fill="x", padx=px(16), pady=(px(12), 0))
            self.panel.pack(fill="both", padx=px(16), pady=(px(4), px(14)))
            self.root.update_idletasks()
            w, h = px(self.WIDTH), self.root.winfo_reqheight()
        else:
            self.panel.pack_forget()
            self.canvas.pack_forget()
            self.canvas.configure(width=px(self.ORB - 12), height=px(self.ORB - 12))
            self.canvas.pack(padx=px(6), pady=px(6))
            w = h = px(self.ORB)
        self.size = (w, h)
        self.place()

    def place(self):
        w, h = self.size
        left, top, right, bottom = work_area()
        x = min(max(self.anchor[0] - w, left), right - w)
        y = min(max(self.anchor[1] - h, top), bottom - h)
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def refit(self):
        if self.open:
            self.root.update_idletasks()
            self.size = (self.px(self.WIDTH), self.root.winfo_reqheight())
            self.place()

    def show(self):
        self.collapse_at = None
        if not self.open:
            self.layout(opened=True)

    def hide(self):
        self.brain.call("sleep")
        if self.card:
            self.brain.call("dismiss")
        self.card = False
        self.buttons.pack_forget()
        self.layout(opened=False)

    # Mouse and keys ------------------------------------------------------------------------

    def press(self, e):
        self.dragged = (e.x_root, e.y_root, list(self.anchor), False)

    def drag(self, e):
        if not self.dragged:
            return
        x0, y0, anchor, _ = self.dragged
        dx, dy = e.x_root - x0, e.y_root - y0
        if abs(dx) + abs(dy) > 4:
            self.dragged = (x0, y0, anchor, True)
            self.anchor = [anchor[0] + dx, anchor[1] + dy]
            self.place()

    def release(self, e):
        moved = self.dragged and self.dragged[3]
        self.dragged = None
        if not moved and not self.open:
            self.wake()

    def wake(self):
        self.show()
        self.brain.call("wake")

    def entry_click(self, e):
        self.root.focus_force()  # the window doesn't take the keyboard until you click in it
        self.entry.focus_set()

    def entry_focus(self, e):
        if self.entry.get() == self.placeholder:
            self.entry.delete(0, "end")
            self.entry.configure(fg=BURNT)

    def entry_blur(self, e):
        if not self.entry.get():
            self.entry.insert(0, self.placeholder)
            self.entry.configure(fg=BURNT_SOFT)

    def send(self, e=None):
        text = self.entry.get().strip()
        if text and text != self.placeholder:
            self.entry.delete(0, "end")
            self.brain.call("typed", text)

    def toggle_startup(self):
        link = startup_link()
        if self.startup.get():
            import win32com.client
            shortcut = win32com.client.Dispatch("WScript.Shell").CreateShortcut(str(link))
            shortcut.TargetPath = str(Path(sys.executable).with_name("pythonw.exe"))
            name = f' --name "{self.brain.args.name}"' if self.brain.args.name else ""
            shortcut.Arguments = f'"{ROOT / "overlay.py"}" --welcome{name}'
            shortcut.WorkingDirectory = str(ROOT)
            shortcut.Description = "Maya, the voice helper on your desktop"
            shortcut.Save()
        elif link.exists():
            link.unlink()

    def quit(self):
        self.root.withdraw()
        if self.brain.loop:
            future = asyncio.run_coroutine_threadsafe(self.brain.close(), self.brain.loop)
            try:
                future.result(timeout=5)
            except Exception:
                pass
        os._exit(0)  # the GPU libraries can crash on a normal exit

    # Messages from the brain and the keyboard, and drawing -------------------------------------

    def handle(self, kind, *data):
        if kind == "save":
            self.brain.call("save_now")
        elif kind == "keep_voice":
            self.voice_var.set(bool(data[0]))
        elif kind == "watching":
            self.watching = data[0]
            self.watch_var.set(bool(data[0]))
            if self.state == "sleeping" and not self.card and not self.recording:
                self.status.configure(text="Watching" if data[0] else "")
        elif kind == "suggest":  # a quiet suggestion: shown, not spoken
            self.face.react("happy")
            self.show()
            self.status.configure(text="A suggestion")
            self.heard.configure(text="")
            self.reply.configure(text=data[0], font=self.text_font, fg=BURNT)
            self.refit()
            self.collapse_at = time.monotonic() + 20
        elif kind == "wake":
            self.wake()
        elif kind == "state":
            self.state = data[0]
            if data[0] != "sleeping" or not self.card:
                self.status.configure(text="Reminder" if self.card and data[0] == "sleeping"
                                      else self.STATUS.get(data[0], "") or ("Taking notes" if self.recording else
                                                                  "Watching" if self.watching else ""))
            if data[0] == "sleeping":
                self.collapse_at = time.monotonic() + 6
            elif data[0] != "loading":
                self.show()
        elif kind == "hello":
            if not self.card:
                self.heard.configure(text="")
                self.reply.configure(text=data[0], font=("Candara", 11), fg=BURNT_SOFT)
                self.refit()
        elif kind == "heard":
            self.show()
            self.heard.configure(text=data[0])
            self.reply.configure(text="")
            self.refit()
        elif kind == "reply":
            text, fresh = data[0], data[1] if len(data) > 1 else False
            self.reply.configure(text=text, font=self.text_font, fg=BURNT)
            self.refit()
        elif kind == "recording":
            self.recording = data[0]
            if self.state == "sleeping" and not self.card:
                self.status.configure(text="Taking notes" if data[0] else "")
        elif kind == "mood":
            self.face.react(data[0])
        elif kind == "card":
            self.face.react("alert")
            self.card = True
            self.show()
            self.status.configure(text="Reminder")
            self.heard.configure(text=data[1])
            self.reply.configure(text=data[0], font=("Candara", 16, "bold"), fg=BURNT)
            self.buttons.pack(fill="x", before=self.entry, pady=(0, self.px(10)))
            self.refit()
        elif kind == "card_clear":
            self.card = False
            self.buttons.pack_forget()
            self.reply.configure(font=self.text_font)
            self.refit()
        elif kind == "show":
            self.show()
            self.status.configure(text=data[0])
            self.heard.configure(text="")
            self.reply.configure(text=data[1], font=self.text_font)
            self.refit()
            self.collapse_at = time.monotonic() + 15
        elif kind == "note":
            self.show()
            self.reply.configure(text=data[0], font=self.text_font)
            self.refit()
            self.collapse_at = time.monotonic() + 6
        elif kind == "fatal":
            self.show()
            self.status.configure(text="Maya couldn't start")
            self.heard.configure(text="")
            self.reply.configure(text=data[0].replace("Maya couldn't start: ", ""))
            self.refit()

    def tick(self):
        try:
            while True:
                self.handle(*self.events.get_nowait())
        except queue.Empty:
            pass
        now = time.perf_counter()
        dt, self.last = min(0.05, now - self.last), now
        if self.collapse_at and time.monotonic() > self.collapse_at and not self.card:
            x, y = self.root.winfo_pointerxy()
            inside = self.root.winfo_containing(x, y) is not None
            typing = self.root.focus_get() == self.entry and self.entry.get() not in ("", self.placeholder)
            if inside or typing or self.state != "sleeping":
                self.collapse_at = time.monotonic() + 3
            else:
                self.collapse_at = None
                self.layout(opened=False)
        if self.brain.computer and (w := self.brain.computer.foreground()):
            self.brain.target = w  # the last app you used: what "this" means, even after you click Maya
        self.draw(dt)
        self.root.after(90 if self.face.asleep and not self.open else 33, self.tick)

    def draw(self, dt):
        """Maya and her caramel strand. The strand stretches with your voice and with hers."""
        target = self.brain.level()
        self.level += (target - self.level) * min(1, dt * (18 if target > self.level else 5))
        speed = 3.2 if self.state == "thinking" else 1.6 if self.state == "loading" else 0.8 + self.level * 4
        if self.open and not self.face.still:
            self.phase += dt * speed
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        if w < 4:
            return
        # Where she is on screen, where your mouse is, and how long you've been away
        fx = self.canvas.winfo_rootx() + (h / 2 if self.open else w / 2)
        fy = self.canvas.winfo_rooty() + h / 2
        mx, my = self.root.winfo_pointerxy()
        toward = ((mx - fx) / self.px(300), (my - fy) / self.px(300))
        wx, wy = self.root.winfo_rootx(), self.root.winfo_rooty()
        hover = wx <= mx < wx + self.size[0] and wy <= my < wy + self.size[1]
        self.face.step(dt, self.state, self.level, toward, idle_seconds(), hover)

        from PIL import Image, ImageDraw, ImageTk
        k = 3  # drawn three times larger, then shrunk, for smooth edges
        image = Image.new("RGB", (w * k, h * k), AMBER)
        pen = ImageDraw.Draw(image)
        if self.open:
            start = h * 0.5  # the strand starts behind her, as if it came from her
            level = self.level
            xs = [start + (w - start) * i / 48 for i in range(49)] + [w + 8]

            def y(t):
                return h * 0.55 + math.sin(math.pi * t) * h * (0.14 + level * 0.26) * (
                    math.sin(t * 7 + self.phase * 1.3) * 0.65 + math.sin(t * 15 - self.phase * 2.1) * 0.35)

            def thick(t):
                return h * (0.07 + level * 0.045) * (1 + 0.45 * math.sin(t * 11 - self.phase))

            for color, (top, bottom) in zip(STRAND, ((1, 1), (0.78, 0.35), (0.62, -0.38))):
                ts = [(x - start) / (w - start) for x in xs]
                points = [(x * k, (y(t) - thick(t) * top) * k) for x, t in zip(xs, ts)]
                points += [(x * k, (y(t) + thick(t) * bottom) * k) for x, t in zip(reversed(xs), reversed(ts))]
                pen.polygon(points, fill=color)
            self.face.paint(pen, h * 0.5, h * 0.56, h * 0.3, k, self.level)
        else:
            self.face.paint(pen, w / 2, h * 0.58, h * 0.33, k, self.level)
        if self.watching:  # a small green dot: Maya is watching your screen
            cx, cy, r = (h * 0.86 if self.open else w * 0.84), h * 0.2, h * 0.07
            pen.ellipse([(cx - r) * k, (cy - r) * k, (cx + r) * k, (cy + r) * k], fill="#3E9B57", outline=AMBER,
                        width=max(1, int(k * h * 0.02)))
        image = image.reduce(k)
        if self.photo is None or (self.photo.width(), self.photo.height()) != (w, h):
            self.photo = ImageTk.PhotoImage(image)
            self.canvas.itemconfigure(self.picture, image=self.photo)
        else:
            self.photo.paste(image)


def idle_seconds() -> float:
    """How long since you last typed or moved the mouse."""
    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
    info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    return ((ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000


def animations_on() -> bool:
    """Windows' own "Animation effects" setting: when it is off, Maya keeps still."""
    on = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)  # SPI_GETCLIENTAREAANIMATION
    return bool(on.value)


def startup_link() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup/Caramel overlay.lnk"


def watch_keyboard(events: queue.Queue):
    """Start hotkey.py, and pass on each double tap of Ctrl."""
    exe = Path(sys.executable)
    exe = exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe
    child = subprocess.Popen([str(exe), "-u", str(ROOT / "hotkey.py"), str(os.getpid())],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    for line in child.stdout:
        if line.strip() == "save":
            events.put(("save",))
        elif line.strip() == "wake":
            events.put(("wake",))
        else:
            print(f"keyboard watcher: {line.strip()}", flush=True)


def vision_model(wanted: str) -> str:
    """The vision model to use: the one asked for if Ollama has it, else the older one Maya used before."""
    import urllib.request
    from assistant import OLLAMA
    try:
        with urllib.request.urlopen(f"{OLLAMA}/api/tags", timeout=5) as res:
            have = {m["name"] for m in json.loads(res.read())["models"]}
    except Exception:
        return wanted  # Ollama isn't up yet: ask for it anyway
    if wanted in have or f"{wanted}:latest" in have:
        return wanted
    for older in ("qwen3.5:2b",):
        if older in have:
            print(f"Vision: {wanted} isn't downloaded, using {older}. Run: ollama pull {wanted}", flush=True)
            return older
    return wanted


def main():
    parser = argparse.ArgumentParser(description="Maya, a voice helper that floats over your screen.")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--model", default="qwen3:1.7b")  # beat qwen2.5:3b on Maya's jobs, 30-45% faster
    # Looking at the screen. On a Calculator test the instruct build of Qwen3-VL 2B found 7 of 7 buttons in
    # 2.5 s each, where qwen3.5:2b found 4 in 9-16 s. Its plain qwen3-vl:2b tag always thinks first: too slow.
    parser.add_argument("--vision-model", default="qwen3-vl:2b-instruct")
    parser.add_argument("--podcast-model", default="qwen3:4b-instruct-2507-q4_K_M")
    parser.add_argument("--mic", default=None, help="Part of the microphone's name. Leave out for the Windows default.")
    parser.add_argument("--welcome", action="store_true", help="Say hello once loaded. The Start with Windows shortcut uses it.")
    parser.add_argument("--name", default="Vedant", help="What Maya calls you.")
    parser.add_argument("--say-name", default="Vedaant", help="Your name spelled the way the voice says it best.")
    args = parser.parse_args()

    log = open(ROOT / "overlay.log", "w", encoding="utf-8", buffering=1)
    if sys.stdout is None or Path(sys.executable).name.lower() == "pythonw.exe":
        sys.stdout = sys.stderr = log
    os.environ["PYTHONUTF8"] = "1"
    args.vision_model = vision_model(args.vision_model)
    print(f"Vision: {args.vision_model}", flush=True)

    kernel = ctypes.windll.kernel32
    kernel.CreateMutexW(None, False, "CaramelOverlay")
    if kernel.GetLastError() == 183:  # ERROR_ALREADY_EXISTS: it is already running
        ctypes.windll.user32.MessageBoxW(None, "Maya is already running. Double-tap Ctrl to talk to her.",
                                         "Maya", 0x40)
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # sharp text on scaled screens
    except Exception:
        pass

    events = queue.Queue()
    brain = Brain(args, lambda *m: events.put(m))
    window = Window(brain, events)
    threading.Thread(target=watch_keyboard, args=(events,), daemon=True).start()
    brain.run()
    try:
        window.root.mainloop()
    finally:
        os._exit(0)


if __name__ == "__main__":
    main()
