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

/// Linux input keycodes (evdev): xkb's are these plus 8
const POOL: [u32; 47] = [
    2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, // 1 … =
    16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, // q … ]
    30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, // a … `
    43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, // \ … /
];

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

#[derive(Default)]
pub struct Keymap {
    /// The character on each pool key, and when it was last typed
    keys: HashMap<char, (u32, u64)>,
    clock: u64,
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
                    if needed.len() == POOL.len() {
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

    /// The stroke for a named key, such as Return, with modifiers
    pub fn key(name: &str, modifiers: &[Modifier]) -> Option<Stroke> {
        let code = NAMED.iter().find(|(n, _)| n.eq_ignore_ascii_case(name))?.1;
        Some(Stroke {
            code,
            mask: mask(modifiers),
        })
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
        let mut free: Vec<u32> = POOL
            .iter()
            .copied()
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
        let first = keymap.runs("hello");
        assert_eq!(first.len(), 1);
        assert!(first[0].keymap.is_some());
        let again = keymap.runs("hole");
        assert!(again[0].keymap.is_none());
        assert_eq!(first[0].strokes[0], again[0].strokes[0]);
    }

    #[test]
    fn many_characters_split_into_runs() {
        let text: String = ('a'..='z').chain('A'..='Z').chain('а'..='я').collect();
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
            runs[0].keymap.as_ref().unwrap().contains("0x61 "),
            "the first run has a"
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
    fn keysyms() {
        assert_eq!(keysym('a'), 0x61);
        assert_eq!(keysym('é'), 0xe9);
        assert_eq!(keysym('ж'), 0x0100_0436);
    }
}
