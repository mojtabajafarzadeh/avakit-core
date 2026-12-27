//! Test 5 (bad input): invalid JSON header, unknown message type, payload over limit
//! -> an `error` with an appropriate code; engine does not crash (if non-fatal) and the next
//! job works.
use std::time::Duration;

use crate::harness::{Config, Process, Session, msg_type, send_input};
use engine_protocol::Message;
use engine_protocol::frame::{MAX_HEADER_BYTES, MAX_PAYLOAD_BYTES};

fn raw_header_frame(header: &[u8], payload_len: u32) -> Vec<u8> {
    let mut out = Vec::new();
    out.extend_from_slice(&(header.len() as u32).to_le_bytes());
    out.extend_from_slice(&payload_len.to_le_bytes());
    out.extend_from_slice(header);
    out
}

/// Read until an `error` message; returns its code and fatal flag.
fn expect_error(
    proc: &mut Process,
    timeout: Duration,
    what: &str,
) -> Result<(String, bool), String> {
    let m = proc.recv_msg(timeout)?;
    match m {
        Message::Error { code, fatal, .. } => Ok((code, fatal)),
        other => Err(format!(
            "{what}: expected `error`, got `{}`",
            msg_type(&other)
        )),
    }
}

pub fn run(cfg: &Config) -> Result<String, String> {
    let mut s = Session::start(cfg)?;

    // (a) unknown message type
    let f = engine_protocol::frame::Frame::from_header(
        &serde_json::json!({"type": "conformance_unknown_type"}),
        vec![],
    )
    .map_err(|e| e.to_string())?;
    let mut raw = Vec::new();
    engine_protocol::frame::write_frame(&mut raw, &f).map_err(|e| e.to_string())?;
    s.proc.send_raw(&raw)?;
    let (code, fatal) = expect_error(&mut s.proc, cfg.read_timeout, "unknown type")?;
    if code != "unknown_type" {
        return Err(format!(
            "unknown type: expected code `unknown_type`, got `{code}`"
        ));
    }
    if fatal {
        return Err("unknown type should not be fatal".into());
    }

    // (b) invalid JSON header
    s.proc.send_raw(&raw_header_frame(b"{not json", 0))?;
    let (code, fatal) = expect_error(&mut s.proc, cfg.read_timeout, "invalid json header")?;
    if code != "protocol_error" {
        return Err(format!(
            "invalid json: expected code `protocol_error`, got `{code}`"
        ));
    }
    if fatal {
        return Err("invalid JSON header should not be fatal".into());
    }

    // (c) header length over limit: rejected before reading the header bytes
    let over = ((MAX_HEADER_BYTES + 1) as u32).to_le_bytes();
    let mut raw = Vec::new();
    raw.extend_from_slice(&over);
    raw.extend_from_slice(&0u32.to_le_bytes());
    s.proc.send_raw(&raw)?;
    let (code, fatal) = expect_error(&mut s.proc, cfg.read_timeout, "header over limit")?;
    if code != "protocol_error" {
        return Err(format!(
            "header over limit: expected `protocol_error`, got `{code}`"
        ));
    }
    if !fatal {
        return Err("header over limit should be fatal".into());
    }
    // Fatal error: the engine may stop reading further input. Check the process exits or
    // responds; either way it must not be left in a zombie state.
    let _ = s.proc.child.try_wait();
    s.proc.kill();

    // (d) payload over limit on a fresh process (fatal too), to verify it independently
    let mut proc = Process::spawn(&cfg.exec, &cfg.cwd)?;
    let hello = proc.recv_msg(cfg.read_timeout)?;
    if !matches!(hello, Message::Hello { .. }) {
        return Err("fresh process did not start with hello".into());
    }
    let header = serde_json::json!({"type":"audio_in","job_id":"conf-over","rate":16000,"channels":1,"format":"f32le"}).to_string();
    let mut raw = Vec::new();
    raw.extend_from_slice(&(header.len() as u32).to_le_bytes());
    raw.extend_from_slice(&((MAX_PAYLOAD_BYTES + 1) as u32).to_le_bytes());
    raw.extend_from_slice(header.as_bytes());
    proc.send_raw(&raw)?;
    let (code, fatal) = expect_error(&mut proc, cfg.read_timeout, "payload over limit")?;
    if code != "protocol_error" {
        return Err(format!(
            "payload over limit: expected `protocol_error`, got `{code}`"
        ));
    }
    if !fatal {
        return Err("payload over limit should be fatal".into());
    }

    // (e) A fresh engine still starts and works after the bad-input processes.
    let mut s2 = Session::start(cfg)?;
    let job = "conf-after-bad";
    s2.proc.send(&Message::Start {
        job_id: job.into(),
        params: cfg.job_params.clone(),
    })?;
    send_input(&mut s2, cfg, job)?;
    s2.proc.send(&Message::End { job_id: job.into() })?;
    let deadline = std::time::Instant::now() + cfg.timeout;
    loop {
        let left = deadline.saturating_duration_since(std::time::Instant::now());
        if left.is_zero() {
            return Err("job after bad input did not finish".into());
        }
        let m = s2.proc.recv_msg(left)?;
        match &m {
            Message::Done { job_id } if job_id == job => break,
            Message::Partial { .. }
            | Message::Progress { .. }
            | Message::AudioOut { .. }
            | Message::Result { .. } => {}
            other => {
                return Err(format!(
                    "job after bad input: unexpected `{}`",
                    msg_type(other)
                ));
            }
        }
    }
    s2.shutdown()?;
    Ok("unknown_type + protocol_error (invalid JSON), fatal protocol_error for header/payload over limit; fresh engine job ok".into())
}
