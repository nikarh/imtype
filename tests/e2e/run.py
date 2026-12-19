#!/usr/bin/env python3
"""End-to-end tests: imtype types into real applications under real compositors, and every case checks both what the
application received (byte for byte) and how imtype delivered it (input method or keyboard).

Usage: tests/e2e/run.py [--imtype PATH] [--only NAME[,NAME…]] [--list]

Each case starts its own headless compositor and application, with the seat's layout switched away from the default,
and waits for the application to say its field has focus (a file, or a request to the test server) before typing.
"""

import argparse
import concurrent.futures
import http.server
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
APPS = HERE / "apps"

# Pieces as a dictation sends them: Latin, Latvian, Cyrillic, CJK, emoji, punctuation, a tab and a newline, and more
# than 47 distinct characters, so the keyboard needs several keymaps
SAMPLE = (
    "Hello, World! Ąčēģīķļņšūž — Привет, мир: «ёЁжЖ» 日本語 😀 1234567890 "
    "~`!@#$%^&*()_+-=[]{}|;:'\",.<>/?\ttab\nnew line. The quick brown fox jumps over the lazy dog"
)
STEPS = [
    ("text", SAMPLE[:40]),
    ("text", SAMPLE[40:100]),
    ("text", SAMPLE[100:]),
    ("key", "Return"),
    ("text", "a"),
    ("key", "BackSpace"),
    ("text", "b"),
    ("key", "MOD"),  # shift+Return in text fields, ctrl+u in terminals (where shift+Return varies)
    ("preedit", "zz"),
    ("text", "end"),
]
CAT = 'stty raw -echo; touch "$READY"; exec cat > "$OUT"'


@dataclass
class Case:
    name: str
    compositor: str
    app: list[str]
    kind: str  # "text": a text field; "terminal": the bytes a program in a terminal reads
    via: str  # how imtype must deliver text: "input-method" or "keyboard"
    env: dict = field(default_factory=dict)
    ready: str = "file"  # "file", or "http" for browsers
    x11: bool = False  # an X11 app: started by sway, which gives it XWayland's DISPLAY
    before: str = ""  # "hold-input-method": another input method has the seat
    expect_error: str = ""  # imtype must fail with this in its error, with no app
    im_newline: str = "\n"  # what a newline committed through the input method becomes in a terminal
    backspace: str = "\x7f"  # what BackSpace sends in a terminal
    late_daemon: bool = False  # the daemon is started anew once the field already has focus
    mod_bytes: str = "\x15"  # what ctrl+u sends in a terminal
    # The app tells nothing imtype could wait for after a key, and can take it after text sent later: the test waits
    # for the field to show what the key did before the next step (an http case: the page reports every change)
    keys_unordered: bool = False


def text_app(toolkit):
    return ["python3", str(APPS / "textapp.py"), toolkit, "{out}", "{ready}"]


def chromium(*flags):
    return ["chromium", "--ozone-platform=wayland", *flags, "--password-store=basic", "--use-mock-keychain",
            "--no-first-run", "--no-default-browser-check", "--user-data-dir={tmp}/chromium", "--app={url}"]


