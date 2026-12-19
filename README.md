# imtype

[![CI](https://github.com/nikarh/imtype/actions/workflows/ci.yml/badge.svg)](https://github.com/nikarh/imtype/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/nikarh/imtype)](https://github.com/nikarh/imtype/releases/latest)

Types text into the focused Wayland window, for dictation and similar tools. Where the focused field takes text from
an input method (text-input-v3: GTK, Qt, Chromium, Firefox, and terminals such as foot, kitty, WezTerm and Alacritty),
the text goes through one (`zwp_input_method_v2`), whole, in any script, with nothing to do with the keyboard. Where it
doesn't (XWayland apps, toolkits with their input method support off), a virtual keyboard of imtype's own
(`zwp_virtual_keyboard_v1`) types it.

<p align="center"><img src="docs/media/firefox.webp" alt="Dictation into a text area in Firefox: words appear underlined as they are heard, then commit" width="800"></p>

Neither waits for a time to pass. Each reply comes once the text has arrived:

- **Input method**: after committing text, imtype waits for the app to answer with its new state (the text-input
  commit the compositor passes on as `done`). Keys sent after that can't overtake the text, which GTK otherwise lets
  them do. An app that never answers gets 300 ms.
- **Keyboard**: one virtual keyboard for the daemon's lifetime, created before anything is typed, with a keymap that
  gives each character a key of its own, so the seat's layout (and switching it) doesn't matter. Printable ASCII is on
  it from the start; other characters take free keys as they come, out of every keycode X11 can carry, and a key gets
  a new character only once all others are taken (X11 apps read a changed keymap after the keys that came with it). A
  new keymap is round-tripped before the keys that use it.

imtype decides per request, so it follows the focus: a field that takes the input method gets text through it, the
next window that doesn't gets keys, and back.

<p align="center"><img src="docs/media/switch.webp" alt="Focus moves between a window with input method support and one without, while the seat's layout is Russian" width="800"></p>

Needs a compositor with both protocols: sway, Hyprland, river, labwc, and the others built on wlroots.

## Why the input method

Tools that type for you on Wayland press keys on a virtual keyboard. That works everywhere a keyboard does, but a key
is not text: the app has to turn it back into a character through a keymap, and every tool has to make up a keymap for
characters the user's layout lacks, upload it, and hope the app has it before the keys arrive. Mostly they wait a fixed
time and hope; a busy app gets keys it reads with the old keymap, or the first keys of a run go missing.

An input method is how fcitx5 and IBus put Chinese or Japanese into apps: the compositor hands the text itself to the
focused field. No keymap, no layout, any script or emoji in one piece, and the app confirms it took it. It also shows
*preedit*, text that is still being composed (underlined, replaced by the next preedit or the final text), which is
exactly what live dictation needs. Most GUI toolkits take it (GTK, Qt, Chromium, Firefox), and so do terminals such as
foot, kitty, WezTerm and Alacritty.

How the app hands committed text on is up to the app. foot, kitty and WezTerm pass it to the program as typed input.
Alacritty passes it as a paste: a program that turned on bracketed paste (bash, zsh, most TUIs) gets it between paste
markers and treats it as pasted (bash highlights it until the next key, and a newline in it doesn't run the command).
Alacritty also only turns its text input on for an input method that was there when it got focus, so start the daemon
with the session (`imtype --idle 0 status`).

<p align="center"><img src="docs/media/terminal.webp" alt="Commands typed into foot through the input method, run in order" width="800"></p>

## Prior art and thanks

imtype stands on the shoulders of these, and borrows ideas from most of them:

- [wtype](https://github.com/atx/wtype): xdotool's `type` for Wayland through a virtual keyboard. Its trick of a
  keymap built for the text, so the user's layout doesn't matter, is the base of imtype's keyboard path.
- [ydotool](https://github.com/ReimuNotMoe/ydotool) and [dotool](https://git.sr.ht/~geb/dotool): type through a
  uinput device, below the compositor, so they work anywhere but depend on the layout. ydotool's daemon and dotool's
  long-running mode are where the idea of a daemon that keeps its device came from.
- [xdotool](https://github.com/jordansissel/xdotool): the original, for X11.
- [fcitx5](https://github.com/fcitx/fcitx5) and [IBus](https://github.com/ibus/ibus): the input methods whose protocol
  imtype speaks; [squeekboard](https://gitlab.gnome.org/World/Phosh/squeekboard) and
  [wvkbd](https://github.com/jjsullivan5196/wvkbd), on-screen keyboards that showed `zwp_input_method_v2` with a
  virtual keyboard next to it works for typing on Wayland.
- [Voxtype](https://github.com/peteonrails/voxtype) and [nerd-dictation](https://github.com/ideasman42/nerd-dictation):
  dictation tools that type through the tools above, and the reason imtype exists: live dictation needs text that
  arrives whole, in order, and can be shown before it's final.

What imtype does differently: the input method first, the keyboard only for fields that don't take one, a daemon that
keeps both for as long as it's used, and replies that come when the text has arrived instead of after a sleep.

## Installation

Download an archive from the [releases](https://github.com/nikarh/imtype/releases): `imtype-<arch>-linux-gnu.tar.gz`
needs glibc 2.28 or later, `imtype-<arch>-linux-musl.tar.gz` is static. `<arch>` is `x86_64` or `aarch64`. The
[`latest`](https://github.com/nikarh/imtype/releases/tag/latest) pre-release is built from `main` on every change.

```sh
curl -fL https://github.com/nikarh/imtype/releases/latest/download/imtype-x86_64-linux-gnu.tar.gz | tar xz imtype
```

### Verify downloads

`SHA256SUMS` is signed with the release key "imtype releases" (ed25519,
`6D36 0718 14C1 F6E6 1DEB  54CE B6E1 DAE9 2F56 32C8`, valid until 2029-12-18):

```sh
base=https://github.com/nikarh/imtype/releases/latest/download
curl -fLO "$base/imtype-x86_64-linux-gnu.tar.gz" -fLO "$base/SHA256SUMS" -fLO "$base/SHA256SUMS.asc"
curl -fL https://raw.githubusercontent.com/nikarh/imtype/main/docs/signing-key.asc | gpg --import
gpg --verify SHA256SUMS.asc SHA256SUMS
sha256sum --check --ignore-missing SHA256SUMS
```

Each archive also has a GitHub attestation of where it was built, and of its SBOM:
`gh attestation verify imtype-x86_64-linux-gnu.tar.gz --repo nikarh/imtype`.

## Usage

```sh
imtype text "Hello, мир"          # or: echo text | imtype text -
imtype preedit "not yet fin"      # shown underlined, replaced by the next preedit or text (input method only)
imtype key Return                 # also: shift+Return, ctrl+BackSpace, Tab, Escape, Delete, arrows, Home, End
imtype status                     # input-method or keyboard, for the focused field now
imtype key ctrl+u                 # characters work as keys too
```

Each prints the reply as JSON and exits with 1 if it wasn't ok.

## The daemon and its API

The first request starts a daemon (`imtype daemon`) for the Wayland display, on `$XDG_RUNTIME_DIR/imtype-<display>.sock`;
it exits after `--idle` seconds without requests (600 by default). The client binds the socket itself and hands it to
the daemon as stdin, so no request comes before the daemon listens; a lock keeps two clients from starting two. With
systemd, a socket unit with `StandardInput=socket` does the same.

Programs talk to the socket directly: one JSON object per line, one reply per line, in order.

```text
→ {"type":"text","text":"Hello"}
← {"ok":true,"via":"input-method"}
→ {"type":"preedit","text":"wor"}
← {"ok":true,"via":"input-method"}
→ {"type":"key","key":"Return","modifiers":["shift"]}
← {"ok":true,"via":"keyboard"}
→ {"type":"status"}
← {"ok":true,"via":"keyboard"}
```

`via` is `input-method`, `keyboard`, or `nothing` (a preedit with no input method to show it). A failure is
`{"ok":false,"error":"..."}`.

## Tests

`cargo test`, and `mise run e2e`: `tests/e2e/run.py` in an Arch container (podman or docker). Each case starts its
own headless compositor, with the seat's layout switched to Russian, opens an app with a focused field, types
Latin, Latvian, Cyrillic, CJK, emoji and every ASCII symbol, presses keys between texts, and compares every byte the
app ends up with, and checks which path imtype chose:

| | input method | keyboard |
|---|---|---|
| sway | GTK 3, GTK 4, Qt 6, Chromium, Firefox, foot, kitty, WezTerm, Alacritty, tmux in foot | GTK 4 and Qt 6 with their input method off, xterm through XWayland, GTK 4 when another input method holds the seat |
| labwc | GTK 4, Alacritty | |
| niri (nested in sway) | GTK 4, Alacritty (ctrl+u arrives as keypad Enter, a smithay bug, see below) | GTK 4 with its input method off |
| Hyprland (on a DRM device) | GTK 4, Alacritty | |
| river (river-classic 0.3) | GTK 4, Alacritty | GTK 4 with its input method off |
| cage | | GTK 4 (no input method protocol) |
| weston | | fails with a clear error (no seat, no virtual keyboard) |

niri and Hyprland have no headless backend: niri runs in a headless sway. Hyprland needs a DRM device, which
`tests/e2e/container.sh` passes to the container: with a GPU's render node it runs in that niri, all of them
rendering on the GPU; with only a virtual display (vkms, in CI) it drives that display itself, rendered by Mesa's
software rasterizer.

Two more move focus between windows during one session (GTK 4 to GTK 4 without its input method, GTK 4 to xterm) and
check that each window gets only its own text, the way it takes it. All cases run side by side, in a few seconds.
A case that fails is run once more and reported as flaky if it passes then. Firefox can take a key later than input
method text sent after it (under load, every time), and answers nothing to a key that imtype could wait for: its case
waits for the page to show what each key did before the next step. A dictation tool that sends keys to Firefox has to
expect the same.

## Known compositor bug: niri 26.04 (smithay)

Smithay, the library niri is built on (as of commit `ff5fa7df`, used by niri 26.04), doesn't send a virtual
keyboard's keymap to a `wl_keyboard` bound after that keymap became active. `KeyboardHandle::send_keymap` skips the
keymap when its hash equals the seat-wide active keymap's, and a newly bound keyboard gets the seat's own keymap. A
window opened after imtype uploaded its keymap (a new Alacritty, say) then reads imtype's keys with niri's keymap:
the u of ctrl+u arrives as keypad Enter, and the terminal gets `\r` instead of `\x15`. Keys with a meaning of their
own (Return, BackSpace) and text through the input method are unaffected, and uploading the same keymap again is
skipped for the same reason.

Smithay fixed it by reworking virtual keyboards into regular input devices
([Smithay/smithay#2159](https://github.com/Smithay/smithay/pull/2159), commit `2bf8be86`), and niri master uses
that ([niri-wm/niri#4548](https://github.com/niri-wm/niri/pull/4548), commit `7da6ae44`). Update niri once a release
includes it. Confirmed fixed on niri master at commit `5e10102d` (2026-12-19): with it, the `niri-alacritty`
end-to-end case gets the right `\x15`, and `niri-gtk4` and `niri-gtk4-no-im` pass as well. Meanwhile, on 26.04, a key
press on a physical keyboard is expected to make niri send its keymap again, after which imtype's next keymap change
reaches the window (not covered by the tests). The `niri-alacritty` end-to-end case runs niri 26.04 and expects the
buggy `\r`.

## License

MIT or Apache-2.0, at your option.
