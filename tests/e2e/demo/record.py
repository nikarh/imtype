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
import shlex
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
STAGE = (1280, 800)  # the screen part of the animation
CONSOLE = 172  # the strip under it with the commands being run
CANVAS = (STAGE[0], STAGE[1] + CONSOLE)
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
    # (start, end, argv, via): each imtype command, shown in the console strip
    commands: list = field(default_factory=list)
    windows: dict = field(default_factory=dict)  # name -> rect in output pixels
    titles: dict = field(default_factory=dict)  # name -> the title bar drawn above it, for apps without chrome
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
            "default_border none\nfocus_follows_mouse no\n"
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
        self.places = {}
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
        start = self.rec.now() if getattr(self, "grabbing", False) else None
        reply = json.loads(subprocess.run([IMTYPE, *args], env=self.env, capture_output=True, text=True).stdout)
        assert reply["ok"], reply
        if start is not None:
            self.rec.commands.append((start, self.rec.now(), args, reply["via"]))
        return reply["via"]

    def open(self, name, argv, env=None, title=None, place=None):
        before = self.pids()
        self.procs.append(subprocess.Popen(argv, env=self.env | (env or {}), stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, start_new_session=True))
        self.until(lambda: len(self.pids()) > len(before))
        pid = next(p for p in self.pids() if p not in before)
        self.rec.windows[name] = pid
        if title:
            self.rec.titles[name] = title
        if place:
            self.places[pid] = place
            self.arrange(pid)
        return pid

    def arrange(self, pid):
        x, y, w, h = self.places[pid]
        self.swaymsg(f"[pid={pid}] floating enable, resize set {w} {h}, move position {x} {y}")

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
        # Apps size themselves once they're up: put each where it belongs again, and wait until it stays there
        for pid in self.places:
            self.arrange(pid)

        def placed():
            rects = self.pids()
            return all(abs(rects[pid][0] - x * SCALE) <= 2 * SCALE and abs(rects[pid][1] - y * SCALE) <= 2 * SCALE
                       and abs(rects[pid][2] - rects[pid][0] - w * SCALE) <= 24 * SCALE
                       for pid, (x, y, w, _) in self.places.items())
        self.until(placed, 10)
        time.sleep(0.5)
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


def dictate(s, guesses, final, pause=0.16, doubt=0.55):
    """Live dictation as a recogniser does it: its guess so far as preedit, revised as more is heard (a guess
    marked with * is wrong, and stays a moment before the fix), then the final text"""
    for guess in guesses:
        wrong = guess.endswith("*")
        s.imtype("preedit", guess.rstrip("*"))
        time.sleep(doubt if wrong else pause)
    return s.imtype("text", final)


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

BAR = 34  # the drawn title bar's height, logical pixels


