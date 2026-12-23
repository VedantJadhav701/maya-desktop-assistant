# Maya, a desktop assistant that runs on your own computer

Maya is a voice assistant that lives in a small window on your Windows desktop. Double-tap **Ctrl**, talk, and she answers in a natural voice. She opens apps, keeps reminders and a task list, clicks and types for you, reads your screen, takes meeting notes, and keeps an eye on WhatsApp for replies you owe.

Everything runs on your machine. Speech, the language model, the voice and the screen reading are all local, and nothing you say or see is sent anywhere. The only exception is when you ask her to look something up on the web.

It was built for, and runs on, a laptop with a 4 GB RTX 3050.

## What she can do

**Talk**
- Double-tap Ctrl to talk. Moving the mouse stops her mid-sentence.
- Natural voice from [Caramel-2](docs/caramel-2.md), with an animated face.
- Answers questions, and looks up news, prices and weather on the web when needed.
- A word list for names she mishears: `Kubernetes: cooper netties, cube or nettie`.

**Do things**
- Open and close apps, set the volume, run keyboard shortcuts.
- Type what you say into any app.
- Click a button by its name, by the text on screen, or by how it looks ("click the gear icon").
- Rewrite or translate the text on your clipboard.
- Find files on your computer by what's in them.
- Run small step-by-step jobs ("open Chrome, then search for…").

**Agent mode: she works the computer for you**
- Say "agent, search YouTube for lofi music", "take over and open Notepad then write hello", or end a request with "by yourself".
- Each step she reads the window in front as a list of its buttons, links and fields, picks the one next step, and does it. The mouse glides along a natural curve with an amber ring around it, and she types at a person's pace.
- In a browser she reads only the web page and the address bar, never the browser's own buttons.
- She asks before anything that sends, deletes, pays, signs in or closes. She never types passwords or codes, and she won't work on banking or password pages.
- Move the mouse or press **Esc** to take over. She also stops after 15 steps, or when she's going in circles.
- It suits short jobs of a few steps. Each step takes a few seconds, because the model runs on the CPU.

**Remember**
- Reminders, a to-do list, and things you ask her to remember about you.
- "Save this for later" (or **Ctrl+Alt+S**) keeps the page, chat or file in front of you, with a thumbnail.
- A private profile, `about_me.md`, that she updates each night from what you worked on. You can read it, edit it, or tell her to forget something.

**Watch, if you turn it on**
- She notes what's on your screen every few seconds, so you can ask "what was that article I was reading yesterday?" or "what was I doing at 3?".
- She offers a quiet suggestion now and then: an error in your editor, or a task that matches what you're doing. At most one every 12 minutes, never during calls, meetings or full-screen apps.
- She pauses by herself on banking, password and private pages, never reads password boxes, and hides anything that looks like a key or token.

**Meetings and your day**
- Records the mic and the computer's sound, transcribes it, and writes notes with decisions and action items.
- Keeps a log of which apps and sites you used, and tells you how your day went.

**WhatsApp** (the Windows app)
- Tells you who's waiting for your reply, skipping "ok" and "thanks".
- Notices meetings people mention.
- Opens a chat or group by name and answers about it: "check the project group, what's left to do?"
- Writes messages: "message Sam that I'll be late", "reply to him that I'm on my way", "message here". "Him" is the
  chat you have open, or the person you last talked about.
- Opens photos: "open the photo", "show me the last photo from Sam", then "previous photo", "next photo", "close the photo".
- She reads every message she writes back to you, with the name of the chat, and sends it only after you say yes.
- It reads through Windows accessibility, the way a screen reader does.

**Look at the screen**
- "Look at my screen" describes what's open, including pictures and charts, using a small vision model.

## How it works