CASES = [
    # Toolkits that take text from an input method
    Case("gtk4", "sway", text_app("gtk4"), "text", "input-method"),
    Case("gtk3", "sway", text_app("gtk3"), "text", "input-method"),
    Case("qt6", "sway", text_app("qt6"), "text", "input-method", env={"QT_QPA_PLATFORM": "wayland"}),
    Case("chromium", "sway", chromium(), "text", "input-method", ready="http"),
    Case("firefox", "sway", ["firefox", "--new-instance", "--profile", "{tmp}/firefox", "{url}"], "text",
         "input-method", ready="http", env={"MOZ_ENABLE_WAYLAND": "1"}, keys_unordered=True),
    # Terminals
    Case("foot", "sway", ["foot", "sh", "-c", CAT], "terminal", "input-method"),
    Case("kitty", "sway", ["kitty", "sh", "-c", CAT], "terminal", "input-method"),
    Case("wezterm", "sway", ["wezterm", "start", "--always-new-process", "--", "sh", "-c", CAT], "terminal",
         "input-method"),
    # Alacritty turns its text input on a moment after it has focus
    Case("alacritty", "sway", ["alacritty", "-e", "sh", "-c", CAT], "terminal", "input-method",
         im_newline="\r"),
    # A daemon that starts while the field already has focus finds its input method, not only after a refocus.
    # Alacritty (winit) turns its text input on again only when it gets focus anew: it gets keys until then, which
    # is why the daemon is best started with the session (imtype --idle 0 status)
    Case("gtk4-late-daemon", "sway", text_app("gtk4"), "text", "input-method", late_daemon=True),
    Case("alacritty-late-daemon", "sway", ["alacritty", "-e", "sh", "-c", CAT], "terminal", "keyboard",
         late_daemon=True),
    Case("tmux-in-foot", "sway", ["foot", "tmux", "-f", "/dev/null", "-L", "imtype", "new", CAT], "terminal",
         "input-method"),
    # The same toolkits with their input method support off: the keyboard takes over
    Case("gtk4-no-im", "sway", text_app("gtk4"), "text", "keyboard", env={"GTK_IM_MODULE": "gtk-im-context-simple"}),
    Case("qt6-no-im", "sway", text_app("qt6"), "text", "keyboard",
         env={"QT_QPA_PLATFORM": "wayland", "QT_IM_MODULE": "none", "QT_WAYLAND_TEXT_INPUT_PROTOCOL": "none"}),
    # XWayland: X11 apps have no text-input
    Case("xterm-xwayland", "sway", ["xterm", "-e", "sh", "-c", CAT], "terminal", "keyboard", x11=True,
         backspace="\x08"),
    # Another input method (fcitx, ibus) has the seat: the keyboard takes over even where the field has one
    Case("gtk4-im-taken", "sway", text_app("gtk4"), "text", "keyboard", before="hold-input-method"),
    # Other compositors
    Case("labwc-gtk4", "labwc", text_app("gtk4"), "text", "input-method"),
    Case("labwc-alacritty", "labwc", ["alacritty", "-e", "sh", "-c", CAT], "terminal", "input-method",
         im_newline="\r"),
    # niri has no headless backend: it runs nested in a headless sway (its winit backend, rendered by llvmpipe)
    Case("niri-gtk4", "niri", text_app("gtk4"), "text", "input-method"),
    # A smithay bug (niri 26.04; fixed in smithay#2159 and niri#4548, see the README): a window opened after imtype
    # uploaded its keymap gets niri's keymap, and keys on imtype's own keys are read with it. Return and BackSpace are
    # right, but the u of ctrl+u arrives as niri's key with that code (KP_Enter): ctrl+u becomes \r
    Case("niri-alacritty", "niri", ["alacritty", "-e", "sh", "-c", CAT], "terminal", "input-method",
         im_newline="\r", mod_bytes="\r"),
    Case("niri-gtk4-no-im", "niri", text_app("gtk4"), "text", "keyboard",
         env={"GTK_IM_MODULE": "gtk-im-context-simple"}),
    # Hyprland has no headless backend either, and allocates its buffers on a DRM device even when nested: it runs in
    # niri (in a headless sway), rendering through /dev/dri (vkms and Mesa's software rasterizer in CI)
    Case("hyprland-gtk4", "hyprland", text_app("gtk4"), "text", "input-method"),
    Case("hyprland-alacritty", "hyprland", ["alacritty", "-e", "sh", "-c", CAT], "terminal", "input-method",
         im_newline="\r"),
    # river-classic (0.3), the last river with its window management built in: river 0.4 and later need a separate
    # window manager, none of which Arch packages
    Case("river-gtk4", "river", text_app("gtk4"), "text", "input-method"),
    Case("river-alacritty", "river", ["alacritty", "-e", "sh", "-c", CAT], "terminal", "input-method",
         im_newline="\r"),
    Case("river-gtk4-no-im", "river", text_app("gtk4"), "text", "keyboard",
         env={"GTK_IM_MODULE": "gtk-im-context-simple"}),
    Case("cage-gtk4", "cage", text_app("gtk4"), "text", "keyboard"),
    Case("weston-gtk4", "weston", [], "text", "", expect_error="the compositor has no"),
]


