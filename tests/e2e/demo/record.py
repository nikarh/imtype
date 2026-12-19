"""Records the README's animations from real runs: each scene starts a headless sway, opens real apps, types into them
with imtype the way dictation does (preedit while words come, then the text), and grabs the screen with grim. The frames
are then laid out on a backdrop with rounded windows, a caption and a camera that zooms into the field being typed
into, and saved as lossless animated WebP (flat UI compresses well, and lossless has no banding or colour fringes).

Usage (in the e2e container): record.py --imtype PATH --out DIR [scene ...]
"""

import argparse
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
SCALE = 2  # the output's scale: crisp text when the camera zooms in
LOGICAL = (1280, 800)
CANVAS = (1280, 800)  # the animation's size
FPS = 25
BG = (16, 17, 23)
ACCENT = (139, 124, 246)
FONT = "/usr/share/fonts/noto/NotoSans-Medium.ttf"
FONT_MONO = "/usr/share/fonts/TTF/DejaVuSansMono.ttf"
IMTYPE = "imtype"


@dataclass
class Shot:
    t: float
    image: Image.Image


@dataclass
class Recording:
    shots: list = field(default_factory=list)
    # (time, caption, badge): the caption shown from then on; badge is the path imtype took
    captions: list = field(default_factory=list)
    # (time, rect or None): where the camera looks from then on (None: the whole screen)
    camera: list = field(default_factory=list)
    windows: dict = field(default_factory=dict)  # name -> rect in output pixels
    start: float = 0.0

    def now(self):
        return time.monotonic() - self.start


class Session:
    """A headless sway with imtype, and a thread grabbing its screen"""

    def __init__(self, layout="us"):
        self.run = Path(tempfile.mkdtemp(prefix="imtype-demo-", dir="/tmp"))
        self.run.chmod(0o700)
        conf = self.run / "sway.conf"
        conf.write_text(
            f"output HEADLESS-1 resolution {LOGICAL[0] * SCALE}x{LOGICAL[1] * SCALE} scale {SCALE}\n"
            f'input type:keyboard xkb_layout "{layout}"\n'
            "default_border none\ngaps inner 36\ngaps outer 28\nfocus_follows_mouse no\n"
            "seat * hide_cursor 1\n")
        self.env = {**os.environ, "XDG_RUNTIME_DIR": str(self.run), "WLR_BACKENDS": "headless",
                    "WLR_LIBINPUT_NO_DEVICES": "1", "WLR_RENDERER": "pixman"}
        for var in ("WAYLAND_DISPLAY", "DISPLAY", "SWAYSOCK"):
            self.env.pop(var, None)
        self.procs = [subprocess.Popen(["sway", "-c", str(conf)], env=self.env, stdout=subprocess.DEVNULL,
                                       stderr=open(self.run / "sway.log", "w"), start_new_session=True)]
        self.until(lambda: any(p.name.startswith("sway-ipc.") for p in self.run.iterdir()))
        self.env["SWAYSOCK"] = str(next(p for p in self.run.iterdir() if p.name.startswith("sway-ipc.")))
        self.env["WAYLAND_DISPLAY"] = next(p.name for p in self.run.iterdir()
                                           if p.name.startswith("wayland-") and not p.name.endswith(".lock"))
        if "," in layout:
            self.swaymsg("input type:keyboard xkb_switch_layout 1")
        self.imtype("status")
        self.rec = Recording()
        self.grabbing = False

    @staticmethod
    def until(condition, seconds=20):
        end = time.monotonic() + seconds
        while not condition():
            if time.monotonic() > end:
                raise TimeoutError
            time.sleep(0.05)

    def swaymsg(self, *args):
        return subprocess.run(["swaymsg", *args], env=self.env, capture_output=True, text=True, check=True).stdout

    def imtype(self, *args):
        reply = json.loads(subprocess.run([IMTYPE, *args], env=self.env, capture_output=True, text=True).stdout)
        assert reply["ok"], reply
        return reply["via"]

    def open(self, name, argv, env=None):
        before = self.pids()
        self.procs.append(subprocess.Popen(argv, env=self.env | (env or {}), stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, start_new_session=True))
        self.until(lambda: len(self.pids()) > len(before))
        pid = next(p for p in self.pids() if p not in before)
        self.rec.windows[name] = pid
        return pid

    def pids(self):
        tree = json.loads(self.swaymsg("-t", "get_tree"))
        found, stack = {}, [tree]
        while stack:
            node = stack.pop()
            if node.get("pid"):
                r = node["rect"]
                found[node["pid"]] = (r["x"] * SCALE, r["y"] * SCALE, (r["x"] + r["width"]) * SCALE,
                                      (r["y"] + r["height"]) * SCALE)
            stack += node.get("nodes", []) + node.get("floating_nodes", [])
        return found

    def settle(self, seconds):
        time.sleep(seconds)

    def start(self):
        rects = self.pids()
        self.rec.windows = {name: rects[pid] for name, pid in self.rec.windows.items()}
        self.rec.start = time.monotonic()
        self.grabbing = True
        self.grabber = threading.Thread(target=self.grab, daemon=True)
        self.grabber.start()

    def grab(self):
        while self.grabbing:
            t = self.rec.now()
            ppm = subprocess.run(["grim", "-t", "ppm", "-"], env=self.env, capture_output=True).stdout
            if ppm:
                self.rec.shots.append(Shot(t, Image.open(io.BytesIO(ppm)).convert("RGB")))

    def caption(self, text, badge=""):
        self.rec.captions.append((self.rec.now(), text, badge))

    def look(self, rect):
        self.rec.camera.append((self.rec.now(), rect))

    def focus(self, name):
        self.swaymsg(f"[pid={self.pid_of(name)}] focus")

    def pid_of(self, name):
        return self._pids[name]

    def stop(self):
        self.grabbing = False
        self.grabber.join()
        for proc in reversed(self.procs):
            try:
                os.killpg(proc.pid, 15)
            except ProcessLookupError:
                pass
        shutil.rmtree(self.run, ignore_errors=True)
        return self.rec