| Part | What it uses |
| --- | --- |
| Speech to text | [Cohere Transcribe 2 Nano](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano) on the CPU, through [transcribe.cpp](https://github.com/handy-computer/transcribe.cpp) (`ears.py`). Whisper `large-v3-turbo` is the backup |
| Voice | Caramel-2, 1.1B parameters, ported from MLX to PyTorch + CUDA (`caramel.py`) |
| Thinking | [Ollama](https://ollama.com) on the CPU: `qwen3:1.7b` for chat and routing, and optionally a small trained model for commands |
| Seeing | `qwen3-vl:2b-instruct` for screenshots (falls back to `qwen3.5:2b`), Windows OCR for text on screen |
| Searching what you saw | `nomic-embed-text` embeddings plus keyword search |
| Controlling Windows | UI Automation, Win32, and OCR word boxes for clicks |

Requests go through fast rules first ("open Chrome", "remind me at 5"), and only fall back to the model when the rules don't match. That keeps common commands instant on a small machine.

## Set it up

You need Windows 10 or 11, an NVIDIA GPU with 4 GB or more, Python 3.11, and [Ollama](https://ollama.com).

1. Install PyTorch with CUDA from [pytorch.org](https://pytorch.org), then the rest:
   ```
   pip install -r requirements.txt
   ```
2. Download the Caramel-2 weights from [Hugging Face](https://huggingface.co/naklecha/caramel-2) into `weights/`.
3. Pull the models:
   ```
   ollama pull qwen3:1.7b
   ollama pull qwen3-vl:2b-instruct
   ollama pull nomic-embed-text
   ```
4. Start Maya:
   ```
   start_overlay.bat --name YourName
   ```
   Right-click her face for the menu, including **Start with Windows**.

`start_overlay.bat` expects a conda environment named `thermo_agent`. Edit the path in it if yours is different.

## Testing what she understands

`tests/cases.jsonl` holds real sentences said to Maya, as Whisper wrote them, with what she should do with
each one (names are made up). Run it before every change:

```
python tests/run_cases.py
```

Cases marked `known` are mistakes she still makes: they're listed, but don't fail the run. Put sentences with
real names in `tests/cases.local.jsonl`, which isn't pushed. With "Keep my last 20 recordings" on,
`python tests/from_recordings.py` drafts new cases from what she heard.

Reminders are read back before they're saved when something about them is unclear: two times in one
sentence, "tomorrow" said after midnight, or a long or odd label. Say yes, no, or a new time.

## Learning from your corrections

Correct her in plain words and she does it right away, and remembers it (`lessons.py`, kept in `lessons.json` on
your computer only):

- "No, I meant close notepad" after "shut notepad": from then on "shut" closes other apps too.
- "That's wrong": she asks what you wanted. "I wasn't talking to you": she leaves that sentence alone.
- "When I say work mode, open VS Code": a phrase of your own.
- "Show my corrections", "forget that correction", "forget everything I taught you".

When she has a guess she may not act on by herself, like closing an app, she asks: "Did you mean, close notepad?" Your
yes does it and teaches her.

If she understood you well the first time, one correction doesn't replace it, as you may have changed your mind; the
second one does. A lesson only swaps the words, so she still asks before sending a message. When you retrain the
command model, `training/make_data.py` adds what you taught her.

## Checking her own work

After opening or closing an app, switching, typing or clicking, she looks at whether it happened: is the window
there, is the text in the box, did anything change? If typed text didn't arrive she tries another way. If something
still isn't right she says so, and a request with several steps stops there instead of going on in the wrong window.
Where an app doesn't let its text be read, she can't tell, and stays quiet.

`python tests/test_lessons.py` and `python tests/test_corrections.py` check the learning, and
`python tests/test_messages.py` plays whole conversations about sending a message, against a pretend WhatsApp.

## Her ears

Cohere Nano replaced Whisper large-v3-turbo in December 2026. Measured on one laptop (i5-12450H), CPU only:

| | Nano | Whisper turbo |
| --- | --- | --- |
| 17 recorded commands, every word right | 12 | 9 |
| Word errors on the same 33 clips of [Indian English](https://huggingface.co/datasets/VoiceArena/MonsoonASR-Open-ASR-leaderboard-en-IN) | 3.0% | 4.6% |
| Time for a command, median | 0.23 s | 8.5 s (about 0.6 s on the GPU) |

It needs three things from `ears.py`: noise too quiet to hear, because in perfect silence it makes up a sentence; clock
times as digits, because it writes "ten thirty"; and a way to tell how sure it is, because it doesn't say. For that,
clips of 4 seconds and more are heard twice, once slightly faster: clear speech gives the same words, a crowd or a film
doesn't. The model (about 530 MB) is downloaded to `models/` the first time. Whisper loads only if Nano fails, or for a
second listen. To use only Whisper, set `MAYA_EARS=large-v3-turbo`. `python tests/test_ears.py` checks all of this.

## Hearing app names

Speech to text can write "Notepad" as "not bad". App names are matched by sound, and words that make no sense get a second
listen by Whisper, with app names and your own words as a hint. The hint isn't always on, because with it Whisper hears
those words in silence. The first time, Whisper only starts loading, so the second listen works from the next time on. `python tests/test_listening.py` checks it.

## Acting while you're still talking

Say "open notepad and type we'll meet at ten" and Notepad opens at the "and", while you finish the sentence. After
about a second of speech Maya takes a first look at the words so far. Only opening an app you clearly named is done
early, because it's harmless; typing, sending and closing always wait for the whole sentence. The idea comes from
[OpenDive](https://github.com/sahilmahendrakar/opendive), a voice assistant for the Mac.
`python tests/test_headstart.py` checks it.

## Fitting on a 4 GB graphics card

Her voice has the graphics card to itself until Whisper is needed. Then both have to fit. When they don't, Windows moves part of them to
system RAM and Whisper takes 3 to 6 seconds a sentence instead of 0.4. So the voice is prepared in system RAM and
goes to the GPU without gaps (`load_checkpoint` in `caramel.py`), which saves about 350 MB. If the log shows
"Early words in" thousands of ms, look at `nvidia-smi` first.

## The small command model

What the rules don't understand goes to FunctionGemma 270M, trained on Maya's own commands (`commands.py`). It
only picks a command: the pick must use words you actually said, and it passes the same safety list as before, so
it can never close, delete or send anything. Requests with several steps still go to `qwen3:1.7b`. Without this
model, everything works as before, only with the larger model.

`python tests/bench_router.py trained` runs her real router on requests the rules miss and on small talk;
`before` runs it without the trained model, and `fresh` uses sentences written after the first round of checks:

| | Requests understood | Acted on small talk | Usual time |
|---|---|---|---|
| Before | 5 of 16 | 1 of 30 | 0.7 s |
| Trained model | 12 of 16 | 0 of 30 | 0.4 s |
| Before, `fresh` | 2 of 10 | 6 of 25 | 0.7 s |
| Trained model, `fresh` | 7 of 10 | 2 of 25 | 0.3 s |

These are small sets of made-up sentences, and a few checks were adjusted after looking at both, so expect real
speech to do somewhat worse.

To train it yourself (NVIDIA GPU with 4 GB, Maya closed): put `functiongemma-270m-it` in `models/`, run
`training/make_data.py` and `training/train.py`, then follow the steps at the top of `training/Modelfile`.

## Your data

Maya keeps everything in this folder, and none of it is committed: `.gitignore` leaves out your memory, reminders, tasks, screen history (`seen/`), activity log, meeting notes, saved items, profile and WhatsApp state. Delete those files and she forgets.

## Credits

The voice is **Caramel-2** by [Cloudy](https://cloudy.so), Apache License 2.0, distilled from VoxCPM2 by OpenBMB. `caramel.py` is our port of their MLX code to PyTorch + CUDA, changed to run on Windows and NVIDIA GPUs. Their original README is in [docs/caramel-2.md](docs/caramel-2.md), and their [NOTICE](NOTICE) is kept as the license requires.

## License

Apache License 2.0. See [LICENSE](LICENSE).
