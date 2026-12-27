//! Sidecar runtime: reader thread (stdin), writer thread (stdout), inference thread (main).
//!
//! Per docs/protocol.md §5.2:
//! - reader owns stdin, sets the atomic cancel flag immediately on `cancel`, signals exit on
//!   `shutdown`/EOF, and forwards everything else into the bounded `in_tx` (capacity 256);
//! - writer owns stdout and drains the bounded `out_tx` (capacity 256);
//! - the inference/state-machine thread is the only place engine callbacks run.

use std::io;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

use engine_protocol::frame::{Frame, FrameError, read_frame, write_frame};
use engine_protocol::message::{Message, WireMessage};

use crate::channel::bounded;
use crate::engine::{Engine, EngineContext, JobContext, Output, RuntimeShared};
use crate::logging::log;

const IN_CAPACITY: usize = 256;
const OUT_CAPACITY: usize = 256;

/// Parsed input frame for the inference thread.
enum Input {
    Msg(Message),
    ProtocolError {
        code: String,
        message: String,
        fatal: bool,
    },
    Eof,
}

/// Entry point: run `engine` over stdin/stdout and return the process exit code.
///
/// Before the protocol loop starts, the CPU feature check (`crate::cpu`) runs: on x86_64
/// without AVX2 it logs a readable error to stderr and exits with code 78 (`EX_CONFIG`)
/// instead of crashing inside a native inference library.
pub fn run<E: Engine + 'static>(mut engine: E) -> i32 {
    if let Err(msg) = crate::cpu::check_cpu_features() {
        log(engine.id(), &format!("CPU check failed: {msg}"));
        return 78;
    }
    let (in_tx, in_rx) = bounded::<Input>(IN_CAPACITY);
    let (out_tx, out_rx) = bounded::<Message>(OUT_CAPACITY);
    let out = Output::new(out_tx.clone());
    let shared = Arc::new(RuntimeShared {
        out: out.clone(),
        current_cancel: Mutex::new(None),
    });

    // ---- writer thread: sole owner of stdout ----
    // The inference thread is the only producer of protocol messages. It sets `inference_done`
    // after its last send; the writer drains the queue and exits once both are true.
    let inference_done = Arc::new(AtomicBool::new(false));
    let writer_done = Arc::clone(&inference_done);
    let writer_handle = std::thread::Builder::new()
        .name("engine-writer".into())
        .spawn(move || {
            let stdout = io::stdout();
            let mut w = std::io::BufWriter::new(stdout.lock());
            loop {
                match out_rx.recv_timeout(std::time::Duration::from_millis(20)) {
                    Ok(msg) => {
                        let wire = WireMessage::from_message(&msg);
                        let frame = match Frame::from_header(&wire.header, wire.payload) {
                            Ok(f) => f,
                            Err(e) => {
                                log("engine", &format!("writer: cannot build frame: {e}"));
                                continue;
                            }
                        };
                        if let Err(e) = write_frame(&mut w, &frame) {
                            log("engine", &format!("writer: write failed: {e}"));
                            break;
                        }
                    }
                    Err(crate::channel::RecvTimeoutError::Timeout) => {
                        if writer_done.load(Ordering::SeqCst) && out_rx.is_empty() {
                            break;
                        }
                    }
                    Err(crate::channel::RecvTimeoutError::Disconnected) => break,
                }
            }
            use std::io::Write;
            let _ = w.flush();
        })
        .expect("spawn writer thread");

    // ---- reader thread: sole owner of stdin ----
    let reader_in_tx = in_tx.clone();
    let reader_shared = Arc::clone(&shared);
    let reader_handle = std::thread::Builder::new()
        .name("engine-reader".into())
        .spawn(move || {
            let stdin = io::stdin();
            let mut r = io::BufReader::new(stdin.lock());
            loop {
                match read_frame(&mut r) {
                    Ok(None) => {
                        let _ = reader_in_tx.send(Input::Eof);
                        break;
                    }
                    Ok(Some(frame)) => {
                        let msg_type = frame.msg_type.clone();
                        if msg_type == "cancel" {
                            // Immediate cancel: set the flag for the active job without waiting
                            // for the inference thread. Unknown/already-finished job: silently
                            // ignore (docs/protocol.md §4).
                            let job_id = frame
                                .fields
                                .get("job_id")
                                .and_then(|v| v.as_str())
                                .map(str::to_string);
                            let mut notified = false;
                            {
                                let guard = reader_shared
                                    .current_cancel
                                    .lock()
                                    .unwrap_or_else(|e| e.into_inner());
                                if let (Some((active_id, flag)), Some(jid)) =
                                    (guard.as_ref(), job_id.as_ref())
                                    && active_id == jid
                                {
                                    flag.store(true, Ordering::SeqCst);
                                    log("engine", &format!("cancel received for job {jid}"));
                                    notified = true;
                                }
                            }
                            if !notified {
                                // Either the job is unknown/finished, or `start` has not been
                                // processed yet; forwarding the Cancel message lets the
                                // inference thread decide (and log/handle the race).
                                log(
                                    "engine",
                                    &format!(
                                        "cancel forwarded: job {} not registered as active yet",
                                        job_id.as_deref().unwrap_or("?")
                                    ),
                                );
                            }
                            // Also wake the inference thread in case it is blocked waiting.
                            let _ = reader_in_tx.send(Input::Msg(Message::Cancel {
                                job_id: job_id.unwrap_or_default(),
                            }));
                            continue;
                        }
                        if msg_type == "shutdown" {
                            let _ = reader_in_tx.send(Input::Msg(Message::Shutdown));
                            break;
                        }
                        if !engine_protocol::message::is_known_type(&msg_type) {
                            log(
                                "engine",
                                &format!("reader: unknown message type `{msg_type}`"),
                            );
                            let _ = reader_in_tx.send(Input::ProtocolError {
                                code: "unknown_type".into(),
                                message: format!("unknown message type `{msg_type}`"),
                                fatal: false,
                            });
                            continue;
                        }
                        match Message::from_wire(&msg_type, &frame.fields, frame.payload) {
                            Ok(msg) => {
                                if reader_in_tx.send(Input::Msg(msg)).is_err() {
                                    break;
                                }
                            }
                            Err(e) => {
                                log("engine", &format!("reader: {e}"));
                                let _ = reader_in_tx.send(Input::ProtocolError {
                                    code: "protocol_error".into(),
                                    message: e,
                                    fatal: false,
                                });
                            }
                        }
                    }
                    Err(FrameError::Io(e))
                        if e.kind() == io::ErrorKind::UnexpectedEof
                            || e.kind() == io::ErrorKind::BrokenPipe =>
                    {
                        let _ = reader_in_tx.send(Input::Eof);
                        break;
                    }
                    Err(e) => {
                        log("engine", &format!("reader: frame error: {e}"));
                        let fatal = matches!(
                            e,
                            FrameError::HeaderTooLarge(_) | FrameError::PayloadTooLarge(_)
                        );
                        let _ = reader_in_tx.send(Input::ProtocolError {
                            code: "protocol_error".into(),
                            message: e.to_string(),
                            fatal,
                        });
                        if fatal {
                            break;
                        }
                    }
                }
            }
        })
        .expect("spawn reader thread");

    // ---- inference thread (this thread) ----
    let exit_code = run_inference(&mut engine, &in_rx, &shared);
    // No more messages will be produced: let the writer drain the queue and exit.
    inference_done.store(true, Ordering::SeqCst);
    drop(in_tx);
    drop(out_tx);
    drop(shared);
    let _ = writer_handle.join();
    // The reader thread may still be blocked on stdin; the process exits right after, which
    // ends it. Dropping the handle detaches it.
    drop(reader_handle);
    exit_code
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum State {
    Starting,
    Loaded,
}