def speak(s, words, pause=0.16):
    """Types words the way live dictation does: the words so far as preedit, then the whole phrase"""
    said = []
    for word in words.split(" "):
        said.append(word)
        s.imtype("preedit", " ".join(said))
        time.sleep(pause)
    return s.imtype("text", " ".join(said))


def type_words(s, text, pause=0.12):
    via = None
    words = text.split(" ")
    for i, word in enumerate(words):
        via = s.imtype("text", word + (" " if i < len(words) - 1 else ""))
        time.sleep(pause)
    return via


def field_of(rect, left, top, width, height):
    """The part of a window the camera shows, in fractions of it"""
    x0, y0, x1, y1 = rect
    w, h = x1 - x0, y1 - y0
    return (x0 + w * left, y0 + h * top, x0 + w * (left + width), y0 + h * (top + height))


# Scenes ----------------------------------------------------------------------------------------------------------


def scene_gtk(s):
    pid = s.open("notes", ["python3", str(HERE / "notes.py"), "Notes"])
    s._pids = {"notes": pid}
    time.sleep(1.5)
    s.start()
    s.caption("GTK 4 text field", "")
    time.sleep(0.8)
    s.look(field_of(s.rec.windows["notes"], 0, 0, 0.92, 0.4))
    time.sleep(0.6)
    s.caption("Words appear underlined as they are heard, then commit", "input method")
    speak(s, "Dictation shows each word as it is heard,")
    s.imtype("text", " ")
    speak(s, "and settles it into the text once the phrase ends.")
    time.sleep(0.6)
    s.imtype("key", "Return")
    s.caption("Unicode needs no keymap: it goes in as text", "input method")
    type_words(s, "Ąčēģīķļņšūž · Привет, мир · 日本語 · 😀")
    time.sleep(1.0)
    s.look(None)
    time.sleep(1.2)


