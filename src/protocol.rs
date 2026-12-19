//! The requests a client sends and the daemon's replies: one JSON object per line, in both directions.
//!
//! ```text
//! → {"type":"text","text":"Hello, мир"}
//! ← {"ok":true,"via":"input-method"}
//! → {"type":"key","key":"Return","modifiers":["shift"]}
//! ← {"ok":true,"via":"keyboard"}
//! ```
//!
//! The reply comes once the compositor has processed everything the request sent, so a client that waits for it can
//! send the next request knowing the order holds.

use serde::{Deserialize, Serialize};

#[derive(Debug, Deserialize, Serialize)]
#[serde(tag = "type", rename_all = "kebab-case")]
pub enum Request {
    /// Insert text where the cursor is: through the input method when the focused field has one, typed otherwise
    Text { text: String },
    /// Show text as not yet final (underlined, replaced by the next preedit or text). Only through the input method:
    /// with a keyboard, nothing is shown and the reply says so
    Preedit { text: String },
    /// Press and release a key, with modifiers held: Return, Tab, `BackSpace`, Escape, Delete, Left, Right, Up, Down,
    /// Home, End
    Key {
        key: String,
        #[serde(default)]
        modifiers: Vec<Modifier>,
    },
    /// How text would be delivered right now, without sending any
    Status,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum Modifier {
    Shift,
    Ctrl,
    Alt,
    Super,
}

/// How a request reached the focused window
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum Via {
    /// `zwp_input_method_v2`: the focused field takes text from an input method (text-input-v3)
    InputMethod,
    /// `zwp_virtual_keyboard_v1`, with a keymap of its own
    Keyboard,
    /// Nothing was sent (a preedit with no input method to show it)
    Nothing,
}

#[derive(Debug, Deserialize, Serialize)]
pub struct Response {
    pub ok: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub via: Option<Via>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

impl Response {
    pub fn done(via: Via) -> Self {
        Self {
            ok: true,
            via: Some(via),
            error: None,
        }
    }

    pub fn failed(error: impl Into<String>) -> Self {
        Self {
            ok: false,
            via: None,
            error: Some(error.into()),
        }
    }
}