fn send(out: &Output, msg: Message) {
    if !out.send(msg) {
        log("engine", "inference: output disconnected");
    }
}

fn emit_callback_error(out: &Output, job_id: Option<&str>, err: crate::engine::EngineError) {
    send(
        out,
        Message::Error {
            job_id: job_id.map(str::to_string),
            code: err.code,
            message: err.message,
            fatal: err.fatal,
        },
    );
}

fn clear_cancel(shared: &RuntimeShared) {
    *shared
        .current_cancel
        .lock()
        .unwrap_or_else(|e| e.into_inner()) = None;
}

fn close_cancelled<E: Engine>(
    engine: &mut E,
    ctx: &JobContext,
    shared: &RuntimeShared,
    cancelled_job: &mut Option<String>,
) {
    let _ = engine.cancel(ctx);
    send(
        &shared.out,
        Message::Cancelled {
            job_id: ctx.job_id.clone(),
        },
    );
    *cancelled_job = Some(ctx.job_id.clone());
    clear_cancel(shared);
}

fn run_inference<E: Engine>(
    engine: &mut E,
    in_rx: &crate::channel::Receiver<Input>,
    shared: &RuntimeShared,
) -> i32 {
    let id = engine.id().to_string();
    let version = engine.version().to_string();
    send(
        &shared.out,
        Message::Hello {
            protocol: engine_protocol::PROTOCOL_VERSION,
            id,
            version,
        },
    );

    let mut state = State::Starting;
    let mut job: Option<JobContext> = None;
    // job_id of a job that was just closed by cancel or by an error: remaining queued inputs
    // for it are dropped silently (docs/protocol.md §5.2) instead of producing invalid_state
    // errors outside a job.
    let mut cancelled_job: Option<String> = None;

    while let Ok(item) = in_rx.recv() {
        match item {
            Input::Eof => break,
            Input::ProtocolError {
                code,
                message,
                fatal,
            } => {
                // Attribute protocol errors to the active job if there is one. Every `error`
                // with a job_id is that job's single terminal message (docs/protocol.md §4), so
                // the job is closed here: leaving it active made the next `start` fail `busy`.
                let job_id = job.as_ref().map(|j| j.job_id.clone());
                if let Some(jid) = &job_id {
                    cancelled_job = Some(jid.clone());
                    clear_cancel(shared);
                    job = None;
                }
                send(
                    &shared.out,
                    Message::Error {
                        job_id,
                        code,
                        message,
                        fatal,
                    },
                );
                if fatal {
                    break;
                }
            }
            Input::Msg(Message::Shutdown) => break,
            Input::Msg(Message::Cancel { job_id }) => {
                // Normally the flag is already set by the reader. If `cancel` was read before the
                // inference thread installed the job's flag, or the engine is idle between
                // inputs, close the job here: set the flag and emit the single `cancelled`.
                if let Some(ctx) = job.take() {
                    if job_id.is_empty() || ctx.job_id == job_id {
                        ctx.mark_cancelled();
                        close_cancelled(engine, &ctx, shared, &mut cancelled_job);
                    } else {
                        log(
                            "engine",
                            &format!("cancel ignored: job {job_id} unknown or already finished"),
                        );
                        job = Some(ctx);
                    }
                } else if cancelled_job.as_deref() != Some(job_id.as_str()) {
                    log(
                        "engine",
                        &format!("cancel ignored: job {job_id} unknown or already finished"),
                    );
                }
            }
            Input::Msg(Message::Load {
                model_id,
                model_dir,
                params,
            }) => {
                if job.is_some() {
                    send(
                        &shared.out,
                        Message::Error {
                            job_id: None,
                            code: "busy".into(),
                            message: "a job is active; cannot load a model now".into(),
                            fatal: false,
                        },
                    );
                    continue;
                }
                let ctx = EngineContext {
                    model_id: &model_id,
                    model_dir: &model_dir,
                    params: &params,
                };
                match engine.load(&ctx) {
                    Ok(()) => {
                        state = State::Loaded;
                        send(
                            &shared.out,
                            Message::Ready {
                                output_rate: engine.output_rate(),
                                sample_rate: None,
                                model_id: Some(model_id),
                            },
                        );
                    }
                    Err(err) => {
                        // A failed `load` leaves the engine without the model the host may
                        // think is loaded: require a new `load` before the next `start`.
                        state = State::Starting;
                        emit_callback_error(&shared.out, None, err);
                    }
                }
            }
            Input::Msg(Message::Start { job_id, params }) => {
                cancelled_job = None;
                if job.is_some() {
                    send(
                        &shared.out,
                        Message::Error {
                            job_id: Some(job_id),
                            code: "busy".into(),
                            message: "another job is active".into(),
                            fatal: false,
                        },
                    );
                    continue;
                }
                if state != State::Loaded {
                    send(
                        &shared.out,
                        Message::Error {
                            job_id: Some(job_id),
                            code: "invalid_state".into(),
                            message: "`start` before a successful `load`".into(),
                            fatal: false,
                        },
                    );
                    continue;
                }
                let flag = Arc::new(AtomicBool::new(false));
                *shared
                    .current_cancel
                    .lock()
                    .unwrap_or_else(|e| e.into_inner()) = Some((job_id.clone(), Arc::clone(&flag)));
                let ctx = JobContext::new(job_id, flag, shared.out.clone());
                match engine.start(&ctx, &params) {
                    Ok(()) => {
                        if ctx.is_cancelled() {
                            close_cancelled(engine, &ctx, shared, &mut cancelled_job);
                        } else {
                            job = Some(ctx);
                        }
                    }
                    Err(err) => {
                        if ctx.is_cancelled() {
                            // Cancellation takes precedence over a callback error.
                            close_cancelled(engine, &ctx, shared, &mut cancelled_job);
                        } else {
                            let fatal = err.fatal;
                            emit_callback_error(&shared.out, Some(&ctx.job_id), err);
                            clear_cancel(shared);
                            // Drop queued inputs of this job instead of answering them with
                            // `invalid_state` outside a job.
                            cancelled_job = Some(ctx.job_id.clone());
                            if fatal {
                                break;
                            }
                        }
                    }
                }
            }
            Input::Msg(msg) => {
                let Some(ctx) = job.as_ref().cloned() else {
                    let job_id = match &msg {
                        Message::AudioIn { job_id, .. }
                        | Message::TextIn { job_id, .. }
                        | Message::FileIn { job_id, .. }
                        | Message::End { job_id } => Some(job_id.clone()),
                        _ => None,
                    };
                    if let Some(jid) = &job_id
                        && cancelled_job.as_deref() == Some(jid.as_str())
                    {
                        // Leftover input of a cancelled job: drop silently.
                        continue;
                    }
                    if let Some(jid) = job_id {
                        send(
                            &shared.out,
                            Message::Error {
                                job_id: Some(jid),
                                code: "invalid_state".into(),
                                message: format!("`{}` outside a job", msg.header()["type"]),
                                fatal: false,
                            },
                        );
                    } else {
                        log("engine", "unexpected message ignored");
                    }
                    continue;
                };

                // If cancelled before processing this input, close the job now.
                if ctx.is_cancelled() {
                    close_cancelled(engine, &ctx, shared, &mut cancelled_job);
                    job = None;
                    continue;
                }

                let (is_end, res): (bool, crate::engine::Result<()>) = match msg {
                    Message::AudioIn {
                        rate,
                        channels,
                        payload,
                        ..
                    } => {
                        let pcm = decode_f32le(&payload);
                        (false, engine.audio(&ctx, &pcm, rate, channels))
                    }
                    Message::TextIn { lang, payload, .. } => match decode_text_payload(&payload) {
                        Ok(text) => (false, engine.text(&ctx, lang.as_deref(), &text)),
                        Err(e) => (
                            false,
                            Err(crate::engine::EngineError::new("invalid_input", e)),
                        ),
                    },
                    Message::FileIn { path, mime, .. } => {
                        (false, engine.file(&ctx, &path, mime.as_deref()))
                    }
                    Message::End { .. } => (true, engine.end(&ctx)),
                    _ => {
                        log("engine", "unhandled message inside a job");
                        continue;
                    }
                };

                // Cancellation takes precedence: if the job was cancelled while the callback
                // was running, emit exactly one `cancelled` and ignore the callback's result
                // (docs/protocol.md §4/§5.2).
                if ctx.is_cancelled() {
                    close_cancelled(engine, &ctx, shared, &mut cancelled_job);
                    job = None;
                    continue;
                }

                match res {
                    Ok(()) => {
                        if is_end {
                            // Successful end: emit the single terminal `done`.
                            send(
                                &shared.out,
                                Message::Done {
                                    job_id: ctx.job_id.clone(),
                                },
                            );
                            clear_cancel(shared);
                            job = None;
                        }
                    }
                    Err(err) => {
                        let fatal = err.fatal;
                        // Every `error` is the job's single terminal message (docs/protocol.md
                        // §4: error(fatal:false) -> Loaded), including a non-end callback error;
                        // keeping the job open made the next `start` fail with `busy`.
                        emit_callback_error(&shared.out, Some(&ctx.job_id), err);
                        clear_cancel(shared);
                        cancelled_job = Some(ctx.job_id.clone());
                        job = None;
                        if fatal {
                            break;
                        }
                    }
                }
            }
        }
    }
    0
}

pub(crate) fn decode_f32le(payload: &[u8]) -> Vec<f32> {
    payload
        .as_chunks::<4>()
        .0
        .iter()
        .map(|c| f32::from_le_bytes(*c))
        .collect()
}

fn decode_text_payload(payload: &[u8]) -> std::result::Result<String, String> {
    let v: serde_json::Value =
        serde_json::from_slice(payload).map_err(|e| format!("text_in payload is not JSON: {e}"))?;
    v.get("text")
        .and_then(|t| t.as_str())
        .map(str::to_string)
        .ok_or_else(|| "text_in payload must be {\"text\": string}".to_string())
}
