#!/bin/bash
# End-to-end test in a headless sway: imtype types into a terminal, a GTK window and Chromium (without and with its
# input method support), with the seat's own layout switched to Russian, and every result is compared byte for byte.
# Needs sway, alacritty, chromium and python3-gobject with GTK 4. Usage: tests/lab/run.sh [path to imtype]
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
IMTYPE=$(realpath "${1:-$HERE/../../target/release/imtype}")
LAB=$XDG_RUNTIME_DIR/imtype-lab
rm -rf "$LAB"; mkdir -p "$LAB"
cat > "$LAB/sway.conf" <<CONF
output HEADLESS-1 resolution 1600x1000
input type:keyboard xkb_layout "lv,ru"
default_border none
CONF
export WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 WLR_RENDERER=pixman XDG_RUNTIME_DIR=$LAB
unset DISPLAY WAYLAND_DISPLAY SWAYSOCK
sway -c "$LAB/sway.conf" > "$LAB/sway.log" 2>&1 &
SWAY=$!
trap 'kill $SWAY 2>/dev/null; pkill -f "user-data-dir=$LAB/" 2>/dev/null; sleep 0.3; rm -rf "$LAB"' EXIT
for _ in $(seq 100); do [ -S "$LAB/wayland-1" ] && break; sleep 0.05; done
export WAYLAND_DISPLAY=wayland-1 SWAYSOCK=$(ls "$LAB"/sway-ipc.*.sock)
# Russian is the active group: a keyboard that followed the seat's layout would type Cyrillic for Latin
swaymsg -q 'input type:keyboard xkb_switch_layout 1'

# Every character class: Latin, Latvian, Cyrillic, CJK, emoji, punctuation that shares keys, a tab and a newline, and
# more than 47 distinct characters, so the keyboard needs several keymaps
SAMPLE=$'Hello, World! Ąčēģīķļņšūž — Привет, мир: «ёЁжЖ» 日本語 😀 1234567890 ~`!@#$%^&*()_+-=[]{}|;:\'",.<>/?\ttab\nnew line. The quick brown fox jumps over the lazy dog'
FAIL=0

check() { # name, what arrived
    if [ "$2" = "$EXPECT" ]; then
        echo "ok    $1 (via $VIA)"
    else
        echo "FAIL  $1 (via $VIA)"; echo "      want: $(printf %q "$EXPECT")"; echo "      got:  $(printf %q "$2")"; FAIL=1
    fi
}
wait_title() { for _ in $(seq 200); do swaymsg -t get_tree | grep -q "$1" && return; sleep 0.05; done; }
type_sample() { # types the sample in pieces, as a dictation would; leaves the last reply's "via" in VIA
    VIA=$("$IMTYPE" text "${SAMPLE:0:40}" | sed -E 's/.*"via":"([^"]*)".*/\1/')
    "$IMTYPE" text "${SAMPLE:40:60}" > /dev/null
    "$IMTYPE" text "${SAMPLE:100}" > /dev/null
}

# A terminal in raw mode: what it reads is the bytes typed. Return arrives as \r there
swaymsg -q "exec alacritty --class lab-term -e sh -c 'stty raw -echo; touch $LAB/term.ready; exec cat > $LAB/term.out'"
for _ in $(seq 200); do [ -e "$LAB/term.ready" ] && break; sleep 0.05; done; sleep 0.3
type_sample; "$IMTYPE" key Return > /dev/null
sleep 0.3; swaymsg -q '[app_id="lab-term"] kill'; sleep 0.2
EXPECT=$(printf '%s\r' "${SAMPLE//$'\n'/$'\r'}")
check terminal "$(cat "$LAB/term.out")"

swaymsg -q "exec python3 $HERE/gtk-entry.py $LAB/gtk.out"
wait_title '"name": "imtype-gtk"'; sleep 0.5
type_sample; "$IMTYPE" key Return > /dev/null
sleep 0.3; swaymsg -q '[title="imtype-gtk"] kill'; sleep 0.2
# $(...) drops trailing newlines: an end marker keeps them
EXPECT="$SAMPLE"$'\n|'
check gtk "$(cat "$LAB/gtk.out"; printf '|')"

# Keys between texts keep their place (GTK handles keys later than input method text)
swaymsg -q "exec python3 $HERE/gtk-entry.py $LAB/gtk2.out"
wait_title '"name": "imtype-gtk"'; sleep 0.5
for step in "text a" "key Return" "text b" "key Return" "key Return" "text c" "key BackSpace" "text d" "key shift+Return" "text e"; do
    "$IMTYPE" $step > /dev/null
done
sleep 0.3; swaymsg -q '[title="imtype-gtk"] kill'; sleep 0.2
EXPECT=$'a\nb\n\nd\ne'; VIA="input-method and keyboard"
check "gtk, keys between texts" "$(cat "$LAB/gtk2.out")"

# A preedit shows and is replaced: only the committed text stays
swaymsg -q "exec python3 $HERE/gtk-entry.py $LAB/gtk3.out"
wait_title '"name": "imtype-gtk"'; sleep 0.5
"$IMTYPE" text "one " > /dev/null; "$IMTYPE" preedit "tw" > /dev/null; "$IMTYPE" preedit "two thr" > /dev/null
"$IMTYPE" text "two three" > /dev/null
sleep 0.3; swaymsg -q '[title="imtype-gtk"] kill'; sleep 0.2
EXPECT="one two three"; VIA="input-method"
check "gtk, preedit then text" "$(cat "$LAB/gtk3.out")"

for ime in off on; do
    flags=""; [ $ime = on ] && flags="--enable-wayland-ime --wayland-text-input-version=3"
    swaymsg -q "exec chromium --ozone-platform=wayland $flags --password-store=basic --use-mock-keychain --no-first-run \
        --no-default-browser-check --user-data-dir=$LAB/chromium-$ime --class=lab-chromium --app=file://$HERE/page.html"
    wait_title '"name": "T:'; sleep 1
    type_sample
    sleep 0.3
    got=$(swaymsg -t get_tree | python3 -c 'import json,sys
def walk(n):
    if (n.get("name") or "").startswith("T:"): print(json.loads(n["name"][2:]), end=""); sys.exit()
    for c in n.get("nodes",[])+n.get("floating_nodes",[]): walk(c)
walk(json.load(sys.stdin))')
    pkill -f "user-data-dir=$LAB/chromium-$ime"; sleep 0.5
    EXPECT="$SAMPLE"
    check "chromium, ime $ime" "$got"
done
exit $FAIL
