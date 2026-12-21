"""Maya's face: a little caramel drop that lives on your screen.

Every movement means something, so she feels alive without being busy:
  she breathes, blinks, and her eyes follow your mouse;
  she notices when you hover over her, gets drowsy when you're away and sleeps after five minutes;
  she listens with wide eyes, looks up while thinking, moves her mouth with her voice,
  and is happy when she has done something for you.
"""

import math
import random
from pathlib import Path

from PIL import ImageFont

CARAMEL, SHADE, GLOSS, CHEEK = "#a4500f", "#7d360a", "#f6c877", "#c2631f"
INK, WHITE, GROUND = "#431407", "#fffaf0", "#d98d22"
DROWSY_AFTER, ASLEEP_AFTER = 90, 300  # seconds without keyboard or mouse


def mix(a: str, b: str, t: float) -> str:
    """A colour t of the way from a to b."""
    pa, pb = [int(a[i:i + 2], 16) for i in (1, 3, 5)], [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * max(0.0, min(1.0, t))):02x}" for x, y in zip(pa, pb))


def _font(size: int):
    try:
        return ImageFont.truetype(str(Path("C:/Windows/Fonts/Candarab.ttf")), size)
    except OSError:
        return ImageFont.load_default()


class Face:
    def __init__(self, still: bool = False):
        self.still = still  # Windows animations are off: keep the blinks, drop the movement
        self.t = 0.0
        self.lid = 1.0  # 0 open, 1 closed
        self.look = [0.0, 0.0]
        self.glance, self.glance_until = (0.0, 0.0), 0.0
        self.next_blink = 1.5
        self.blink = 0.0  # time left in a blink
        self.mood, self.mood_until = None, 0.0
        self.hop = 0.0  # height of a little jump, decays
        self.shake = 0.0
        self.hovered = False
        self.asleep = False
        self.mouth = 0.0
        self.zs = []  # floating z's: [age, x drift]
        self.state = "loading"

    # What happened -----------------------------------------------------------------

    def react(self, mood: str):
        """happy: she did something for you. alert: a reminder. notice: she sees you."""
        if mood == "notice":
            self.hop = max(self.hop, 0.5)
            return
        self.mood, self.mood_until = mood, self.t + (1.6 if mood == "happy" else 2.4)
        if mood == "happy":
            self.hop = 1.0
        elif mood == "alert":
            self.shake = 1.0

    def step(self, dt: float, state: str, level: float, toward, idle: float, hover: bool):
        """state: the overlay's (loading, sleeping, listening, hearing, thinking, speaking).
        toward: where your mouse is, from -1 to 1 on each axis. idle: seconds since you last typed or moved."""
        self.t += dt
        busy = state not in ("sleeping", "loading")
        if hover and not self.hovered:
            self.react("notice")
        self.hovered = hover
        was_asleep = self.asleep
        self.asleep = not busy and not hover and state != "loading" and idle > ASLEEP_AFTER
        if was_asleep and not self.asleep:
            self.react("notice")  # you're back
        drowsy = not busy and not hover and idle > DROWSY_AFTER

        # How open the eyes are
        target = 1.0 if self.asleep else 0.55 if state == "loading" else 0.4 if drowsy else 0.0
        if self.mood == "happy" and self.t < self.mood_until:
            target = 0.0
        self.next_blink -= dt
        if self.next_blink <= 0 and not self.asleep:
            self.blink = 0.16
            self.next_blink = random.uniform(1.6, 2.6) if drowsy else random.uniform(2.5, 6.0)
        if self.blink > 0:
            self.blink -= dt
            target = 1.0
        self.lid += (target - self.lid) * min(1.0, dt * (30 if self.blink > 0 else 6))

        # Where the eyes look
        if state in ("listening", "hearing", "speaking"):
            want = (0.0, 0.15)  # at you
        elif state == "thinking":
            want = (0.55, -0.75)  # up and away, the way people think
        else:
            if self.t > self.glance_until and random.random() < dt / 9:  # now and then, a glance around
                self.glance, self.glance_until = (random.uniform(-1, 1), random.uniform(-0.6, 0.4)), self.t + 0.9
            want = self.glance if self.t < self.glance_until else toward
        for i in (0, 1):
            self.look[i] += (max(-1.0, min(1.0, want[i])) - self.look[i]) * min(1.0, dt * 10)

        # Mouth, jumps and shakes
        self.mouth += ((level if state == "speaking" else 0.0) - self.mouth) * min(1.0, dt * 20)
        self.hop = max(0.0, self.hop - dt * 2.2)
        self.shake = max(0.0, self.shake - dt * 0.8)
        if self.mood and self.t > self.mood_until:
            self.mood = None
        self.state = state

        # Z's float up while she sleeps
        if self.asleep and (not self.zs or self.zs[-1][0] > 1.3):
            self.zs.append([0.0, random.uniform(-0.1, 0.1)])
        for z in self.zs:
            z[0] += dt
        self.zs = [z for z in self.zs if z[0] < 3.6]

    # Drawing ---------------------------------------------------------------------------

    def paint(self, pen, cx: float, cy: float, r: float, k: int, level: float = 0.0):
        """Draw her centred at (cx, cy) with body radius r, all in units scaled by k."""
        cx, cy, r = cx * k, cy * k, r * k
        t = 0.0 if self.still else self.t
        breathe = math.sin(t * (1.2 if self.asleep else 1.8))
        hop = 0.0 if self.still else math.sin(min(1.0, self.hop) * math.pi) * r * 0.32 * self.hop
        shake = 0.0 if self.still else math.sin(t * 38) * r * 0.09 * self.shake
        listen = level * 0.06 if self.state in ("listening", "hearing") and not self.still else 0.0
        sx, sy = 1 - 0.015 * breathe + listen, 1 + 0.03 * breathe - listen
        x, y = cx + shake, cy - hop

        # A soft shadow on the ground: smaller while she is in the air
        sw = r * (1.15 - 0.35 * min(1.0, hop / (r * 0.3 + 1e-6)))
        pen.ellipse((cx - sw, cy + r * 0.86, cx + sw, cy + r * 1.08), fill=GROUND)

        # The body: a caramel drop with a soft curl on top
        box = (x - r * sx, y - r * sy, x + r * sx, y + r * sy)
        top = y - r * sy
        sway = (math.sin(t * 1.3) * 0.12 + self.look[0] * 0.06) * r
        curl = []
        for i in range(13):  # a smooth tip, its point leaning with her mood
            u = i / 12
            px = x + (u - 0.5) * r * 0.95 * (1 - abs(u - 0.5) * 0.4)
            lift = math.sin(u * math.pi) ** 1.6 * r * 0.62
            curl.append((px + sway * math.sin(u * math.pi), top + r * 0.28 - lift))
        pen.polygon(curl, fill=CARAMEL)
        pen.ellipse(box, fill=SHADE)  # the darker body shows only as a crescent underneath
        pen.ellipse((x - r * sx * 0.97, y - r * sy, x + r * sx * 0.97, y + r * sy * 0.8), fill=CARAMEL)
        pen.ellipse((x - r * 0.62, y - r * 0.66, x - r * 0.3, y - r * 0.47), fill=GLOSS)  # shine
        pen.ellipse((x - r * 0.24, y - r * 0.72, x - r * 0.15, y - r * 0.63), fill=GLOSS)

        # Cheeks
        for side in (-1, 1):
            cxk = x + side * r * 0.58
            pen.ellipse((cxk - r * 0.15, y + r * 0.14, cxk + r * 0.15, y + r * 0.3), fill=CHEEK)

        # Eyes
        happy = self.mood == "happy"
        wide = 1.12 if (self.state in ("listening", "hearing") or self.hovered or self.mood == "alert") else 1.0
        line = max(1, round(r * 0.075))
        for side in (-1, 1):
            ex, ey = x + side * r * 0.36, y - r * 0.08
            rx, ry = r * 0.2 * wide, r * 0.25 * wide
            if happy:  # ^ ^
                pen.arc((ex - rx, ey - ry * 0.4, ex + rx, ey + ry * 1.2), 200, 340, fill=INK, width=line)
                continue
            if self.lid > 0.92:  # closed: a gentle curve
                pen.arc((ex - rx, ey - ry * 0.9, ex + rx, ey + ry * 0.5), 20, 160, fill=INK, width=line)
                continue
            pen.ellipse((ex - rx, ey - ry, ex + rx, ey + ry), fill=WHITE)
            px, py = ex + self.look[0] * rx * 0.42, ey + self.look[1] * ry * 0.38
            pr = r * 0.12 * wide
            pen.ellipse((px - pr, py - pr, px + pr, py + pr), fill=INK)
            g = pr * 0.38
            pen.ellipse((px - pr * 0.45 - g, py - pr * 0.5 - g, px - pr * 0.45 + g, py - pr * 0.5 + g), fill=WHITE)
            if self.lid > 0.04:  # the eyelid comes down from above
                lid_y = ey - ry + 2 * ry * self.lid
                pen.rectangle((ex - rx - line, ey - ry - line * 2, ex + rx + line, lid_y), fill=CARAMEL)
                pen.line((ex - rx * 0.92, lid_y, ex + rx * 0.92, lid_y), fill=INK, width=max(1, line // 2))

        # Mouth
        my = y + r * 0.4
        if self.mouth > 0.06:  # talking
            mw, mh = r * 0.17, r * (0.05 + 0.2 * min(1.0, self.mouth * 1.6))
            pen.ellipse((x - mw, my - mh * 0.5, x + mw, my + mh), fill=INK)
        elif self.state in ("listening", "hearing"):
            pen.ellipse((x - r * 0.07, my - r * 0.03, x + r * 0.07, my + r * 0.1), fill=INK)
        elif self.state == "thinking":
            pen.line((x - r * 0.12, my + r * 0.03, x + r * 0.1, my), fill=INK, width=line)
        elif self.asleep:
            pen.ellipse((x - r * 0.05, my, x + r * 0.05, my + r * 0.08), fill=INK)
        else:
            grin = 0.5 if (happy or self.hovered) else 0.32
            pen.arc((x - r * grin * 0.55, my - r * grin * 0.45, x + r * grin * 0.55, my + r * grin * 0.35),
                    25, 155, fill=INK, width=line)

        # Thinking dots, a reminder's "!", sleeping z's
        if self.state == "thinking":
            for i in range(3):
                a = (math.sin(t * 5 - i * 0.8) + 1) / 2
                dx, dy = x + r * (0.75 + i * 0.28), y - r * (1.05 + i * 0.2)
                d = r * (0.06 + 0.04 * a)
                pen.ellipse((dx - d, dy - d, dx + d, dy + d), fill=mix(GROUND, INK, 0.4 + 0.6 * a))
        if self.mood == "alert":
            pen.text((x + r * 0.95, y - r * 1.2), "!", fill=INK, font=_font(round(r * 0.9)), anchor="mm")
        for age, drift in self.zs:
            size = round(r * (0.32 + age * 0.12))
            zx, zy = x + r * (0.7 + age * 0.22 + drift), y - r * (0.75 + age * 0.38)
            pen.text((zx, zy), "z", fill=mix(INK, "#e7a33e", age / 3.6), font=_font(size), anchor="mm")
