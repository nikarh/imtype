//! imtype: types text into the focused Wayland window, through an input method where the field has one and a
//! virtual keyboard of its own where it doesn't. See README.md.

mod daemon;
mod keymap;
mod protocol;
mod wl;

// musl's allocator is slow and keeps what is freed: mimalloc replaces it in the static build.
#[cfg(target_env = "musl")]
extern crate libmimalloc_sys as _;

use std::fs::File;
use std::io::{BufRead as _, BufReader, ErrorKind, Read as _, Write as _};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::time::Duration;

use rustix::fs::{FlockOperation, flock};

use crate::protocol::{Modifier, Request, Response};

const USAGE: &str = "\
Usage:
  imtype text TEXT        insert text (- reads it from stdin)
  imtype preedit TEXT     show text as not yet final, where the field takes it from an input method
  imtype key [MOD+]KEY    press a key: Return, Tab, BackSpace, Escape, Delete, Left, Right, Up, Down, Home, End;
                          modifiers shift, ctrl, alt, super (shift+Return)
  imtype status           how text would be delivered now: input-method or keyboard
  imtype daemon           the daemon, with the listening socket as stdin; clients start it themselves

Options:
  -V, --version           print the version
  --idle SECS             how long a daemon this starts stays without requests (default 600, 0: for good)
  --answer-timeout MS     how long the daemon waits for an app to take in what the input method sent (default
                          1000; a busy app can need more; also IMTYPE_ANSWER_TIMEOUT)

Environment:
  IMTYPE_SOCKET           the daemon's socket, instead of $XDG_RUNTIME_DIR/imtype-<display>.sock

The reply is printed as JSON; the exit status is 1 when it isn't ok.
";

fn main() -> ExitCode {
    tracing_subscriber::fmt()
        .with_env_filter(tracing_subscriber::EnvFilter::from_default_env())
        .with_writer(std::io::stderr)
        .init();
    match run() {
        Ok(code) => code,
        Err(e) => {
            let _ = writeln!(std::io::stderr(), "imtype: {e}");
            ExitCode::FAILURE
        }
    }
}

fn run() -> Result<ExitCode, Box<dyn std::error::Error>> {
    let mut args = pico_args::Arguments::from_env();
    if args.contains(["-h", "--help"]) {
        std::io::stdout().write_all(USAGE.as_bytes())?;
        return Ok(ExitCode::SUCCESS);
    }
    if args.contains(["-V", "--version"]) {
        writeln!(std::io::stdout(), "imtype {}", env!("IMTYPE_VERSION"))?;
        return Ok(ExitCode::SUCCESS);
    }
    let idle = Duration::from_secs(args.opt_value_from_str("--idle")?.unwrap_or(600));
    let answer = match args.opt_value_from_str::<_, u64>("--answer-timeout")? {
        Some(ms) => ms,
        None => std::env::var("IMTYPE_ANSWER_TIMEOUT")
            .ok()
            .and_then(|v| v.parse().ok())
            .unwrap_or(1000),
    };
    let answer = Duration::from_millis(answer);
    let command: String = args.free_from_str()?;
    let socket = socket_path()?;
    let request = match command.as_str() {
        "daemon" => {
            daemon::run(&socket, idle, answer)?;
            return Ok(ExitCode::SUCCESS);
        }
        "text" => Request::Text {
            text: text_arg(&mut args)?,
        },
        "preedit" => Request::Preedit {
            text: text_arg(&mut args)?,
        },
        "key" => {
            let spec: String = args.free_from_str()?;
            let mut parts: Vec<&str> = spec.split('+').collect();
            let key = parts.pop().unwrap_or_default().to_owned();
            let modifiers = parts.into_iter().map(modifier).collect::<Result<_, _>>()?;
            Request::Key { key, modifiers }
        }
        "status" => Request::Status,
        other => return Err(format!("unknown command {other}\n\n{USAGE}").into()),
    };
    let response = send(&socket, &request, idle, answer)?;
    let mut out = serde_json::to_vec(&response)?;
    out.push(b'\n');
    std::io::stdout().write_all(&out)?;
    Ok(if response.ok {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    })
}

fn text_arg(args: &mut pico_args::Arguments) -> Result<String, Box<dyn std::error::Error>> {
    let text: String = args.free_from_str()?;
    if text != "-" {
        return Ok(text);
    }
    let mut stdin = String::new();
    std::io::stdin().read_to_string(&mut stdin)?;
    Ok(stdin)
}

fn modifier(name: &str) -> Result<Modifier, String> {
    match name.to_ascii_lowercase().as_str() {
        "shift" => Ok(Modifier::Shift),
        "ctrl" | "control" => Ok(Modifier::Ctrl),
        "alt" => Ok(Modifier::Alt),
        "super" | "logo" => Ok(Modifier::Super),
        _ => Err(format!("unknown modifier {name}")),
    }
}

/// One daemon per Wayland display: `$XDG_RUNTIME_DIR/imtype-<display>.sock`
fn socket_path() -> Result<PathBuf, String> {
    if let Some(path) = std::env::var_os("IMTYPE_SOCKET") {
        return Ok(PathBuf::from(path));
    }
    let runtime = std::env::var_os("XDG_RUNTIME_DIR").ok_or("XDG_RUNTIME_DIR is not set")?;
    let display = std::env::var("WAYLAND_DISPLAY").unwrap_or_else(|_| "wayland-0".into());
    let name = Path::new(&display)
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("wayland-0")
        .to_owned();
    Ok(Path::new(&runtime).join(format!("imtype-{name}.sock")))
}

/// Sends the request, starting a daemon if none listens; a daemon that exits for idleness just as this connects
/// closes the connection without a reply, and then a new one is started
fn send(
    socket: &Path,
    request: &Request,
    idle: Duration,
    answer: Duration,
) -> Result<Response, Box<dyn std::error::Error>> {
    let mut line = serde_json::to_vec(request)?;
    line.push(b'\n');
    for _ in 0..3 {
        let mut stream = connect(socket, idle, answer)?;
        stream.write_all(&line)?;
        let mut reply = String::new();
        BufReader::new(&stream).read_line(&mut reply)?;
        if !reply.is_empty() {
            return Ok(serde_json::from_str(&reply)?);
        }
    }
    Err("the daemon closed the connection without replying".into())
}

fn connect(socket: &Path, idle: Duration, answer: Duration) -> std::io::Result<UnixStream> {
    if let Ok(stream) = UnixStream::connect(socket) {
        return Ok(stream);
    }
    let lock = File::create(daemon::lock_path(socket))?;
    flock(&lock, FlockOperation::LockExclusive)?;
    if let Ok(stream) = UnixStream::connect(socket) {
        return Ok(stream);
    }
    // Nothing listens: a socket file left by a daemon that crashed goes, and a new daemon gets a bound one
    match std::fs::remove_file(socket) {
        Err(e) if e.kind() != ErrorKind::NotFound => return Err(e),
        _ => {}
    }
    let listener = UnixListener::bind(socket)?;
    Command::new(std::env::current_exe()?)
        .args([
            "--idle",
            &idle.as_secs().to_string(),
            "--answer-timeout",
            &answer.as_millis().to_string(),
            "daemon",
        ])
        .stdin(Stdio::from(std::os::fd::OwnedFd::from(listener)))
        .stdout(Stdio::null())
        // A caller reading this client's output to its end would otherwise wait for the daemon too
        .stderr(Stdio::null())
        .process_group(0)
        .spawn()?;
    // The socket listens from the moment it was bound: this connection waits in its backlog until the daemon is up
    UnixStream::connect(socket)
}

use std::os::unix::process::CommandExt as _;