def scene_terminal(s):
    pid = s.open("foot", ["foot", "-o", "font=DejaVu Sans Mono:size=12", "-o", "pad=18x14",
                          "-o", "colors-dark.background=1d1f27", "-o", "colors-dark.foreground=e6e8ef",
                          "bash", "--norc", "-i"], env={"PS1": "\\[\\e[1;35m\\]~/notes\\[\\e[0m\\] ❯ "})
    s._pids = {"foot": pid}
    time.sleep(1.5)
    s.start()
    s.caption("foot, a terminal", "")
    time.sleep(0.6)
    s.look(field_of(s.rec.windows["foot"], 0, 0, 0.62, 0.32))
    time.sleep(0.5)
    s.caption("Text and keys reach the shell in order", "input method")
    type_words(s, 'echo "Hello — Привет — 你好"')
    time.sleep(0.3)
    s.imtype("key", "Return")
    time.sleep(0.6)
    type_words(s, "printf '%s\\n' quick brown fox | wc -w")
    time.sleep(0.3)
    s.imtype("key", "Return")
    time.sleep(1.0)
    s.look(None)
    time.sleep(1.0)


def scene_switch(s):
    left = s.open("left", ["python3", str(HERE / "notes.py"), "With input method"])
    time.sleep(0.8)
    right = s.open("right", ["python3", str(HERE / "notes.py"), "Without input method"],
                   env={"GTK_IM_MODULE": "gtk-im-context-simple"})
    s._pids = {"left": left, "right": right}
    time.sleep(1.5)
    s.focus("left")
    time.sleep(0.5)
    s.start()
    s.caption("Two windows, the seat's layout switched to Russian", "")
    time.sleep(1.0)
    s.look(field_of(s.rec.windows["left"], 0, 0, 1, 0.5))
    time.sleep(0.5)
    s.caption("This field takes the input method", "input method")
    type_words(s, "Typed through the input method.")
    time.sleep(0.5)
    s.focus("right")
    s.look(field_of(s.rec.windows["right"], 0, 0, 1, 0.5))
    time.sleep(0.6)
    s.caption("This one doesn't: imtype's own keyboard, its own keymap", "virtual keyboard")
    type_words(s, "Latin stays Latin under a Russian layout — and Ж stays Ж.")
    time.sleep(0.5)
    s.focus("left")
    s.look(field_of(s.rec.windows["left"], 0, 0, 1, 0.5))
    time.sleep(0.6)
    s.caption("Back again: imtype follows the focus", "input method")
    type_words(s, " Back to the first window.")
    time.sleep(0.8)
    s.look(None)
    time.sleep(1.2)


def scene_browser(s):
    profile = s.run / "chromium"
    pid = s.open("chromium", ["chromium", "--ozone-platform=wayland", "--password-store=basic",
                              "--use-mock-keychain", "--no-first-run", "--no-default-browser-check",
                              f"--user-data-dir={profile}", "--app=file://" + str(HERE / "chat.html")])
    s._pids = {"chromium": pid}
    time.sleep(4)
    s.start()
    s.caption("Chromium", "")
    time.sleep(0.6)
    s.look(field_of(s.rec.windows["chromium"], 0, 0.5, 1, 0.5))
    time.sleep(0.5)
    s.caption("Live words in a web page, the same way", "input method")
    speak(s, "With imtype, a script types through the input method,")
    s.imtype("text", " ")
    speak(s, "so the page sees real composition events.")
    time.sleep(1.0)
    s.look(None)
    time.sleep(1.0)


SCENES = {"gtk": (scene_gtk, "us"), "terminal": (scene_terminal, "us"), "switch": (scene_switch, "us,ru"),
          "browser": (scene_browser, "us")}


# Composition ------------------------------------------------------------------------------------------------------


def ease(x):
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


def camera_at(rec, t, full):
    """The camera's rect at t: it moves to each new target over MOVE seconds"""
    move = 0.7
    rect, prev, since = full, full, -10.0
    for at, target in rec.camera:
        if at > t:
            break
        prev = lerp_rect(prev, rect, ease((at - since) / move))
        rect, since = target or full, at
    return lerp_rect(prev, rect, ease((t - since) / move))


def lerp_rect(a, b, k):
    return tuple(x + (y - x) * k for x, y in zip(a, b))


def fit(rect, full, aspect, margin=24):
    """A rect around rect with the canvas's aspect ratio, kept inside full"""
    x0, y0, x1, y1 = rect
    x0, y0, x1, y1 = x0 - margin, y0 - margin, x1 + margin, y1 + margin
    w, h = x1 - x0, y1 - y0
    if w / h < aspect:
        w = h * aspect
    else:
        h = w / aspect
    cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
    w, h = min(w, full[2] - full[0]), min(h, full[3] - full[1])
    x0 = min(max(cx - w / 2, full[0]), full[2] - w)
    y0 = min(max(cy - h / 2, full[1]), full[3] - h)
    return (x0, y0, x0 + w, y0 + h)


