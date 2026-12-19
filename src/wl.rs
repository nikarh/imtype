//! The Wayland side: an input method (`zwp_input_method_v2`) for fields that take text from one, and a virtual
//! keyboard (`zwp_virtual_keyboard_v1`) for the rest.
//!
//! Nothing here waits for a time to pass. Before each request the daemon makes a round trip to the compositor, so the
//! input method's state is the one for the window focused now; after it, another, so the reply goes out once the
//! compositor has handled every key and string.

use std::io::Write as _;
use std::os::fd::AsFd as _;
use std::time::{Duration, Instant};

/// How long an app gets to answer the input method, for apps that never do
/// How long a new daemon waits for a field that has focus to turn its text input on for it
const STARTUP_TIMEOUT: Duration = Duration::from_millis(300);

use rustix::event::{PollFd, PollFlags, Timespec, poll};
use rustix::fs::{MemfdFlags, memfd_create};
use wayland_client::protocol::{wl_registry, wl_seat};
use wayland_client::{Connection, Dispatch, EventQueue, QueueHandle, delegate_noop};
use wayland_protocols_misc::zwp_input_method_v2::client::{
    zwp_input_method_manager_v2, zwp_input_method_v2,
};
use wayland_protocols_misc::zwp_virtual_keyboard_v1::client::{
    zwp_virtual_keyboard_manager_v1, zwp_virtual_keyboard_v1,
};

