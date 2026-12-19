//! The virtual keyboard's keymap: every character to type gets a key of its own, with that character on its only
//! level, so what's typed doesn't depend on the layout the user has chosen or on modifiers.
//!
//! Characters get keycodes from the main block of letter keys only. Apps such as Chromium and terminals act on some
//! keycodes themselves whatever the keymap puts on them (1 as Escape, 14 as Backspace, 15 as Tab), and others are
//! media, power or function keys; the letter keys are read for their symbol only. The block has 47 keys: text with
//! more distinct characters is typed in runs, with a new keymap between them.

use std::collections::HashMap;
use std::fmt::Write as _;

use crate::protocol::Modifier;

/// Lock keys, left out of the pool: an app may track their state
const LOCKS: [u32; 3] = [58, 69, 70];

/// The keys characters go on: Linux input keycodes (evdev, xkb's are these plus 8) up to 247, the last one X11 can
/// carry, except named, modifier and lock keys. A key gets a new character only once all the others are taken: X11
/// apps (through `XWayland`) read the keymap after the keys that came with it, so a key that just changed meaning can
/// type the new character. The more keys, the longer ago its last use.
fn pool() -> impl Iterator<Item = u32> {
    (2..=247).filter(|code| {
        !NAMED.iter().any(|n| n.1 == *code)
            && !MODIFIERS.iter().any(|m| m.2 == *code)
            && !LOCKS.contains(code)
            && fixed_codes().all(|f| f != *code)
    })
}

fn fixed_codes() -> impl Iterator<Item = u32> {
    ['\n', '\t'].into_iter().filter_map(fixed)
}

/// Keys with their usual meaning, always in the keymap: (name, evdev code)
const NAMED: [(&str, u32); 11] = [
    ("Escape", 1),
    ("BackSpace", 14),
    ("Tab", 15),
    ("Return", 28),
    ("Home", 102),
    ("Up", 103),
    ("Left", 105),
    ("Right", 106),
    ("End", 107),
    ("Down", 108),
    ("Delete", 111),
];

/// Modifier keys: (modifier, keysym, evdev code, xkb real modifier, its mask)
const MODIFIERS: [(Modifier, &str, u32, &str, u32); 4] = [
    (Modifier::Shift, "Shift_L", 42, "Shift", 1),
    (Modifier::Ctrl, "Control_L", 29, "Control", 4),
    (Modifier::Alt, "Alt_L", 56, "Mod1", 8),
    (Modifier::Super, "Super_L", 125, "Mod4", 64),
];

/// One key press: its code, and the modifier mask to hold while it's down
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Stroke {
    pub code: u32,
    pub mask: u32,
}

pub struct Keymap {
    /// The character on each pool key, and when it was last typed
    keys: HashMap<char, (u32, u64)>,
    clock: u64,
    /// Which of two otherwise equal keymaps `text` makes: see `refreshed`
    variant: bool,
}

impl Default for Keymap {
    /// Printable ASCII is on its keys from the start, typed long ago: text in it never changes the keymap
    fn default() -> Self {
        let mut keymap = Self {
            keys: HashMap::new(),
            clock: 0,
            variant: false,
        };
        let ascii: Vec<char> = (' '..='~').collect();
        keymap.assign(&ascii);
        keymap
    }
}

impl Keymap {
    /// Splits text into runs that fit one keymap, each with its strokes, and the keymap to upload before it when it
    /// had to change.
    pub fn runs(&mut self, text: &str) -> Vec<Run> {
        let mut runs = Vec::new();
        let mut chars = text.chars().peekable();
        while chars.peek().is_some() {
            // The run: as many characters as fit, keeping the keys it uses
            let mut needed: Vec<char> = Vec::new();
            let mut run: Vec<char> = Vec::new();
            while let Some(&c) = chars.peek() {
                if fixed(c).is_none() && !needed.contains(&c) {
                    if needed.len() == pool().count() {
                        break;
                    }
                    needed.push(c);
                }
                run.push(c);
                chars.next();
            }
            // The keymap as it is for this run: a later run may move these characters
            let keymap = self.assign(&needed).then(|| self.text());
            let strokes = run.iter().filter_map(|&c| self.stroke(c)).collect();
            runs.push(Run { keymap, strokes });
        }
        runs
    }

