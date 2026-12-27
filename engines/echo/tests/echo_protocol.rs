//! Integration tests that spawn the real `engine-echo` binary and exercise Engine Protocol v1
//! scenarios (docs/protocol.md §۱۴, numbering 1-10). Unnumbered extra tests cover robustness.

use std::io::{BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::time::{Duration, Instant};

use engine_protocol::frame::{Frame, MAX_PAYLOAD_BYTES, read_frame, write_frame};
use engine_protocol::message::Message;

fn echo_bin() -> PathBuf {
    // Cargo builds the `engine-echo` binary of this package and sets CARGO_BIN_EXE_engine-echo
    // when running integration tests of the same package (`cargo test --workspace`), so the
    // conformance tests work on a clean target directory.
    if let Ok(p) = std::env::var("CARGO_BIN_EXE_engine-echo") {
        return PathBuf::from(p);
    }
    // Fallback if the env var is absent: <root>/target/debug/engine-echo.
    let exe = std::env::current_exe().unwrap();
    let debug_dir = exe.parent().unwrap().parent().unwrap();
    debug_dir.join("engine-echo")
}

struct Engine {
    child: Child,
    stdin: Option<ChildStdin>,
    stdout: BufReader<ChildStdout>,
}

impl Engine {
    fn spawn() -> Engine {
        let mut child = Command::new(echo_bin())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .expect("spawn engine-echo");
        let stdin = child.stdin.take().unwrap();
        let stdout = BufReader::new(child.stdout.take().unwrap());
        Engine {
            child,
            stdin: Some(stdin),
            stdout,
        }
    }

    fn send(&mut self, msg: &Message) {
        let payload = msg.payload().to_vec();
        let frame = Frame::from_header(&msg.header(), payload).unwrap();
        write_frame(self.stdin.as_mut().unwrap(), &frame).unwrap();
    }

    fn recv(&mut self) -> Frame {
        read_frame(&mut self.stdout)
            .unwrap()
            .expect("engine closed stdout unexpectedly")
    }

    fn recv_msg(&mut self) -> Message {
        let f = self.recv();
        Message::from_wire(&f.msg_type, &f.fields, f.payload)
            .unwrap_or_else(|e| panic!("cannot decode message type {}: {e}", f.msg_type))
    }

    fn expect_hello(&mut self) {
        let m = self.recv_msg();
        match m {
            Message::Hello {
                protocol,
                id,
                version,
            } => {
                assert_eq!(protocol, 1);
                assert_eq!(id, "echo");
                assert_eq!(version, "0.1.0");
            }
            other => panic!("expected hello, got {other:?}"),
        }
    }

    fn load(&mut self) {
        self.send(&Message::Load {
            model_id: "echo".into(),
            model_dir: "/tmp".into(),
            params: serde_json::json!({}),
        });
        match self.recv_msg() {
            Message::Ready { .. } => {}
            other => panic!("expected ready, got {other:?}"),
        }
    }

    fn shutdown(mut self) -> std::process::ExitStatus {
        self.send(&Message::Shutdown);
        self.child.wait().unwrap()
    }
}

fn text_msg(job: &str, text: &str) -> Message {
    Message::TextIn {
        job_id: job.into(),
        lang: Some("fa".into()),
        payload: serde_json::json!({"text": text}).to_string().into_bytes(),
    }
}

fn audio_msg(job: &str, samples: &[f32]) -> Message {
    let payload: Vec<u8> = samples.iter().flat_map(|s| s.to_le_bytes()).collect();
    Message::AudioIn {
        job_id: job.into(),
        rate: 16000,
        channels: 1,
        format: "f32le".into(),
        payload,
    }
}

// 1. load: hello then ready after load.
#[test]
fn conformance_01_load() {
    let mut e = Engine::spawn();
    e.expect_hello();
    e.load();
    let st = e.shutdown();
    assert!(st.success());
}

// 2. job: start -> input -> end -> result(s) -> exactly one done.
#[test]
fn conformance_02_job() {
    let mut e = Engine::spawn();
    e.expect_hello();
    e.load();
    e.send(&Message::Start {
        job_id: "job-1".into(),
        params: serde_json::json!({}),
    });
    e.send(&text_msg("job-1", "سلام دنیا"));
    e.send(&Message::End {
        job_id: "job-1".into(),
    });
    let mut got_partial = None;
    let mut got_result = None;
    let terminal = loop {
        match e.recv_msg() {
            Message::Partial { payload, .. } => got_partial = Some(payload),
            Message::Result { payload, .. } => got_result = Some(payload),
            m @ Message::Done { .. } => break m,
            other => panic!("unexpected {other:?}"),
        }
    };
    assert_eq!(
        terminal,
        Message::Done {
            job_id: "job-1".into()
        }
    );
    let partial: serde_json::Value = serde_json::from_slice(&got_partial.unwrap()).unwrap();
    assert_eq!(partial["committed"], "سلام دنیا");
    let result: serde_json::Value = serde_json::from_slice(&got_result.unwrap()).unwrap();
    assert_eq!(result["text"], "سلام دنیا");
    // No more messages for this job: next job works.
    e.send(&Message::Start {
        job_id: "job-2".into(),
        params: serde_json::json!({}),
    });
    e.send(&text_msg("job-2", "ok"));
    e.send(&Message::End {
        job_id: "job-2".into(),
    });
    loop {
        match e.recv_msg() {
            Message::Done { job_id } => {
                assert_eq!(job_id, "job-2");
                break;
            }
            Message::Partial { .. } | Message::Result { .. } | Message::Progress { .. } => {}
            other => panic!("unexpected {other:?}"),
        }
    }
    assert!(e.shutdown().success());
}

// 3. cancel: start -> inputs -> cancel -> exactly one cancelled within 5s; next job works.
#[test]
fn conformance_03_cancel() {
    let mut e = Engine::spawn();
    e.expect_hello();
    e.load();
    e.send(&Message::Start {
        job_id: "job-c".into(),
        params: serde_json::json!({"delay_ms": 500}),
    });
    e.send(&audio_msg("job-c", &[0.0; 1600]));
    // Wait for the partial from the first audio frame, then cancel while a second frame is in
    // progress (the engine sleeps 500 ms in the callback).
    e.send(&audio_msg("job-c", &[0.0; 1600]));
    e.send(&Message::Cancel {
        job_id: "job-c".into(),
    });
    let t0 = Instant::now();
    let mut cancelled = 0usize;
    loop {
        match e.recv_msg() {
            Message::Cancelled { job_id } => {
                assert_eq!(job_id, "job-c");
                cancelled += 1;
                break;
            }
            Message::Partial { .. } | Message::Progress { .. } | Message::Result { .. } => {}
            other => panic!("unexpected {other:?}"),
        }
    }
    assert!(t0.elapsed() < Duration::from_secs(5));
    assert_eq!(cancelled, 1);
    // Make sure no additional message for job-c arrives within a short window: start next job.
    e.send(&Message::Start {
        job_id: "job-next".into(),
        params: serde_json::json!({}),
    });
    e.send(&text_msg("job-next", "بعد"));
    e.send(&Message::End {
        job_id: "job-next".into(),
    });
    loop {
        match e.recv_msg() {
            Message::Done { job_id } => {
                assert_eq!(job_id, "job-next");
                break;
            }
            Message::Partial { .. } | Message::Result { .. } => {}
            Message::Cancelled { job_id } => panic!("unexpected extra cancelled for {job_id}"),
            other => panic!("unexpected {other:?}"),
        }
    }
    assert!(e.shutdown().success());
}

// 4. cancel for finished/unknown job: no protocol reply, next job works.
#[test]
fn conformance_04_cancel_finished_or_unknown() {
    let mut e = Engine::spawn();
    e.expect_hello();
    e.load();
    e.send(&Message::Start {
        job_id: "job-done".into(),
        params: serde_json::json!({}),
    });
    e.send(&text_msg("job-done", "تمام"));
    e.send(&Message::End {
        job_id: "job-done".into(),
    });
    loop {
        if let Message::Done { job_id } = e.recv_msg() {
            assert_eq!(job_id, "job-done");
            break;
        }
    }
    // Cancel for the finished job (two forms: after job finished, and the copied cancel message
    // that the reader also forwards into the inference thread).
    e.send(&Message::Cancel {
        job_id: "job-done".into(),
    });
    e.send(&Message::Cancel {
        job_id: "job-does-not-exist".into(),
    });
    // No protocol message must arrive for those cancels. Send the next job immediately; the
    // first message back must be for the next job (partial/result/done), not cancelled/error.
    e.send(&Message::Start {
        job_id: "job-after".into(),
        params: serde_json::json!({}),
    });
    e.send(&text_msg("job-after", "بعد"));
    e.send(&Message::End {
        job_id: "job-after".into(),
    });
    loop {
        match e.recv_msg() {
            Message::Done { job_id } => {
                assert_eq!(job_id, "job-after");
                break;
            }
            Message::Partial { job_id, .. } => assert_eq!(job_id, "job-after"),
            Message::Result { job_id, .. } => assert_eq!(job_id, "job-after"),
            other => panic!("unexpected message after cancel for finished/unknown job: {other:?}"),
        }
    }
    assert!(e.shutdown().success());
}

// 5. bad input: invalid JSON header, unknown message type, payload over limit -> error; process
// stays alive and a following job works.
#[test]
fn conformance_05_bad_input() {
    let mut e = Engine::spawn();
    e.expect_hello();
    e.load();
    // (a) unknown type
    let frame = Frame::from_header(&serde_json::json!({"type":"no_such_type"}), vec![]).unwrap();
    write_frame(e.stdin.as_mut().unwrap(), &frame).unwrap();
    match e.recv_msg() {
        Message::Error { code, .. } => assert_eq!(code, "unknown_type"),
        other => panic!("expected error, got {other:?}"),
    }
    // (b) invalid JSON header written raw
    let bad = b"{oops";
    e.stdin
        .as_mut()
        .unwrap()
        .write_all(&(bad.len() as u32).to_le_bytes())
        .unwrap();
    let stdin = e.stdin.as_mut().unwrap();
    stdin.write_all(&0u32.to_le_bytes()).unwrap();
    stdin.write_all(bad).unwrap();
    stdin.flush().unwrap();
    match e.recv_msg() {
        Message::Error { code, .. } => assert_eq!(code, "protocol_error"),
        other => panic!("expected protocol_error, got {other:?}"),
    }
    // (c) payload length over limit: header_len=2 header="{}"? needs valid type; write a valid
    // header for audio_in with payload_len = MAX+1 and no payload bytes; the reader rejects on
    // the length before reading the payload.
    let header = serde_json::json!({"type":"audio_in","job_id":"j","rate":16000,"channels":1,"format":"f32le"}).to_string();
    let stdin = e.stdin.as_mut().unwrap();
    stdin
        .write_all(&(header.len() as u32).to_le_bytes())
        .unwrap();
    stdin
        .write_all(&((MAX_PAYLOAD_BYTES + 1) as u32).to_le_bytes())
        .unwrap();
    stdin.write_all(header.as_bytes()).unwrap();
    stdin.flush().unwrap();
    match e.recv_msg() {
        Message::Error { code, fatal, .. } => {
            assert_eq!(code, "protocol_error");
            assert!(fatal);
        }
        other => panic!("expected fatal protocol_error, got {other:?}"),
    }
    // Engine should exit after fatal error.
    let status = e.child.wait().unwrap();
    assert_eq!(status.code(), Some(0));
}

// 6. shutdown -> exit code 0 in under 3 seconds.
#[test]
fn conformance_06_shutdown() {
    let mut e = Engine::spawn();
    e.expect_hello();
    e.load();
    let t0 = Instant::now();
    let st = e.shutdown();
    assert!(st.success(), "exit status: {st:?}");
    assert!(t0.elapsed() < Duration::from_secs(3));
}

// 7. result > 64KB travels in payload, header stays small, host reconstructs bit-for-bit.
#[test]
fn conformance_07_large_result_64kb() {
    let mut e = Engine::spawn();
    e.expect_hello();
    e.load();
    e.send(&Message::Start {
        job_id: "job-64k".into(),
        params: serde_json::json!({"mode": "big64k"}),
    });
    e.send(&Message::End {
        job_id: "job-64k".into(),
    });
    let mut result_payload = None;
    loop {
        match e.recv_msg() {
            Message::Result {
                payload,
                final_chunk,
                chunk,
                ..
            } => {
                assert_eq!(chunk, 0);
                assert!(final_chunk);
                result_payload = Some(payload);
            }
            Message::Done { job_id } => {
                assert_eq!(job_id, "job-64k");
                break;
            }
            other => panic!("unexpected {other:?}"),
        }
    }
    let payload = result_payload.unwrap();
    assert!(payload.len() > 65_536);
    let v: serde_json::Value = serde_json::from_slice(&payload).unwrap();
    assert_eq!(v["text"].as_str().unwrap().chars().count(), 40_000);
}

// 8. result > 8MB: multiple result frames, continuous chunk numbers from 0, final only on last,
// each payload <= 8,388,608, reconstruction complete.
#[test]
fn conformance_08_large_result_8mb() {
    let mut e = Engine::spawn();
    e.expect_hello();
    e.load();
    e.send(&Message::Start {
        job_id: "job-8m".into(),
        params: serde_json::json!({"mode": "big8m"}),
    });
    e.send(&Message::End {
        job_id: "job-8m".into(),
    });
    let mut text = String::new();
    let mut chunk_expected: u32 = 0;
    let mut chunks = 0usize;
    let mut meta = None;
    loop {
        match e.recv_msg() {
            Message::Result {
                payload,
                chunk,
                final_chunk,
                ..
            } => {
                assert!(payload.len() <= MAX_PAYLOAD_BYTES);
                assert_eq!(chunk, chunk_expected, "chunk must be continuous from 0");
                chunk_expected += 1;
                chunks += 1;
                let v: serde_json::Value = serde_json::from_slice(&payload).unwrap();
                text.push_str(v["text"].as_str().unwrap());
                let is_last = v.get("meta").is_some();
                assert_eq!(final_chunk, is_last, "final only on last chunk");
                if let Some(m) = v.get("meta") {
                    meta = Some(m.clone());
                }
            }
            Message::Done { job_id } => {
                assert_eq!(job_id, "job-8m");
                break;
            }
            other => panic!("unexpected {other:?}"),
        }
    }
    assert!(chunks >= 2, "expected multiple chunks, got {chunks}");
    assert_eq!(text.chars().count(), 4_500_000);
    assert!(text.chars().all(|c| c == 'ب'));
    assert_eq!(meta.unwrap()["chars"], 4_500_000);
}

// 9. cancel during streaming: audio_in kept coming and partial/progress emitted; cancel ->
// exactly one cancelled within 5s, no further message, next job works without restart.
#[test]
fn conformance_09_cancel_during_streaming() {
    let mut e = Engine::spawn();
    e.expect_hello();
    e.load();
    e.send(&Message::Start {
        job_id: "job-s".into(),
        params: serde_json::json!({"delay_ms": 20}),
    });
    for _ in 0..3 {
        e.send(&audio_msg("job-s", &[0.0; 1600]));
    }
    // Read at least one partial/progress before cancelling.
    let mut saw_stream = false;
    while !saw_stream {
        match e.recv_msg() {
            Message::Partial { .. } | Message::Progress { .. } => saw_stream = true,
            other => panic!("unexpected {other:?}"),
        }
    }
    e.send(&Message::Cancel {
        job_id: "job-s".into(),
    });
    let t0 = Instant::now();
    let mut cancelled = 0;
    loop {
        match e.recv_msg() {
            Message::Cancelled { job_id } => {
                assert_eq!(job_id, "job-s");
                cancelled += 1;
                break;
            }
            Message::Partial { .. } | Message::Progress { .. } => {}
            other => panic!("unexpected {other:?}"),
        }
    }
    assert_eq!(cancelled, 1);
    assert!(t0.elapsed() < Duration::from_secs(5));
    // Next job must work without restart; and no extra message for job-s may appear.
    e.send(&Message::Start {
        job_id: "job-s2".into(),
        params: serde_json::json!({}),
    });
    e.send(&text_msg("job-s2", "سلام"));
    e.send(&Message::End {
        job_id: "job-s2".into(),
    });
    loop {
        match e.recv_msg() {
            Message::Done { job_id } => {
                assert_eq!(job_id, "job-s2");
                break;
            }
            Message::Partial { job_id, .. } | Message::Result { job_id, .. } => {
                assert_eq!(job_id, "job-s2")
            }
            Message::Cancelled { job_id } => panic!("unexpected cancelled for {job_id}"),
            other => panic!("unexpected {other:?}"),
        }
    }
    assert!(e.shutdown().success());
}

// 10. Simultaneous bulk send/receive: host sends many audio_in frames while engine emits
// partial/progress; no deadlock, all bytes accounted for.
#[test]
fn conformance_10_bulk_bidirectional() {
    let mut e = Engine::spawn();
    e.expect_hello();
    e.load();
    e.send(&Message::Start {
        job_id: "job-bulk".into(),
        params: serde_json::json!({}),
    });
    let frames: usize = 300;
    let samples_per_frame: usize = 1600;
    // Send in a thread, read in the main thread concurrently.
    let mut stdin = e.stdin.take().expect("stdin");
    let stdin_handle = std::thread::spawn(move || {
        for _ in 0..frames {
            let payload: Vec<u8> = vec![0u8; samples_per_frame * 4];
            let msg = Message::AudioIn {
                job_id: "job-bulk".into(),
                rate: 16000,
                channels: 1,
                format: "f32le".into(),
                payload,
            };
            let frame = Frame::from_header(&msg.header(), msg.payload().to_vec()).unwrap();
            write_frame(&mut stdin, &frame).unwrap();
        }
        let end = Message::End {
            job_id: "job-bulk".into(),
        };
        let frame = Frame::from_header(&end.header(), vec![]).unwrap();
        write_frame(&mut stdin, &frame).unwrap();
        stdin
    });
    let mut partials = 0usize;
    let mut progresses = 0usize;
    let mut result_meta = None;
    loop {
        match e.recv_msg() {
            Message::Partial { .. } => partials += 1,
            Message::Progress { .. } => progresses += 1,
            Message::Result { payload, .. } => {
                result_meta = Some(serde_json::from_slice::<serde_json::Value>(&payload).unwrap());
            }
            Message::Done { job_id } => {
                assert_eq!(job_id, "job-bulk");
                break;
            }
            other => panic!("unexpected {other:?}"),
        }
    }
    e.stdin = Some(stdin_handle.join().unwrap());
    let meta = result_meta.unwrap();
    assert_eq!(meta["meta"]["audio_frames"], frames);
    assert_eq!(meta["meta"]["audio_samples"], frames * samples_per_frame);
    assert_eq!(partials, frames);
    assert_eq!(progresses, frames);
    assert!(e.shutdown().success());
}

// Extra: start before load -> invalid_state, then load and run.
#[test]
fn extra_start_before_load_is_invalid_state() {
    let mut e = Engine::spawn();
    e.expect_hello();
    e.send(&Message::Start {
        job_id: "j".into(),
        params: serde_json::json!({}),
    });
    match e.recv_msg() {
        Message::Error { code, fatal, .. } => {
            assert_eq!(code, "invalid_state");
            assert!(!fatal);
        }
        other => panic!("unexpected {other:?}"),
    }
    e.load();
    e.send(&Message::Start {
        job_id: "j".into(),
        params: serde_json::json!({}),
    });
    e.send(&Message::End { job_id: "j".into() });
    assert!(matches!(e.recv_msg(), Message::Result { .. }));
    assert!(matches!(e.recv_msg(), Message::Done { .. }));
    assert!(e.shutdown().success());
}

// Extra: EOF on stdin exits with code 0.
#[test]
fn extra_eof_exits_zero() {
    let mut e = Engine::spawn();
    e.expect_hello();
    drop(e.stdin.take());
    let status = e.child.wait().unwrap();
    assert!(status.success());
}

// Extra: an unknown mode in start params -> invalid_input, job closes with error (non fatal),
// engine still usable.
#[test]
fn extra_invalid_mode() {
    let mut e = Engine::spawn();
    e.expect_hello();
    e.load();
    e.send(&Message::Start {
        job_id: "j".into(),
        params: serde_json::json!({"mode": "nope"}),
    });
    match e.recv_msg() {
        Message::Error { job_id, code, .. } => {
            assert_eq!(job_id.as_deref(), Some("j"));
            assert_eq!(code, "invalid_input");
        }
        other => panic!("unexpected {other:?}"),
    }
    // Engine still works.
    e.send(&Message::Start {
        job_id: "j2".into(),
        params: serde_json::json!({}),
    });
    e.send(&text_msg("j2", "خوب"));
    e.send(&Message::End {
        job_id: "j2".into(),
    });
    loop {
        match e.recv_msg() {
            Message::Done { .. } => break,
            Message::Partial { .. } | Message::Result { .. } => {}
            other => panic!("unexpected {other:?}"),
        }
    }
    assert!(e.shutdown().success());
}

// Extra: a non-fatal callback error is the job's single terminal message; the job closes (the
// next `start` is not `busy`) and leftover inputs of the failed job are dropped silently.
#[test]
fn extra_callback_error_closes_job() {
    let mut e = Engine::spawn();
    e.expect_hello();
    e.load();
    e.send(&Message::Start {
        job_id: "jerr".into(),
        params: serde_json::json!({}),
    });
    // A malformed `text_in` payload fails inside the runtime's `text` step (fatal: false).
    e.send(&Message::TextIn {
        job_id: "jerr".into(),
        lang: Some("fa".into()),
        payload: b"not json".to_vec(),
    });
    match e.recv_msg() {
        Message::Error {
            job_id,
            code,
            fatal,
            ..
        } => {
            assert_eq!(job_id.as_deref(), Some("jerr"));
            assert_eq!(code, "invalid_input");
            assert!(!fatal);
        }
        other => panic!("unexpected {other:?}"),
    }
    // Leftover input of the failed job must not produce an `invalid_state` error.
    e.send(&Message::End {
        job_id: "jerr".into(),
    });
    e.send(&Message::Start {
        job_id: "jnext".into(),
        params: serde_json::json!({}),
    });
    e.send(&text_msg("jnext", "خوب"));
    e.send(&Message::End {
        job_id: "jnext".into(),
    });
    loop {
        match e.recv_msg() {
            Message::Done { job_id } => {
                assert_eq!(job_id, "jnext");
                break;
            }
            Message::Partial { job_id, .. } => assert_eq!(job_id, "jnext"),
            Message::Result { job_id, .. } => assert_eq!(job_id, "jnext"),
            other => panic!("unexpected message after callback error: {other:?}"),
        }
    }
    assert!(e.shutdown().success());
}