def stage(rec, shot):
    """The screen as it's shown: windows with rounded corners and a soft shadow on the backdrop"""
    size = shot.size
    out = Image.new("RGB", size, BG)
    shadow = Image.new("L", size, 0)
    mask = Image.new("L", size, 0)
    sd, md = ImageDraw.Draw(shadow), ImageDraw.Draw(mask)
    radius = 14 * SCALE
    for rect in rec.windows.values():
        sd.rounded_rectangle((rect[0], rect[1] + 10 * SCALE, rect[2], rect[3] + 10 * SCALE), radius, fill=150)
        md.rounded_rectangle(rect, radius, fill=255)
    shadow = shadow.filter(ImageFilter.GaussianBlur(18 * SCALE))
    out.paste((0, 0, 0), mask=shadow)
    out.paste(shot, mask=mask)
    return out


def caption_layer(text, badge, alpha):
    font = ImageFont.truetype(FONT, 22)
    small = ImageFont.truetype(FONT, 17)
    layer = Image.new("RGBA", CANVAS, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    tw = d.textlength(text, font=font)
    bw = d.textlength(badge, font=small) + 28 if badge else 0
    gap = 14 if badge else 0
    w, h = tw + bw + gap + 44, 52
    x, y = (CANVAS[0] - w) / 2, CANVAS[1] - h - 26
    a = int(235 * alpha)
    d.rounded_rectangle((x, y, x + w, y + h), 26, fill=(24, 26, 34, a), outline=(58, 63, 82, a), width=1)
    d.text((x + 22, y + h / 2), text, font=font, fill=(230, 232, 239, int(255 * alpha)), anchor="lm")
    if badge:
        bx = x + 22 + tw + gap
        color = ACCENT if badge == "input method" else (236, 160, 84)
        d.rounded_rectangle((bx, y + 12, bx + bw, y + h - 12), 14, fill=color + (int(255 * alpha),))
        d.text((bx + 14, y + h / 2), badge, font=small, fill=(16, 17, 23, int(255 * alpha)), anchor="lm")
    return layer


def compose(rec, path):
    full = (0, 0, LOGICAL[0] * SCALE, LOGICAL[1] * SCALE)
    aspect = CANVAS[0] / CANVAS[1]
    rec.camera = [(t, fit(r, full, aspect) if r else None) for t, r in rec.camera]
    end = rec.shots[-1].t
    frames, durations, staged, i = [], [], {}, 0
    t = 0.0
    while t <= end:
        while i + 1 < len(rec.shots) and rec.shots[i + 1].t <= t:
            i += 1
        if i not in staged:
            staged = {i: stage(rec, rec.shots[i].image)}
        cam = camera_at(rec, t, full)
        frame = staged[i].crop(tuple(round(c) for c in cam)).resize(CANVAS, Image.LANCZOS).convert("RGBA")
        current = [c for c in rec.captions if c[0] <= t]
        if current:
            at, text, badge = current[-1]
            frame.alpha_composite(caption_layer(text, badge, ease((t - at) / 0.3)))
        frames.append(frame.convert("RGB"))
        t += 1 / FPS
    # Hold the last frame a moment before the loop starts over
    durations = [1000 // FPS] * len(frames)
    durations[-1] = 1500
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=durations, loop=0, lossless=True,
                   quality=100, method=4, minimize_size=True, allow_mixed=False)
    return len(frames), len(rec.shots) / end


def main():
    global IMTYPE
    parser = argparse.ArgumentParser()
    parser.add_argument("--imtype", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("scenes", nargs="*", default=list(SCENES))
    args = parser.parse_args()
    IMTYPE = args.imtype
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name in args.scenes:
        scene, layout = SCENES[name]
        s = Session(layout)
        try:
            scene(s)
        finally:
            rec = s.stop()
        frames, grab_fps = compose(rec, out / f"{name}.webp")
        size = (out / f"{name}.webp").stat().st_size
        print(f"{name}: {frames} frames, screen grabbed at {grab_fps:.0f} fps, {size / 1e6:.1f} MB", flush=True)


if __name__ == "__main__":
    main()