    /// The stroke for a key with modifiers: a named one, such as Return, or a single character, such as the u of
    /// ctrl+u. A character may need a new keymap first, returned with it.
    pub fn key(&mut self, name: &str, modifiers: &[Modifier]) -> Option<(Option<String>, Stroke)> {
        if let Some(&(_, code)) = NAMED.iter().find(|(n, _)| n.eq_ignore_ascii_case(name)) {
            let mask = mask(modifiers);
            return Some((None, Stroke { code, mask }));
        }
        let mut chars = name.chars();
        let (Some(c), None) = (chars.next(), chars.next()) else {
            return None;
        };
        // Ctrl+U and Ctrl+Shift+U are the same key with different modifiers: the character is the lowercase one
        let c = c.to_lowercase().next().unwrap_or(c);
        let mut run = self.runs(&c.to_string()).pop()?;
        let mut stroke = run.strokes.pop()?;
        stroke.mask |= mask(modifiers);
        Some((run.keymap, stroke))
    }

    /// The modifier keys for a mask, to press around a stroke
    pub fn modifier_codes(mask: u32) -> impl Iterator<Item = u32> {
        MODIFIERS
            .into_iter()
            .filter(move |m| mask & m.4 != 0)
            .map(|m| m.2)
    }

    fn stroke(&mut self, c: char) -> Option<Stroke> {
        if let Some(code) = fixed(c) {
            return Some(Stroke { code, mask: 0 });
        }
        self.clock += 1;
        let entry = self.keys.get_mut(&c)?;
        entry.1 = self.clock;
        Some(Stroke {
            code: entry.0,
            mask: 0,
        })
    }

    /// Puts the characters on keys, keeping those already there; true when anything moved
    fn assign(&mut self, needed: &[char]) -> bool {
        let missing: Vec<char> = needed
            .iter()
            .copied()
            .filter(|c| !self.keys.contains_key(c))
            .collect();
        if missing.is_empty() {
            return false;
        }
        let mut free: Vec<u32> = pool()
            .filter(|code| !self.keys.values().any(|(k, _)| k == code))
            .collect();
        // Not enough free keys: the least recently typed characters that this run doesn't need give theirs up
        let mut evictable: Vec<(char, u32, u64)> = self
            .keys
            .iter()
            .filter(|(c, _)| !needed.contains(c))
            .map(|(&c, &(k, t))| (c, k, t))
            .collect();
        evictable.sort_by_key(|e| std::cmp::Reverse(e.2));
        while free.len() < missing.len() {
            let Some((c, code, _)) = evictable.pop() else {
                break;
            };
            self.keys.remove(&c);
            free.push(code);
        }
        for (c, code) in missing.into_iter().zip(free) {
            self.keys.insert(c, (code, self.clock));
        }
        true
    }

    /// The same keymap, but different from the one uploaded last, to upload before a request's first key.
    ///
    /// Smithay (niri, up to its 26.04 release; fixed upstream) only passes a virtual keyboard's keymap on when it
    /// differs from the last one it sent, and a window that binds its keyboard later gets the compositor's own keymap
    /// instead. An identical keymap would be skipped, so the two variants differ by an unused key. On other
    /// compositors this is one more keymap event.
    pub fn refreshed(&mut self) -> String {
        self.variant = !self.variant;
        self.text()
    }

