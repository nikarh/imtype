//! The daemon: one Wayland connection, a listening socket, and the clients connected to it, in one poll loop.
//!
//! It is started with the listening socket as its stdin, already bound by the client that started it (or by systemd,
//! `StandardInput=socket`), so a client never connects before it listens. With no request for `idle` it removes the
//! socket and exits, under the same lock clients take to start one, so none is lost in between.

use std::fs::File;
use std::io::{ErrorKind, Read as _, Write as _};
use std::os::fd::{AsFd as _, OwnedFd};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::Path;
use std::time::{Duration, Instant};

use rustix::event::{PollFd, PollFlags, Timespec, poll};
use rustix::fs::{FlockOperation, flock};

use crate::protocol::{Request, Response};
use crate::wl::Typer;

struct Client {
    stream: UnixStream,
    buffer: Vec<u8>,
}

pub fn run(
    socket: &Path,
    idle: Duration,
    answer: Duration,
) -> Result<(), Box<dyn std::error::Error>> {
    let fd: OwnedFd = std::io::stdin().as_fd().try_clone_to_owned()?;
    let listener = UnixListener::from(fd);
    listener.set_nonblocking(true)?;
    let mut typer = match Typer::connect(answer) {
        Ok(typer) => typer,
        Err(e) => return refuse(socket, &listener, &e.to_string()),
    };
    let mut clients: Vec<Client> = Vec::new();
    let mut deadline = Instant::now() + idle;
    tracing::info!(socket = %socket.display(), "ready");

    loop {
        // The compositor going away (sway exits or restarts) ends the daemon: the next client starts a new one
        if let Err(e) = typer.connection().flush() {
            tracing::info!("compositor gone ({e}), exiting");
            return Ok(());
        }
        // An idle time of 0 keeps the daemon for the whole session
        let forever = idle.is_zero();
        let left = deadline.saturating_duration_since(Instant::now());
        if !forever && left.is_zero() && clients.is_empty() {
            return shut_down(socket, &listener, &mut typer);
        }
        let ready = {
            let wayland = typer.connection().as_fd();
            let mut fds = vec![
                PollFd::new(&wayland, PollFlags::IN),
                PollFd::new(&listener, PollFlags::IN),
            ];
            fds.extend(
                clients
                    .iter()
                    .map(|c| PollFd::new(&c.stream, PollFlags::IN)),
            );
            let timeout = if forever {
                None
            } else {
                Timespec::try_from(left).ok()
            };
            poll(&mut fds, timeout.as_ref())?;
            fds.iter()
                .map(|f| !f.revents().is_empty())
                .collect::<Vec<_>>()
        };
        if ready.first() == Some(&true)
            && let Err(e) = typer.dispatch()
        {
            tracing::info!("compositor gone ({e}), exiting");
            return Ok(());
        }
        if ready.get(1) == Some(&true) {
            accept(&listener, &mut clients)?;
        }
        let mut served = false;
        let mut closed = Vec::new();
        for (i, client) in clients.iter_mut().enumerate() {
            if ready.get(i + 2) == Some(&true) {
                served = true;
                if !serve(client, &mut typer)? {
                    closed.push(i);
                }
            }
        }
        for i in closed.into_iter().rev() {
            clients.remove(i);
        }
        if served {
            deadline = Instant::now() + idle;
        }
    }
}

fn accept(listener: &UnixListener, clients: &mut Vec<Client>) -> std::io::Result<()> {
    loop {
        match listener.accept() {
            Ok((stream, _)) => {
                stream.set_nonblocking(true)?;
                clients.push(Client {
                    stream,
                    buffer: Vec::new(),
                });
            }
            Err(e) if e.kind() == ErrorKind::WouldBlock => return Ok(()),
            Err(e) => return Err(e),
        }
    }
}

/// Reads what the client sent and answers each complete line; false once it has gone
fn serve(client: &mut Client, typer: &mut Typer) -> Result<bool, Box<dyn std::error::Error>> {
    let mut chunk = [0u8; 4096];
    let open = loop {
        match client.stream.read(&mut chunk) {
            Ok(0) => break false,
            Ok(n) => client
                .buffer
                .extend_from_slice(chunk.get(..n).unwrap_or_default()),
            Err(e) if e.kind() == ErrorKind::WouldBlock => break true,
            Err(e) if e.kind() == ErrorKind::ConnectionReset => break false,
            Err(e) => return Err(e.into()),
        }
    };
    while let Some(end) = client.buffer.iter().position(|&b| b == b'\n') {
        let line: Vec<u8> = client.buffer.drain(..=end).collect();
        let response = match serde_json::from_slice::<Request>(line.get(..end).unwrap_or_default())
        {
            Ok(request) => handle(&request, typer)?,
            Err(e) => Response::failed(format!("bad request: {e}")),
        };
        let mut reply = serde_json::to_vec(&response)?;
        reply.push(b'\n');
        client.stream.set_nonblocking(false)?;
        let written = client.stream.write_all(&reply);
        client.stream.set_nonblocking(true)?;
        if written.is_err() {
            return Ok(false);
        }
    }
    Ok(open)
}

fn handle(request: &Request, typer: &mut Typer) -> Result<Response, crate::wl::Error> {
    tracing::debug!(?request, "request");
    match request {
        Request::Text { text } => typer.text(text),
        Request::Preedit { text } => typer.preedit(text),
        Request::Key { key, modifiers } => typer.key(key, modifiers),
        Request::Status => typer.status(),
    }
}

/// Removes the socket under the clients' lock, answers whoever connected before that, and returns
fn shut_down(
    socket: &Path,
    listener: &UnixListener,
    typer: &mut Typer,
) -> Result<(), Box<dyn std::error::Error>> {
    let lock = File::create(lock_path(socket))?;
    flock(&lock, FlockOperation::LockExclusive)?;
    std::fs::remove_file(socket).or_else(|e| {
        if e.kind() == ErrorKind::NotFound {
            Ok(())
        } else {
            Err(e)
        }
    })?;
    let mut last = Vec::new();
    accept(listener, &mut last)?;
    // A client that connected just before the socket went: what it already sent is served; one that hasn't sent yet
    // sees the connection close without a reply, and starts a new daemon
    for mut client in last {
        serve(&mut client, typer)?;
    }
    tracing::info!("idle, exiting");
    Ok(())
}

/// Without a usable compositor: the socket goes, and the clients that already connected (the one that started this
/// daemon among them, as it connects under the lock) get the reason instead of a closed connection
fn refuse(
    socket: &Path,
    listener: &UnixListener,
    error: &str,
) -> Result<(), Box<dyn std::error::Error>> {
    tracing::error!("{error}");
    let lock = File::create(lock_path(socket))?;
    flock(&lock, FlockOperation::LockExclusive)?;
    let _ = std::fs::remove_file(socket);
    let mut reply = serde_json::to_vec(&Response::failed(error.to_owned()))?;
    reply.push(b'\n');
    while let Ok((stream, _)) = listener.accept() {
        stream.set_nonblocking(false)?;
        let mut line = String::new();
        let _ = std::io::BufRead::read_line(&mut std::io::BufReader::new(&stream), &mut line);
        let _ = (&stream).write_all(&reply);
    }
    Err(error.into())
}

pub fn lock_path(socket: &Path) -> std::path::PathBuf {
    socket.with_extension("lock")
}