use crate::keymap::{Keymap, Stroke};
use crate::protocol::{Modifier, Response, Via};

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("no Wayland display: {0}")]
    Connect(#[from] wayland_client::ConnectError),
    #[error("Wayland: {0}")]
    Dispatch(#[from] wayland_client::DispatchError),
    #[error("the compositor has no {0}")]
    Missing(&'static str),
    #[error("keymap: {0}")]
    Keymap(#[from] std::io::Error),
}

#[derive(Default)]
struct State {
    seat: Option<wl_seat::WlSeat>,
    im_manager: Option<zwp_input_method_manager_v2::ZwpInputMethodManagerV2>,
    vk_manager: Option<zwp_virtual_keyboard_manager_v1::ZwpVirtualKeyboardManagerV1>,
    /// Whether the focused field takes text from the input method: as of the last done event, and as being sent
    active: bool,
    pending_active: bool,
    /// Done events so far: commit wants this number back
    serial: u32,
    /// Activations so far: a field that didn't answer text is waited for again once it is activated anew
    activations: u32,
    /// Another input method (fcitx, ibus) has the seat
    unavailable: bool,
}

pub struct Typer {
    conn: Connection,
    queue: EventQueue<State>,
    state: State,
    im: Option<zwp_input_method_v2::ZwpInputMethodV2>,
    keyboard: Option<zwp_virtual_keyboard_v1::ZwpVirtualKeyboardV1>,
    keymap: Keymap,
    /// A preedit is showing: text replaces it
    preedit: bool,
    started: Instant,
    /// How long an app gets to answer an input method commit
    answer_timeout: Duration,
    /// The activation in which the field didn't answer text in time (foot never does): text isn't waited for until
    /// it is activated again
    silent: Option<u32>,
}

impl Typer {
    pub fn connect(answer_timeout: Duration) -> Result<Self, Error> {
        let conn = Connection::connect_to_env()?;
        let mut queue = conn.new_event_queue();
        let qh = queue.handle();
        conn.display().get_registry(&qh, ());
        let mut state = State::default();
        queue.roundtrip(&mut state)?;
        let seat = state.seat.clone().ok_or(Error::Missing("seat"))?;
        if state.vk_manager.is_none() {
            return Err(Error::Missing(
                "virtual keyboard (zwp_virtual_keyboard_manager_v1)",
            ));
        }
        let im = state
            .im_manager
            .as_ref()
            .map(|m| m.get_input_method(&seat, &qh, ()));
        queue.roundtrip(&mut state)?;
        if im.is_none() {
            tracing::warn!("the compositor has no input method protocol: typing everything");
        }
        let mut typer = Self {
            conn,
            queue,
            state,
            im,
            keyboard: None,
            keymap: Keymap::default(),
            preedit: false,
            started: Instant::now(),
            answer_timeout,
            silent: None,
        };
        // The keyboard is there from the start, with a keymap, rather than made when the first key is due
        typer.upload_keymap()?;
        if typer.im.is_some() && !typer.state.active {
            // A field that already has focus hears of the new input method now, and turns its text input on again a
            // moment later: the first request would otherwise find no input method and type
            typer.answer(STARTUP_TIMEOUT)?;
        }
        Ok(typer)
    }

    pub fn connection(&self) -> &Connection {
        &self.conn
    }

    /// Handles the compositor's events that have arrived, without waiting
    pub fn dispatch(&mut self) -> Result<(), Error> {
        if let Some(guard) = self.queue.prepare_read() {
            // Nothing to read is fine: the fd was readable or this is a spurious wake
            let _ = guard.read();
        }
        self.queue.dispatch_pending(&mut self.state)?;
        Ok(())
    }

    fn input_method(&self) -> Option<zwp_input_method_v2::ZwpInputMethodV2> {
        self.im
            .clone()
            .filter(|_| self.state.active && !self.state.unavailable)
    }

    pub fn status(&mut self) -> Result<Response, Error> {
        self.queue.roundtrip(&mut self.state)?;
        Ok(Response::done(if self.input_method().is_some() {
            Via::InputMethod
        } else {
            Via::Keyboard
        }))
    }

    pub fn text(&mut self, text: &str) -> Result<Response, Error> {
        self.queue.roundtrip(&mut self.state)?;
        if let Some(im) = self.input_method() {
            if self.preedit {
                im.set_preedit_string(String::new(), 0, 0);
                self.preedit = false;
            }
            im.commit_string(text.to_owned());
            im.commit(self.state.serial);
            self.acknowledged(false)?;
            return Ok(Response::done(Via::InputMethod));
        }
        self.preedit = false;
        let runs = self.keymap.runs(text);
        if runs.first().is_some_and(|r| r.keymap.is_none()) {
            self.refresh_keymap()?;
        }
        for run in runs {
            if let Some(keymap) = run.keymap {
                self.upload(&keymap)?;
            }
            for stroke in run.strokes {
                self.press(stroke)?;
            }
        }
        self.queue.roundtrip(&mut self.state)?;
        Ok(Response::done(Via::Keyboard))
    }

    pub fn preedit(&mut self, text: &str) -> Result<Response, Error> {
        self.queue.roundtrip(&mut self.state)?;
        let Some(im) = self.input_method() else {
            return Ok(Response::done(Via::Nothing));
        };
        let end = i32::try_from(text.len()).unwrap_or(i32::MAX);
        im.set_preedit_string(text.to_owned(), end, end);
        im.commit(self.state.serial);
        self.preedit = !text.is_empty();
        self.acknowledged(true)?;
        Ok(Response::done(Via::InputMethod))
    }

    pub fn key(&mut self, name: &str, modifiers: &[Modifier]) -> Result<Response, Error> {
        let Some((keymap, stroke)) = self.keymap.key(name, modifiers) else {
            return Ok(Response::failed(format!("unknown key {name}")));
        };
        self.queue.roundtrip(&mut self.state)?;
        if let Some(keymap) = keymap {
            self.upload(&keymap)?;
        } else {
            self.refresh_keymap()?;
        }
        self.press(stroke)?;
        if self.input_method().is_some() {
            // A field that takes text from the input method reports what the key did there the same way (GTK
            // handles keys later than input method text, so the next text could land before this key otherwise)
            self.acknowledged(false)?;
        } else {
            self.queue.roundtrip(&mut self.state)?;
        }
        Ok(Response::done(Via::Keyboard))
    }

    /// Waits for the app to take in what the input method committed: it answers with its new state (text-input-v3
    /// commit), which the compositor passes on as a done event. Keys sent before that can reach the app ahead of the
    /// text (GTK holds them back meanwhile). An app that never answers text is given the answer timeout once.
    ///
    /// A preedit is always waited for: every app reports it (its cursor moves), and a commit that crosses that report
    /// in flight carries an old serial, which the app is right to drop. Text and keys are only waited for until the
    /// field once doesn't answer them in time (foot never does).
    fn acknowledged(&mut self, always: bool) -> Result<(), Error> {
        if !always && self.silent == Some(self.state.activations) {
            return self.conn.flush().map_err(|e| Error::Dispatch(e.into()));
        }
        if !self.answer(self.answer_timeout)? && !always {
            tracing::debug!("no answer from the app: not waiting for its text and keys again");
            self.silent = Some(self.state.activations);
        }
        Ok(())
    }

    /// Waits for the compositor's next done event, up to `timeout`; false if none came
    fn answer(&mut self, timeout: Duration) -> Result<bool, Error> {
        let before = self.state.serial;
        self.conn.flush().map_err(|e| Error::Dispatch(e.into()))?;
        let deadline = Instant::now() + timeout;
        while self.state.serial == before {
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Ok(false);
            }
            let Some(guard) = self.queue.prepare_read() else {
                self.queue.dispatch_pending(&mut self.state)?;
                continue;
            };
            let ready = {
                let fd = guard.connection_fd();
                let mut fds = [PollFd::new(&fd, PollFlags::IN)];
                let timeout = Timespec::try_from(left).ok();
                poll(&mut fds, timeout.as_ref()).map_err(std::io::Error::from)?;
                !fds[0].revents().is_empty()
            };
            if ready {
                let _ = guard.read();
            }
            self.queue.dispatch_pending(&mut self.state)?;
        }
        Ok(true)
    }

    /// Uploads the keymap again, changed so the compositor can't skip it: see `Keymap::refreshed`
    fn refresh_keymap(&mut self) -> Result<(), Error> {
        if self.keyboard.is_none() {
            return self.upload_keymap();
        }
        let text = self.keymap.refreshed();
        self.upload(&text)
    }

    fn upload_keymap(&mut self) -> Result<(), Error> {
        let qh = self.queue.handle();
        let keyboard = if let Some(k) = &self.keyboard {
            k.clone()
        } else {
            let manager = self
                .state
                .vk_manager
                .as_ref()
                .ok_or(Error::Missing("virtual keyboard"))?;
            let seat = self.state.seat.as_ref().ok_or(Error::Missing("seat"))?;
            let k = manager.create_virtual_keyboard(seat, &qh, ());
            self.keyboard = Some(k.clone());
            k
        };
        let text = self.keymap.text();
        self.upload_with(&keyboard, &text)
    }

    fn upload(&mut self, text: &str) -> Result<(), Error> {
        let keyboard = self
            .keyboard
            .clone()
            .ok_or(Error::Missing("virtual keyboard"))?;
        self.upload_with(&keyboard, text)
    }

    fn upload_with(
        &mut self,
        keyboard: &zwp_virtual_keyboard_v1::ZwpVirtualKeyboardV1,
        text: &str,
    ) -> Result<(), Error> {
        let fd =
            memfd_create("imtype-keymap", MemfdFlags::CLOEXEC).map_err(std::io::Error::from)?;
        let mut file = std::fs::File::from(fd);
        file.write_all(text.as_bytes())?;
        let size =
            u32::try_from(text.len()).map_err(|_| std::io::Error::other("keymap too large"))?;
        // xkb_v1
        keyboard.keymap(1, file.as_fd(), size);
        keyboard.modifiers(0, 0, 0, 0);
        // The keymap is in before any key that uses it: requests are handled in order, and this makes sure the
        // compositor compiled it (a keymap it rejects ends the connection here, not halfway through the text)
        self.queue.roundtrip(&mut self.state)?;
        Ok(())
    }

    fn press(&mut self, stroke: Stroke) -> Result<(), Error> {
        let keyboard = self
            .keyboard
            .clone()
            .ok_or(Error::Missing("virtual keyboard"))?;
        let time = self.time();
        let modifiers: Vec<u32> = Keymap::modifier_codes(stroke.mask).collect();
        for &code in &modifiers {
            keyboard.key(time, code, 1);
        }
        if stroke.mask != 0 {
            keyboard.modifiers(stroke.mask, 0, 0, 0);
        }
        keyboard.key(time, stroke.code, 1);
        keyboard.key(time, stroke.code, 0);
        for &code in modifiers.iter().rev() {
            keyboard.key(time, code, 0);
        }
        if stroke.mask != 0 {
            keyboard.modifiers(0, 0, 0, 0);
        }
        self.conn.flush().map_err(|e| Error::Dispatch(e.into()))?;
        Ok(())
    }

    fn time(&self) -> u32 {
        // Milliseconds, wrapping as the protocol's do
        u32::try_from(self.started.elapsed().as_millis() % (u128::from(u32::MAX) + 1)).unwrap_or(0)
    }
}

impl Dispatch<wl_registry::WlRegistry, ()> for State {
    fn event(
        state: &mut Self,
        registry: &wl_registry::WlRegistry,
        event: wl_registry::Event,
        (): &(),
        _: &Connection,
        qh: &QueueHandle<Self>,
    ) {
        if let wl_registry::Event::Global {
            name,
            interface,
            version,
        } = event
        {
            match interface.as_str() {
                "wl_seat" if state.seat.is_none() => {
                    state.seat = Some(registry.bind(name, version.min(1), qh, ()));
                }
                "zwp_input_method_manager_v2" => {
                    state.im_manager = Some(registry.bind(name, 1, qh, ()));
                }
                "zwp_virtual_keyboard_manager_v1" => {
                    state.vk_manager = Some(registry.bind(name, 1, qh, ()));
                }
                _ => {}
            }
        }
    }
}

impl Dispatch<zwp_input_method_v2::ZwpInputMethodV2, ()> for State {
    fn event(
        state: &mut Self,
        _: &zwp_input_method_v2::ZwpInputMethodV2,
        event: zwp_input_method_v2::Event,
        (): &(),
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        match event {
            zwp_input_method_v2::Event::Activate => {
                state.pending_active = true;
                state.activations = state.activations.wrapping_add(1);
            }
            zwp_input_method_v2::Event::Deactivate => state.pending_active = false,
            zwp_input_method_v2::Event::Done => {
                state.serial = state.serial.wrapping_add(1);
                state.active = state.pending_active;
                tracing::debug!(active = state.active, "input method state");
            }
            zwp_input_method_v2::Event::Unavailable => {
                tracing::warn!("another input method has the seat: typing everything");
                state.unavailable = true;
            }
            _ => {}
        }
    }
}

delegate_noop!(State: ignore wl_seat::WlSeat);
delegate_noop!(State: zwp_input_method_manager_v2::ZwpInputMethodManagerV2);
delegate_noop!(State: zwp_virtual_keyboard_manager_v1::ZwpVirtualKeyboardManagerV1);
delegate_noop!(State: zwp_virtual_keyboard_v1::ZwpVirtualKeyboardV1);