    /// The keymap in xkb's text format, NUL-terminated as the protocol wants
    pub fn text(&self) -> String {
        let mut codes = String::new();
        let mut symbols = String::new();
        let mut key = |code: u32, sym: &str| {
            let _ = writeln!(codes, "    <K{code}> = {};", code + 8);
            let _ = writeln!(symbols, "    key <K{code}> {{ [ {sym} ] }};");
        };
        for (name, code) in NAMED {
            key(code, name);
        }
        if self.variant {
            // Never pressed: keycode 0 is reserved
            key(0, "VoidSymbol");
        }
        for (_, sym, code, _, _) in MODIFIERS {
            key(code, sym);
        }
        let mut chars: Vec<_> = self.keys.iter().collect();
        chars.sort_by_key(|(_, (code, _))| *code);
        for (&c, &(code, _)) in chars {
            key(code, &format!("0x{:x}", keysym(c)));
        }
        for (_, _, code, real, _) in MODIFIERS {
            let _ = writeln!(symbols, "    modifier_map {real} {{ <K{code}> }};");
        }
        format!(
            "xkb_keymap {{\n  xkb_keycodes \"imtype\" {{\n    minimum = 8;\n    maximum = 255;\n{codes}  }};\n  \
             xkb_types \"imtype\" {{ include \"complete\" }};\n  \
             xkb_compatibility \"imtype\" {{ include \"complete\" }};\n  \
             xkb_symbols \"imtype\" {{\n{symbols}  }};\n}};\n\0"
        )
    }
}

pub struct Run {
    pub keymap: Option<String>,
    pub strokes: Vec<Stroke>,
}

/// Characters typed with a named key rather than a pool key
fn fixed(c: char) -> Option<u32> {
    match c {
        '\n' => Some(28),
        '\t' => Some(15),
        _ => None,
    }
}

fn mask(modifiers: &[Modifier]) -> u32 {
    MODIFIERS
        .iter()
        .filter(|m| modifiers.contains(&m.0))
        .fold(0, |mask, m| mask | m.4)
}

/// X11 keysyms: Latin-1 is its own code point, the rest of Unicode is `0x0100_0000` plus it
fn keysym(c: char) -> u32 {
    let cp = u32::from(c);
    if (0x20..=0x7e).contains(&cp) || (0xa0..=0xff).contains(&cp) {
        cp
    } else {
        0x0100_0000 + cp
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn same_characters_keep_their_keys() {
        let mut keymap = Keymap::default();
        let first = keymap.runs("привет");
        assert_eq!(first.len(), 1);
        assert!(first[0].keymap.is_some());
        let again = keymap.runs("пир");
        assert!(again[0].keymap.is_none());
        assert_eq!(first[0].strokes[0], again[0].strokes[0]);
    }

    #[test]
    fn ascii_needs_no_new_keymap() {
        let runs = Keymap::default().runs("Hello, World! ~`{}|\\ 1234567890");
        assert_eq!(runs.len(), 1);
        assert!(runs[0].keymap.is_none());
    }

    #[test]
    fn many_characters_split_into_runs() {
        let text: String = ('Ā'..='ſ').chain('Ѐ'..='ӿ').collect();
        let runs = Keymap::default().runs(&text);
        assert_eq!(
            runs.iter().map(|r| r.strokes.len()).sum::<usize>(),
            text.chars().count()
        );
        assert!(runs.len() >= 2);
        assert!(runs.iter().all(|r| r.keymap.is_some()));
        // Each run's keymap has its own characters on it
        for run in &runs {
            let keymap = run.keymap.as_ref().unwrap();
            for stroke in &run.strokes {
                assert!(keymap.contains(&format!("<K{}>", stroke.code)));
            }
        }
        assert!(
            runs[0].keymap.as_ref().unwrap().contains("0x1000100 "),
            "the first run has Ā"
        );
    }

    #[test]
    fn newline_is_return_and_never_a_pool_key() {
        let runs = Keymap::default().runs("a\nb");
        assert_eq!(runs[0].strokes[1], Stroke { code: 28, mask: 0 });
        assert!(
            runs[0]
                .strokes
                .iter()
                .all(|s| s.code != 1 && s.code != 14 && s.code != 15 || s.code == 28)
        );
    }

    #[test]
    fn refreshed_keymaps_alternate() {
        let mut keymap = Keymap::default();
        let first = keymap.text();
        let second = keymap.refreshed();
        assert_ne!(first, second);
        assert_eq!(keymap.text(), second);
        assert_eq!(keymap.refreshed(), first);
        // The characters keep their keys
        let runs = keymap.runs("abc");
        assert!(runs[0].keymap.is_none());
    }

    #[test]
    fn keysyms() {
        assert_eq!(keysym('a'), 0x61);
        assert_eq!(keysym('é'), 0xe9);
        assert_eq!(keysym('ж'), 0x0100_0436);
    }
}