class Server(http.server.ThreadingHTTPServer):
    """Serves the test page and takes what it reports"""

    def __init__(self):
        self.value = ""
        self.events = []  # (sequence number, event)
        # The page's reports are requests of their own, which can arrive out of order: each carries its sequence
        # number, and a value older than the one held is dropped
        self.value_seq = -1
        self.lock = threading.Lock()
        self.ready = threading.Event()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(handler):
                body = (APPS / "page.html").read_bytes()
                handler.send_response(200)
                handler.send_header("Content-Type", "text/html; charset=utf-8")
                handler.end_headers()
                handler.wfile.write(body)

            def do_POST(handler):
                data = handler.rfile.read(int(handler.headers.get("Content-Length", 0))).decode()
                seq = int(handler.headers.get("X-Seq", 0))
                with self.lock:
                    if handler.path == "/ready":
                        self.ready.set()
                    elif handler.path == "/event":
                        self.events.append((seq, data))
                    elif seq > self.value_seq:
                        self.value, self.value_seq = data, seq
                handler.send_response(204)
                handler.end_headers()

            def log_message(handler, *_):
                pass

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}/page.html"


# Compositors without a headless backend, and the one each runs in
NESTED = {"niri": "sway", "hyprland": "niri"}


def wait(condition, what, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(0.05)
    raise TimeoutError(f"no {what} after {seconds} s")


def sockets(run):
    return {p.name for p in run.iterdir() if p.name.startswith("wayland-") and not p.name.endswith(".lock")}


def drm_device():
    """The DRM node Hyprland renders on: a GPU's render node, or else a display-only device (vkms in CI)"""
    nodes = sorted(Path("/dev/dri").glob("renderD*")) or sorted(Path("/dev/dri").glob("card*"))
    if not nodes:
        raise RuntimeError("no DRM device (/dev/dri): Hyprland needs one, even to render in software")
    return nodes[0]


def start_compositor(name, run, gpu=False):
    """A headless compositor of its own; returns its processes and the environment for clients.

    A compositor without a headless backend runs nested in one that has (its parent in NESTED). Hyprland allocates
    its buffers on a DRM device even when nested: with a GPU's render node, its parents render there too (gpu); with
    a display-only device (vkms), Hyprland drives that device itself, rendered by Mesa's software rasterizer."""
    if name == "hyprland" and drm_device().name.startswith("card"):
        parent = None
    else:
        parent = NESTED.get(name)
    if parent:
        procs, env = start_compositor(parent, run, gpu=gpu or name == "hyprland")
        for var in ("SWAYSOCK", "NIRI_SOCKET"):
            env.pop(var, None)
        # The nested compositor connects to its parent; clients, to the nested one
        outer = env.pop("WAYLAND_DISPLAY")
        child_env = env | {"WAYLAND_DISPLAY": outer}
    else:
        procs = []
        env = {**os.environ, "XDG_RUNTIME_DIR": str(run), "WLR_BACKENDS": "headless", "WLR_LIBINPUT_NO_DEVICES": "1",
               "WLR_RENDERER": "pixman", "XKB_DEFAULT_LAYOUT": "lv,ru"}
        for var in ("WAYLAND_DISPLAY", "DISPLAY", "SWAYSOCK", "NIRI_SOCKET", "HYPRLAND_INSTANCE_SIGNATURE"):
            env.pop(var, None)
        child_env = env
    log = open(run / f"{name}.log", "w")
    if name == "sway":
        if gpu:
            env |= {"WLR_RENDERER": "gles2", "WLR_RENDER_DRM_DEVICE": str(drm_device())}
        conf = run / "sway.conf"
        conf.write_text('output HEADLESS-1 resolution 1600x1000\ninput type:keyboard xkb_layout "lv,ru"\n'
                        "default_border none\nxwayland enable\n")
        cmd = ["sway", "-c", str(conf)]
    elif name == "labwc":
        cmd = ["labwc"]
    elif name == "river":
        # Its init script sets up the seat and the layout generator; Russian is the active layout, as on sway (river
        # has no command to switch layouts: Russian comes first)
        init = run / "river-init"
        init.write_text("#!/bin/sh\nriverctl keyboard-layout ru,lv\nriverctl default-layout rivertile\n"
                        f"touch {run / 'river-ready'}\nexec rivertile -view-padding 0 -outer-padding 0\n")
        init.chmod(0o755)
        cmd = ["river", "-c", str(init)]
    elif name == "cage":
        # cage shows one app; a client that keeps the display open stands in until the case starts its own
        cmd = ["cage", "-d", "--", "sleep", "infinity"]
    elif name == "weston":
        cmd = ["weston", "--backend=headless", "--socket=wayland-1", "--idle-time=0"]
    elif name == "niri":
        conf = run / "niri.kdl"
        conf.write_text('input {\n    keyboard {\n        xkb {\n            layout "lv,ru"\n        }\n    }\n}\n'
                        "hotkey-overlay {\n    skip-at-startup\n}\n")
        cmd = ["niri", "-c", str(conf)]
        # Without the session bus: niri would start portals on it and wait for them
        child_env = {k: v for k, v in child_env.items() if k != "DBUS_SESSION_BUS_ADDRESS"}
    elif name == "hyprland":
        conf = run / "hyprland.lua"
        conf.write_text("hl.config({\n"
                        '    input = { kb_layout = "lv,ru" },\n'
                        "    misc = { disable_hyprland_logo = true, disable_splash_rendering = true },\n"
                        "    ecosystem = { no_update_news = true, no_donation_nag = true },\n"
                        "})\n")
        cmd = ["Hyprland", "-c", str(conf)]
        if not parent:
            # No logind in the container: libseat opens the device itself
            child_env = child_env | {"LIBSEAT_BACKEND": "noop", "AQ_DRM_DEVICES": str(drm_device()),
                                     "GBM_ALWAYS_SOFTWARE": "1"}
    else:
        raise ValueError(name)
    before = sockets(run)
    procs.append(subprocess.Popen(cmd, env=child_env, stdout=log, stderr=log, start_new_session=True))
    wait(lambda: sockets(run) - before, f"{name} socket", 20)
    env["WAYLAND_DISPLAY"] = (sockets(run) - before).pop()
    if name == "sway":
        wait(lambda: any(p.name.startswith("sway-ipc.") for p in run.iterdir()), "sway IPC")
        env["SWAYSOCK"] = str(next(p for p in run.iterdir() if p.name.startswith("sway-ipc.")))
        # Russian is the active layout: a keyboard that followed the seat's layout would type Cyrillic for Latin
        subprocess.run(["swaymsg", "-q", "input type:keyboard xkb_switch_layout 1"], env=env, check=True)
    elif name == "river":
        wait((run / "river-ready").exists, "river init")
    elif name == "niri":
        wait(lambda: any(p.name.startswith("niri.wayland-") for p in run.iterdir()), "niri IPC")
        env["NIRI_SOCKET"] = str(next(p for p in run.iterdir() if p.name.startswith("niri.wayland-")))
        # Russian is the active layout, as on sway (once niri answers on its socket)
        wait(lambda: subprocess.run(["niri", "msg", "action", "switch-layout", "1"], env=env,
                                    capture_output=True).returncode == 0, "niri IPC reply")
    elif name == "hyprland":
        wait(lambda: any((run / "hypr").glob("*/.socket.sock")), "Hyprland IPC")
        env["HYPRLAND_INSTANCE_SIGNATURE"] = next((run / "hypr").glob("*/.socket.sock")).parent.name
        # Russian is the active layout, as on sway
        wait(lambda: subprocess.run(["hyprctl", "switchxkblayout", "all", "1"], env=env,
                                    capture_output=True).returncode == 0, "Hyprland IPC reply")
    return procs, env


def imtype(args, env):
    result = subprocess.run([IMTYPE, *args], env=env, capture_output=True, text=True, timeout=30)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return {"ok": False, "error": (result.stdout + result.stderr).strip()}


def stop_daemons(run):
    """Ends the imtype daemon serving this socket, as if it had exited idle"""
    for proc in Path("/proc").iterdir():
        try:
            environ = (proc / "environ").read_bytes().split(b"\0")
            cmdline = (proc / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if b"daemon" in cmdline and f"XDG_RUNTIME_DIR={run}".encode() in environ:
            os.kill(int(proc.name), signal.SIGTERM)


def expected(case, via, steps=STEPS):
    """What the application should hold after steps, delivered the way imtype says it was"""
    text = ""
    for kind, arg in steps:
        if kind == "text":
            if case.kind == "terminal":
                arg = arg.replace("\n", "\r" if via == "keyboard" else case.im_newline)
            text += arg
        elif kind == "key" and arg.endswith("Return"):
            text += "\n" if case.kind == "text" else "\r"
        elif kind == "key" and arg == "MOD":
            text += "\n" if case.kind == "text" else case.mod_bytes
        elif kind == "key" and arg == "BackSpace":
            text = text[:-1] if case.kind == "text" else text + case.backspace
    return text


# Only one compositor at a time can drive a display: cases that give Hyprland the DRM device take turns
DRM_DISPLAY = threading.Lock()


def run_case(case, server):
    if case.compositor == "hyprland" and drm_device().name.startswith("card"):
        with DRM_DISPLAY:
            return run_case_now(case, server)
    return run_case_now(case, server)


def run_case_now(case, server):
    # Short: Hyprland's sockets, under hypr/ and a 63-character instance name, must fit in a socket address
    run = Path(tempfile.mkdtemp(prefix="imtype-", dir="/tmp"))
    run.chmod(0o700)
    out, ready = run / "out", run / "ready"
    procs = []
    try:
        comps, env = start_compositor(case.compositor, run)
        procs += comps
        env |= case.env | {"OUT": str(out), "READY": str(ready)}
        if case.before == "hold-input-method":
            # A daemon of its own on another socket binds the input method first
            held = imtype(["status"], env | {"IMTYPE_SOCKET": str(run / "other.sock")})
            assert held.get("ok"), held
        elif case.expect_error:
            reply = imtype(["status"], env)
            ok = not reply.get("ok") and case.expect_error in reply.get("error", "")
            return ok, f"error: {reply.get('error')!r}"
        else:
            # A headless seat has no keyboard until imtype's virtual one: without it no window gets keyboard focus
            assert imtype(["status"], env).get("ok")
        server.value = ""
        server.ready.clear()
        app = [a.format(out=out, ready=ready, tmp=run, url=server.url) for a in case.app]
        if case.app[0] == "firefox":
            (run / "firefox").mkdir()
            (run / "firefox" / "user.js").write_text(
                'user_pref("browser.shell.checkDefaultBrowser", false);\n'
                'user_pref("browser.aboutwelcome.enabled", false);\n'
                'user_pref("datareporting.policy.dataSubmissionEnabled", false);\n'
                'user_pref("browser.startup.homepage_override.mstone", "ignore");\n')
        log = open(run / "app.log", "w")
        if case.x11:
            import shlex
            line = f"exec env OUT={shlex.quote(str(out))} READY={shlex.quote(str(ready))} {shlex.join(app)}"
            subprocess.run(["swaymsg", "-q", line], env=env, check=True)
        else:
            procs.append(subprocess.Popen(app, env=env, stdout=log, stderr=log, start_new_session=True))
        if case.ready == "http":
            wait(server.ready.is_set, "focused field", 60)
        else:
            wait(ready.exists, "focused field", 60)

        if case.compositor == "sway":
            # A terminal's shell is ready before its window: wait for sway to focus a window
            def focused_window():
                tree = json.loads(subprocess.run(["swaymsg", "-t", "get_tree"], env=env, capture_output=True,
                                                 text=True).stdout or "{}")
                stack = [tree]
                while stack:
                    node = stack.pop()
                    if node.get("focused") and node.get("pid"):
                        return True
                    stack += node.get("nodes", []) + node.get("floating_nodes", [])
                return False
            wait(focused_window, "focused window", 30)
        elif case.compositor == "niri":
            def focused_window():
                reply = subprocess.run(["niri", "msg", "-j", "focused-window"], env=env, capture_output=True, text=True)
                return json.loads(reply.stdout or "null") is not None
            wait(focused_window, "focused window", 30)
        elif case.compositor == "hyprland":
            def focused_window():
                reply = subprocess.run(["hyprctl", "-j", "activewindow"], env=env, capture_output=True, text=True)
                try:
                    return bool(json.loads(reply.stdout or "{}").get("pid"))
                except json.JSONDecodeError:
                    return False
            wait(focused_window, "focused window", 30)
        # A field may take up text input a moment after it has focus: wait until imtype sees the path this case is for
        try:
            wait(lambda: imtype(["status"], env).get("via") == case.via, f"via {case.via}", 5)
        except TimeoutError:
            pass

        if case.ready == "http":
            # A browser can say its field has focus before its window has the keyboard: text sent then goes to
            # whatever it had focused while loading. Ready is when a marker typed into the field shows up there.
            def probe():
                imtype(["text", "§"], env)
                try:
                    wait(lambda: server.value == "§", "marker", 1)
                except TimeoutError:
                    return False
                imtype(["key", "BackSpace"], env)
                wait(lambda: server.value == "", "marker gone", 5)
                return True
            if not any(probe() for _ in range(20)):
                return False, "the field never took a marker"
            server.events.clear()
        if case.late_daemon:
            stop_daemons(run)
        vias = set()
        for i, (kind, arg) in enumerate(STEPS):
            if kind == "key":
                if arg == "MOD":
                    arg = "shift+Return" if case.kind == "text" else "ctrl+u"
                *mods, key = arg.split("+")
                seen = server.value_seq
                reply = imtype(["key", "+".join([*mods, key])], env)
                if case.keys_unordered and reply.get("ok"):
                    # A value reported after the key was sent: the field may still be reporting the text before it
                    want = expected(case, case.via, STEPS[:i + 1])
                    try:
                        wait(lambda: server.value_seq > seen and server.value == want, f"{arg} in the field", 5)
                    except TimeoutError:
                        pass
            else:
                reply = imtype([kind, arg], env)
                if kind == "text":
                    vias.add(reply.get("via"))
            if not reply.get("ok"):
                return False, f"{kind} {arg!r}: {reply}"
        via = vias.pop() if len(vias) == 1 else f"mixed {sorted(map(str, vias))}"
        want = expected(case, via)

        def got():
            if case.ready == "http":
                return server.value
            return out.read_bytes().decode(errors="replace") if out.exists() else ""

        # The reply came once the compositor (and, through the input method, the app) had it; what the app shows
        # or writes may still be on its way to the file or the server
        try:
            wait(lambda: got() == want, "matching text", 5)
        except TimeoutError:
            pass
        detail = f"via {via}"
        if via != case.via:
            return False, f"{detail}, expected via {case.via}"
        if got() != want:
            events = "".join(f"\n      | {e}" for e in [e for _, e in sorted(server.events)][-40:]) if case.ready == "http" else ""
            return False, f"{detail}\n      want {want!r}\n      got  {got()!r}{events}"
        return True, detail
    finally:
        for proc in reversed(procs):
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for proc in procs:
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
        subprocess.run(["pkill", "-f", f"IMTYPE_SOCKET={run}"], check=False)
        if failed_logs := os.environ.get("SHOW_LOGS"):
            for f in sorted(run.glob("*.log")):
                print(f"      --- {f.name}\n" + "".join("      " + l for l in f.read_text(errors="replace").splitlines(True)[-int(failed_logs):]))
        if os.environ.get("KEEP_LOGS"):
            print(f"      logs of {case.name}: {run}")
        else:
            shutil.rmtree(run, ignore_errors=True)


@dataclass
class Switch:
    """Two windows on one sway and one imtype daemon: text goes to the first, then the second, then the first again,
    with focus moved between them. Each must hold only its own text, delivered the way it takes it."""

    name: str
    first: Case
    second: Case
    focus_first: str  # sway criteria for each window
    focus_second: str


SWITCHES = [
    Switch("switch-gtk4-gtk4-no-im",
           Case("a", "sway", text_app("gtk4"), "text", "input-method"),
           Case("b", "sway", text_app("gtk4"), "text", "keyboard",
                env={"GTK_IM_MODULE": "gtk-im-context-simple"}),
           "[pid={first}]", "[pid={second}]"),
    Switch("switch-gtk4-xterm",
           Case("a", "sway", text_app("gtk4"), "text", "input-method"),
           Case("b", "sway", ["xterm", "-e", "sh", "-c", CAT], "terminal", "keyboard", x11=True),
           "[pid={first}]", "[class=XTerm]"),
]

PARTS = ["Hello — Привет, ", "мир «ёЁ» 日本語 😀 Ąčē ~`{}|\nline two", ", and back again"]


def run_switch(sw):
    run = Path(tempfile.mkdtemp(prefix=f"imtype-{sw.name}-", dir="/tmp"))
    run.chmod(0o700)
    procs = []
    try:
        comps, env = start_compositor("sway", run)
        procs += comps
        assert imtype(["status"], env).get("ok")
        pids = {}
        for label, case in (("first", sw.first), ("second", sw.second)):
            out, ready = run / f"{label}.out", run / f"{label}.ready"
            app = [a.format(out=out, ready=ready, tmp=run, url="") for a in case.app]
            app_env = env | case.env | {"OUT": str(out), "READY": str(ready)}
            if case.x11:
                import shlex
                line = f"exec env OUT={shlex.quote(str(out))} READY={shlex.quote(str(ready))} {shlex.join(app)}"
                subprocess.run(["swaymsg", "-q", line], env=env, check=True)
            else:
                log = open(run / f"{label}.log", "w")
                proc = subprocess.Popen(app, env=app_env, stdout=log, stderr=log, start_new_session=True)
                procs.append(proc)
                pids[label] = proc.pid
            wait(ready.exists, f"{label} window", 60)
        criteria = {"first": sw.focus_first.format(**pids), "second": sw.focus_second.format(**pids)}

        def focus(label, case):
            subprocess.run(["swaymsg", "-q", f"{criteria[label]} focus"], env=env, check=True)
            try:
                wait(lambda: imtype(["status"], env).get("via") == case.via, f"via {case.via}", 5)
            except TimeoutError:
                pass

        typed = {"first": [], "second": []}
        for label, case, part in (("first", sw.first, PARTS[0]), ("second", sw.second, PARTS[1]),
                                  ("first", sw.first, PARTS[2])):
            focus(label, case)
            reply = imtype(["text", part], env)
            if not reply.get("ok") or reply.get("via") != case.via:
                return False, f"{label} window: {reply}, expected via {case.via}"
            typed[label].append(part)
        problems = []
        for label, case in (("first", sw.first), ("second", sw.second)):
            text = "".join(typed[label])
            want = text.replace("\n", "\r") if case.kind == "terminal" and case.via == "keyboard" else text
            out = run / f"{label}.out"

            def got():
                return out.read_bytes().decode(errors="replace") if out.exists() else ""
            try:
                wait(lambda: got() == want, "matching text", 5)
            except TimeoutError:
                problems.append(f"{label} window\n      want {want!r}\n      got  {got()!r}")
        if problems:
            return False, "\n      ".join(problems)
        return True, f"{sw.first.via} → {sw.second.via} → {sw.first.via}"
    finally:
        for proc in reversed(procs):
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for proc in procs:
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
        if os.environ.get("KEEP_LOGS"):
            print(f"      logs: {run}")
        else:
            shutil.rmtree(run, ignore_errors=True)


def main():
    global IMTYPE
    parser = argparse.ArgumentParser()
    parser.add_argument("--imtype", default=str(HERE.parent.parent / "target" / "release" / "imtype"))
    parser.add_argument("--only", default="")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    args = parser.parse_args()
    IMTYPE = str(Path(args.imtype).resolve())
    cases = [c for c in [*CASES, *SWITCHES] if not args.only or c.name in args.only.split(",")]
    if args.list:
        for c in cases:
            print(f"{c.name:18} {getattr(c, 'compositor', 'sway'):7} {getattr(c, 'via', 'switch') or 'error'}")
        return 0
    def one(case):
        # A case that fails is run once more: what passed only then is printed as flaky, with the first failure
        ok, detail = attempt(case)
        if ok:
            return ok, detail
        again, detail2 = attempt(case)
        if again:
            return True, f"{detail2} (flaky: passed on the second run; first: {detail})"
        return False, detail

    def attempt(case):
        try:
            if isinstance(case, Switch):
                return run_switch(case)
            server = Server()
            try:
                return run_case(case, server)
            finally:
                server.shutdown()
                server.server_close()
        except Exception as e:  # noqa: BLE001 - a case that breaks is a failure, the rest still run
            return False, f"{type(e).__name__}: {e}"

    # Each case has a compositor, a runtime directory and an imtype daemon of its own: they run side by side
    failed = 0
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        futures = {pool.submit(one, case): case for case in cases}
        for future in concurrent.futures.as_completed(futures):
            ok, detail = future.result()
            print(f"{'ok  ' if ok else 'FAIL'}  {futures[future].name:22} {detail}", flush=True)
            failed += not ok
    print(f"\n{len(cases) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