def centered(w, h, bar=True):
    top = BAR if bar else 0
    return ((LOGICAL[0] - w) // 2, (LOGICAL[1] - h + top) // 2 - 8, w, h)


def scene_firefox(s):
    """The whole browser first, then the camera moves in on the text area while words are dictated into it"""
    profile = s.run / "firefox"
    (profile / "chrome").mkdir(parents=True)
    (profile / "user.js").write_text(
        'user_pref("browser.shell.checkDefaultBrowser", false);\n'
        'user_pref("browser.aboutwelcome.enabled", false);\n'
        'user_pref("datareporting.policy.dataSubmissionEnabled", false);\n'
        'user_pref("browser.startup.homepage_override.mstone", "ignore");\n'
        'user_pref("trailhead.firstrun.didSeeAboutWelcome", true);\n'
        'user_pref("browser.toolbars.bookmarks.visibility", "never");\n'
        'user_pref("toolkit.legacyUserProfileCustomizations.stylesheets", true);\n'
        'user_pref("ui.systemUsesDarkTheme", 1);\n'
        'user_pref("layout.spellcheckDefault", 0);\n'
        'user_pref("sidebar.revamp", false);\n')
    (profile / "chrome" / "userChrome.css").write_text(".titlebar-buttonbox-container { display: none !important; }\n")
    server = subprocess.Popen(["python3", "-m", "http.server", "-b", "127.0.0.1", "8417", "-d", str(HERE)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    s.procs.append(server)
    s.open("firefox", ["firefox", "--profile", str(profile), "--no-remote", "http://localhost:8417/feedback.html"],
           env={"MOZ_ENABLE_WAYLAND": "1"}, place=centered(1120, 640, bar=False))
    time.sleep(9)
    s.start()
    win = s.rec.windows["firefox"]
    s.caption("Firefox", "")
    time.sleep(1.6)
    # The text area sits in the lower part of the page
    s.look(field_of(win, 0.08, 0.46, 0.84, 0.34))
    time.sleep(0.9)
    s.caption("Words show up underlined while they are heard", "input method")
    first = "The new release fixed the export bug for me,"
    dictate(s, ["The", "The new", "The new release", "The new release fixed", "The new release fixed the",
                "The new release fixed the expert*", "The new release fixed the export bug",
                "The new release fixed the export bug for", "The new release fixed the export bug for me,"],
            first + " ")
    s.caption("The guess is revised as more is heard, then committed", "input method")
    dictate(s, ["and", "and the", "and the dark", "and the dark team*", "and the dark theme",
                "and the dark theme looks", "and the dark theme looks great.",
                "and the dark theme looks great. Thank you!"], "and the dark theme looks great. Thank you!")
    time.sleep(1.2)
    s.look(None)
    s.caption("Firefox", "input method")
    time.sleep(2.0)


def scene_terminal(s):
    s.open("foot", ["foot", "-o", "font=DejaVu Sans Mono:size=15", "-o", "pad=22x18",
                    "-o", "colors-dark.background=1d1f27", "-o", "colors-dark.foreground=e6e8ef",
                    "bash", "--norc", "-i"], env={"PS1": "\\[\\e[1;35m\\]~/notes\\[\\e[0m\\] ❯ "},
           title="foot — ~/notes", place=centered(900, 440))
    time.sleep(1.5)
    s.start()
    s.caption("foot, a terminal", "")
    time.sleep(1.0)
    s.caption("Text and keys reach the shell in order", "input method")
    type_words(s, 'echo "Hello — Привет — 你好"')
    time.sleep(0.3)
    s.imtype("key", "Return")
    time.sleep(0.7)
    type_words(s, "printf '%s\\n' quick brown fox | wc -w")
    time.sleep(0.3)
    s.imtype("key", "Return")
    time.sleep(2.0)


def scene_switch(s):
    w, h, gap = 560, 520, 40
    x = (LOGICAL[0] - 2 * w - gap) // 2
    y = (LOGICAL[1] - h + BAR) // 2 - 8
    left = s.open("left", ["python3", str(HERE / "notes.py"), "With input method"],
                  title="GTK 4 — input method on", place=(x, y, w, h))
    time.sleep(0.8)
    right = s.open("right", ["python3", str(HERE / "notes.py"), "Without input method"],
                   env={"GTK_IM_MODULE": "gtk-im-context-simple"},
                   title="GTK 4 — input method off", place=(x + w + gap, y, w, h))
    s._pids = {"left": left, "right": right}
    time.sleep(1.5)
    s.focus("left")
    time.sleep(0.5)
    s.start()
    s.caption("Two windows; the keyboard layout is Russian", "")
    time.sleep(1.4)
    s.caption("This field takes the input method", "input method")
    type_words(s, "Typed through the input method.")
    time.sleep(0.6)
    s.focus("right")
    time.sleep(0.4)
    s.caption("This one doesn't: imtype's own keyboard and keymap", "virtual keyboard")
    type_words(s, "Latin stays Latin under a Russian layout, and Ж stays Ж.")
    time.sleep(0.6)
    s.focus("left")
    time.sleep(0.4)
    s.caption("Back again: imtype follows the focus", "input method")
    type_words(s, " Back in the first window.")
    time.sleep(2.0)


SCENES = {"firefox": (scene_firefox, "us"), "switch": (scene_switch, "us,ru"), "terminal": (scene_terminal, "us")}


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
    """The screen as it's shown: windows with rounded corners, a title bar where the app has no chrome of its own,
    and a soft shadow, on the backdrop"""
    size = shot.size
    out = Image.new("RGB", size, BG)
    shadow = Image.new("L", size, 0)
    mask = Image.new("L", size, 0)
    sd, md = ImageDraw.Draw(shadow), ImageDraw.Draw(mask)
    radius, bar = 12 * SCALE, BAR * SCALE
    frames = {}
    for name, rect in rec.windows.items():
        x0, y0, x1, y1 = rect
        frame = (x0, y0 - bar, x1, y1) if name in rec.titles else rect
        frames[name] = frame
        sd.rounded_rectangle((frame[0], frame[1] + 14 * SCALE, frame[2], frame[3] + 14 * SCALE), radius, fill=170)
        md.rounded_rectangle(frame, radius, fill=255)
    shadow = shadow.filter(ImageFilter.GaussianBlur(22 * SCALE))
    out.paste((0, 0, 0), mask=shadow)
    window = shot.copy()
    d = ImageDraw.Draw(window)
    font = ImageFont.truetype(FONT, 14 * SCALE)
    for name, title in rec.titles.items():
        x0, y0, x1, _ = rec.windows[name]
        d.rectangle((x0, y0 - bar, x1, y0 - 1), fill=(38, 41, 53))
        d.line((x0, y0 - 1, x1, y0 - 1), fill=(30, 32, 42), width=SCALE)
        for i, color in enumerate(((236, 106, 94), (244, 191, 79), (97, 197, 84))):
            cx, cy, r = x0 + (18 + i * 20) * SCALE, y0 - bar / 2, 6 * SCALE
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=color)
        d.text(((x0 + x1) / 2, y0 - bar / 2), title, font=font, fill=(168, 172, 189), anchor="mm")
    out.paste(window, mask=mask)
    # A hairline around each window, lighter at the top
    od = ImageDraw.Draw(out)
    for frame in frames.values():
        od.rounded_rectangle(frame, radius, outline=(64, 68, 86), width=SCALE)
    return out


def caption_layer(text, badge, alpha):
    font = ImageFont.truetype(FONT, 22)
    small = ImageFont.truetype(FONT, 17)
    layer = Image.new("RGBA", STAGE, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    tw = d.textlength(text, font=font)
    bw = d.textlength(badge, font=small) + 28 if badge else 0
    gap = 14 if badge else 0
    w, h = tw + bw + gap + 44, 52
    x, y = (STAGE[0] - w) / 2, STAGE[1] - h - 26
    a = int(235 * alpha)
    d.rounded_rectangle((x, y, x + w, y + h), 26, fill=(24, 26, 34, a), outline=(58, 63, 82, a), width=1)
    d.text((x + 22, y + h / 2), text, font=font, fill=(230, 232, 239, int(255 * alpha)), anchor="lm")
    if badge:
        bx = x + 22 + tw + gap
        color = ACCENT if badge == "input method" else (236, 160, 84)
        d.rounded_rectangle((bx, y + 12, bx + bw, y + h - 12), 14, fill=color + (int(255 * alpha),))
        d.text((bx + 14, y + h / 2), badge, font=small, fill=(16, 17, 23, int(255 * alpha)), anchor="lm")
    return layer


def console_layer(rec, t):
    """The strip under the screen: the imtype commands run so far, newest last, with what imtype answered"""
    mono = ImageFont.truetype(FONT_MONO, 17)
    small = ImageFont.truetype("/usr/share/fonts/TTF/DejaVuSans.ttf", 14)
    layer = Image.new("RGB", (CANVAS[0], CONSOLE), (11, 12, 16))
    d = ImageDraw.Draw(layer)
    d.line((0, 0, CANVAS[0], 0), fill=(42, 45, 58), width=1)
    d.text((28, 22), "dictation → imtype", font=small, fill=(110, 115, 135), anchor="lm")
    shown = [c for c in rec.commands if c[0] <= t][-4:]
    y = 54
    for n, (start, end, argv, via) in enumerate(shown):
        newest = n == len(shown) - 1
        line = shlex.join(["imtype", *argv])
        if len(line) > 86:
            line = line[:85] + "…"
        d.text((28, y), "$", font=mono, fill=ACCENT if newest else (80, 76, 120), anchor="lm")
        d.text((50, y), line, font=mono, fill=(236, 238, 244) if newest else (120, 125, 142), anchor="lm")
        if end <= t:
            answer = f"→ {via.replace('-', ' ')}"
            d.text((CANVAS[0] - 28, y), answer, font=small,
                   fill=(ACCENT if via == "input-method" else (236, 160, 84)) if newest else (90, 94, 110),
                   anchor="rm")
        y += 28
    return layer


def compose(rec, path):
    full = (0, 0, LOGICAL[0] * SCALE, LOGICAL[1] * SCALE)
    aspect = STAGE[0] / STAGE[1]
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
        screen = staged[i].crop(tuple(round(c) for c in cam)).resize(STAGE, Image.LANCZOS).convert("RGBA")
        current = [c for c in rec.captions if c[0] <= t]
        if current:
            at, text, badge = current[-1]
            screen.alpha_composite(caption_layer(text, badge, ease((t - at) / 0.3)))
        frame = Image.new("RGB", CANVAS)
        frame.paste(screen.convert("RGB"), (0, 0))
        frame.paste(console_layer(rec, t), (0, STAGE[1]))
        frames.append(frame)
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
