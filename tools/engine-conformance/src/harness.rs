//! Subprocess harness for conformance scenarios.
//!
//! Spawns an engine executable with stdin/stdout pipes and stderr inherited (so engine logs
//! are visible). Reads use a watchdog thread that kills the child after a deadline so a hung
//! engine cannot block the tester.

use std::io::{BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::time::{Duration, Instant};

use engine_protocol::frame::{Frame, read_frame, write_frame};
use engine_protocol::message::Message;

#[repr(C)]
struct PollFd {
    fd: i32,
    events: i16,
    revents: i16,
}

const POLLIN: i16 = 0x001;

unsafe extern "C" {
    fn poll(fds: *mut PollFd, nfds: usize, timeout: i32) -> i32;
}

/// Test configuration parsed from the command line.
#[derive(Clone)]
pub struct Config {
    pub manifest: engine_protocol::EngineManifest,
    pub exec: PathBuf,
    pub cwd: PathBuf,
    pub model_id: String,
    pub model_dir: String,
    pub load_params: serde_json::Value,
    pub job_params: serde_json::Value,
    pub cancel_params: serde_json::Value,
    pub big64k_params: serde_json::Value,
    pub big8m_params: serde_json::Value,
    pub input_file: Option<PathBuf>,
    pub text: String,
    pub timeout: Duration,
    pub read_timeout: Duration,
}

/// A running engine process.
pub struct Process {
    pub child: Child,
    pub stdin: Option<ChildStdin>,
    pub stdout: BufReader<ChildStdout>,
}

impl Process {
    pub fn spawn(exec: &Path, cwd: &Path) -> Result<Process, String> {
        let mut child = Command::new(exec)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .current_dir(cwd)
            .spawn()
            .map_err(|e| format!("cannot spawn {}: {e}", exec.display()))?;
        let stdin = child.stdin.take();
        let stdout = BufReader::new(child.stdout.take().ok_or("no stdout pipe")?);
        Ok(Process {
            child,
            stdin,
            stdout,
        })
    }

    pub fn send(&mut self, msg: &Message) -> Result<(), String> {
        let payload = msg.payload().to_vec();
        let frame = Frame::from_header(&msg.header(), payload)
            .map_err(|e| format!("cannot build frame for {}: {e}", msg.header()))?;
        let stdin = self.stdin.as_mut().ok_or("stdin closed")?;
        write_frame(stdin, &frame).map_err(|e| format!("write failed: {e}"))
    }

    pub fn send_raw(&mut self, bytes: &[u8]) -> Result<(), String> {
        let stdin = self.stdin.as_mut().ok_or("stdin closed")?;
        stdin
            .write_all(bytes)
            .map_err(|e| format!("raw write failed: {e}"))?;
        stdin.flush().map_err(|e| format!("flush failed: {e}"))
    }

    /// Read one frame; returns `Err("timeout ...")` if no frame arrived within `timeout`.
    ///
    /// Uses `poll(2)` on stdout before reading, so a timeout never kills the engine: the
    /// conformance scenarios rely on continuing the session after a short read timeout
    /// (e.g. test 9 waits 500 ms for a streaming message before sending `cancel`).
    pub fn read_frame_timeout(&mut self, timeout: Duration) -> Result<Option<Frame>, String> {
        use std::os::unix::io::AsRawFd;
        // Frames may already sit in the BufReader's internal buffer: poll on the fd would
        // block even though data is ready, so read directly when the buffer is non-empty.
        if !self.stdout.buffer().is_empty() {
            return match read_frame(&mut self.stdout) {
                Ok(Some(f)) => Ok(Some(f)),
                Ok(None) => Ok(None),
                Err(e) => Err(format!("frame error: {e}")),
            };
        }
        let fd = self.stdout.get_ref().as_raw_fd();
        let deadline = Instant::now() + timeout;
        loop {
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                // One last non-blocking check for data already buffered in the pipe.
                let mut pfd = PollFd {
                    fd,
                    events: POLLIN,
                    revents: 0,
                };
                let r = unsafe { poll(&mut pfd, 1, 0) };
                if r <= 0 {
                    return Err(format!(
                        "timeout after {timeout:?} waiting for engine message"
                    ));
                }
            } else {
                let ms = remaining.as_millis().min(i32::MAX as u128) as i32;
                let mut pfd = PollFd {
                    fd,
                    events: POLLIN,
                    revents: 0,
                };
                let r = unsafe { poll(&mut pfd, 1, ms) };
                if r < 0 {
                    let err = std::io::Error::last_os_error();
                    if err.kind() == std::io::ErrorKind::Interrupted {
                        continue;
                    }
                    return Err(format!("poll failed: {err}"));
                }
                if r == 0 {
                    return Err(format!(
                        "timeout after {timeout:?} waiting for engine message"
                    ));
                }
            }
            // Data or EOF is available: read one frame (BufReader may already have bytes).
            return match read_frame(&mut self.stdout) {
                Ok(Some(f)) => Ok(Some(f)),
                Ok(None) => Ok(None),
                Err(e) => Err(format!("frame error: {e}")),
            };
        }
    }

    pub fn recv_msg(&mut self, timeout: Duration) -> Result<Message, String> {
        let f = self
            .read_frame_timeout(timeout)?
            .ok_or_else(|| "engine closed stdout".to_string())?;
        Message::from_wire(&f.msg_type, &f.fields, f.payload)
            .map_err(|e| format!("cannot decode message `{}`: {e}", f.msg_type))
    }

    pub fn kill(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Drop for Process {
    fn drop(&mut self) {
        if self.child.try_wait().ok().flatten().is_none() {
            let _ = self.child.kill();
            let _ = self.child.wait();
        }
    }
}

/// Message type name for a `Message`.
pub fn msg_type(m: &Message) -> &'static str {
    match m {
        Message::Hello { .. } => "hello",
        Message::Ready { .. } => "ready",
        Message::Partial { .. } => "partial",
        Message::AudioOut { .. } => "audio_out",
        Message::Result { .. } => "result",
        Message::Progress { .. } => "progress",
        Message::Done { .. } => "done",
        Message::Cancelled { .. } => "cancelled",
        Message::Error { .. } => "error",
        Message::Load { .. } => "load",
        Message::Start { .. } => "start",
        Message::AudioIn { .. } => "audio_in",
        Message::TextIn { .. } => "text_in",
        Message::FileIn { .. } => "file_in",
        Message::End { .. } => "end",
        Message::Cancel { .. } => "cancel",
        Message::Shutdown => "shutdown",
    }
}

/// A started engine: process + verified hello + successful load.
pub struct Session {
    pub proc: Process,
}

impl Session {
    /// Spawn, verify `hello` against the manifest, send `load`, wait for `ready`.
    pub fn start(cfg: &Config) -> Result<Session, String> {
        let mut proc = Process::spawn(&cfg.exec, &cfg.cwd)?;
        let hello = proc.recv_msg(cfg.read_timeout)?;
        match &hello {
            Message::Hello {
                protocol,
                id,
                version,
            } => {
                if *protocol != engine_protocol::PROTOCOL_VERSION {
                    proc.kill();
                    return Err(format!(
                        "hello.protocol={protocol} != {}",
                        engine_protocol::PROTOCOL_VERSION
                    ));
                }
                if *id != cfg.manifest.id {
                    proc.kill();
                    return Err(format!(
                        "hello.id=`{id}` != manifest.id=`{}`",
                        cfg.manifest.id
                    ));
                }
                if *version != cfg.manifest.version {
                    proc.kill();
                    return Err(format!(
                        "hello.version=`{version}` != manifest.version=`{}`",
                        cfg.manifest.version
                    ));
                }
            }
            other => {
                proc.kill();
                return Err(format!(
                    "first message was `{}`, expected `hello`",
                    msg_type(other)
                ));
            }
        };
        proc.send(&Message::Load {
            model_id: cfg.model_id.clone(),
            model_dir: cfg.model_dir.clone(),
            params: cfg.load_params.clone(),
        })?;
        let ready = proc.recv_msg(cfg.timeout)?;
        match ready {
            Message::Ready { .. } => Ok(Session { proc }),
            Message::Error { code, message, .. } => {
                proc.kill();
                Err(format!("load failed: {code}: {message}"))
            }
            other => {
                proc.kill();
                Err(format!(
                    "expected `ready` after load, got `{}`",
                    msg_type(&other)
                ))
            }
        }
    }

    pub fn shutdown(mut self) -> Result<(), String> {
        self.proc.send(&Message::Shutdown)?;
        let status = wait_exit(&mut self.proc, Duration::from_secs(3))?;
        if status != 0 {
            return Err(format!("shutdown exit code {status}, expected 0"));
        }
        Ok(())
    }
}

/// Wait for the process to exit within `timeout`; returns the exit code.
pub fn wait_exit(proc: &mut Process, timeout: Duration) -> Result<i32, String> {
    let start = Instant::now();
    loop {
        match proc.child.try_wait() {
            Ok(Some(status)) => {
                return status
                    .code()
                    .ok_or_else(|| format!("process terminated by signal: {status:?}"));
            }
            Ok(None) => {
                if start.elapsed() >= timeout {
                    proc.kill();
                    return Err(format!("process did not exit within {timeout:?}"));
                }
                std::thread::sleep(Duration::from_millis(10));
            }
            Err(e) => return Err(format!("try_wait failed: {e}")),
        }
    }
}

/// Choose the default input kind for a manifest: prefers audio, then text, then file.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum InputKind {
    Audio,
    Text,
    File,
}

