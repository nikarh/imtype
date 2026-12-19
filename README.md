# imtype

Types text into the focused Wayland window, for dictation and similar tools. Where the focused field takes text from
an input method (text-input-v3: GTK, Qt, Chromium, Firefox), the text goes through one (`zwp_input_method_v2`), whole,
in any script, with nothing to do with the keyboard. Where it doesn't (terminals such as Alacritty, XWayland apps), a
virtual keyboard of imtype's own (`zwp_virtual_keyboard_v1`) types it.

Neither waits for a time to pass. Each reply comes once the text has arrived:

- **Input method**: after committing text, imtype waits for the app to answer with its new state (the text-input
  commit the compositor passes on as `done`). Keys sent after that can't overtake the text, which GTK otherwise lets
  them do. An app that never answers gets 300 ms.
- **Keyboard**: one virtual keyboard for the daemon's lifetime, with a keymap that gives each character a key of its
  own, so the seat's layout (and switching it) doesn't matter. Characters only get keys from the letter block: apps act
  on some keycodes themselves whatever the keymap says (Chromium and terminals read 1, 14 and 15 as Escape, Backspace
  and Tab). A new keymap is uploaded only when new characters come, and round-tripped before the keys that use it.

Needs a compositor with both protocols: sway, Hyprland, river, labwc, and the others built on wlroots.

## Usage

```sh
imtype text "Hello, мир"          # or: echo text | imtype text -
imtype preedit "not yet fin"      # shown underlined, replaced by the next preedit or text (input method only)
imtype key Return                 # also: shift+Return, ctrl+BackSpace, Tab, Escape, Delete, arrows, Home, End
imtype status                     # input-method or keyboard, for the focused field now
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
| cage | | GTK 4 (no input method protocol) |
| weston | | fails with a clear error (no seat, no virtual keyboard) |

Two more move focus between windows during one session (GTK 4 to GTK 4 without its input method, GTK 4 to xterm) and
check that each window gets only its own text, the way it takes it. All cases run side by side, in a few seconds.

## License

MIT or Apache-2.0, at your option.