pub fn default_input_kind(cfg: &Config) -> InputKind {
    let acc = cfg.manifest.accept_types();
    if acc.contains(&"audio") {
        InputKind::Audio
    } else if acc.contains(&"text") {
        InputKind::Text
    } else {
        InputKind::File
    }
}

/// A 1-second 440 Hz sine wave at 16 kHz (16000 samples).
pub fn sine_1s_16k() -> Vec<f32> {
    let n = 16_000;
    (0..n)
        .map(|i| (2.0 * std::f32::consts::PI * 440.0 * i as f32 / 16_000.0).sin() * 0.2)
        .collect()
}

/// Build an `audio_in` message from f32 samples.
pub fn audio_in(job_id: &str, samples: &[f32]) -> Message {
    let payload: Vec<u8> = samples.iter().flat_map(|s| s.to_le_bytes()).collect();
    Message::AudioIn {
        job_id: job_id.into(),
        rate: 16_000,
        channels: 1,
        format: "f32le".into(),
        payload,
    }
}

/// Build a `text_in` message with the protocol payload JSON.
pub fn text_in(job_id: &str, text: &str, lang: Option<&str>) -> Message {
    Message::TextIn {
        job_id: job_id.into(),
        lang: lang.map(str::to_string),
        payload: serde_json::json!({"text": text}).to_string().into_bytes(),
    }
}

/// Build a `file_in` message.
pub fn file_in(job_id: &str, path: &Path, mime: Option<&str>) -> Message {
    Message::FileIn {
        job_id: job_id.into(),
        path: path.display().to_string(),
        mime: mime.map(str::to_string),
    }
}

/// Send one input action for the given kind (used by generic scenarios).
pub fn send_input(session: &mut Session, cfg: &Config, job_id: &str) -> Result<(), String> {
    match default_input_kind(cfg) {
        InputKind::Audio => {
            let samples = make_audio(cfg)?;
            session.proc.send(&audio_in(job_id, &samples))
        }
        InputKind::Text => session.proc.send(&text_in(job_id, &cfg.text, Some("fa"))),
        InputKind::File => {
            let path = cfg
                .input_file
                .as_ref()
                .ok_or("this engine accepts file inputs; pass --input-file <path>")?;
            let mime = match path.extension().and_then(|e| e.to_str()) {
                Some("png") => Some("image/png"),
                Some("jpg") | Some("jpeg") => Some("image/jpeg"),
                Some("pdf") => Some("application/pdf"),
                Some("wav") => Some("audio/wav"),
                _ => None,
            };
            session.proc.send(&file_in(job_id, path, mime))
        }
    }
}

/// Audio input samples: from `--input-file` (raw f32le 16 kHz mono) or a 1 s sine wave.
pub fn make_audio(cfg: &Config) -> Result<Vec<f32>, String> {
    if let Some(p) = &cfg.input_file {
        let raw = std::fs::read(p).map_err(|e| format!("cannot read {}: {e}", p.display()))?;
        if raw.len() % 4 != 0 {
            return Err(format!(
                "raw f32le file {} has length not multiple of 4",
                p.display()
            ));
        }
        return Ok(raw
            .as_chunks::<4>()
            .0
            .iter()
            .map(|c| f32::from_le_bytes(*c))
            .collect());
    }
    Ok(sine_1s_16k())
}
