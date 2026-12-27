//! Test 8 (result > 8MB): split into multiple `result` frames with `chunk` continuous from 0,
//! `final: true` only on the last, each payload <= 8,388,608 bytes, reconstruction complete.

use crate::harness::{Config, Session};
use engine_protocol::Message;
use engine_protocol::frame::MAX_PAYLOAD_BYTES;

pub fn run(cfg: &Config) -> Result<String, String> {
    let mut s = Session::start(cfg)?;
    let job = "conf-8m-1";
    s.proc.send(&Message::Start {
        job_id: job.into(),
        params: cfg.big8m_params.clone(),
    })?;
    s.proc.send(&Message::End { job_id: job.into() })?;
    let mut expected_chunk: u32 = 0;
    let mut text = String::new();
    let mut chunks = 0usize;
    let mut meta: Option<serde_json::Value> = None;
    let start = std::time::Instant::now();
    loop {
        let left = cfg.timeout.saturating_sub(start.elapsed());
        if left.is_zero() {
            return Err("timed out waiting for done".into());
        }
        let m = s.proc.recv_msg(left)?;
        match m {
            Message::Result {
                payload,
                chunk,
                final_chunk,
                ..
            } => {
                if payload.len() > MAX_PAYLOAD_BYTES {
                    return Err(format!("payload {} bytes exceeds 8,388,608", payload.len()));
                }
                if chunk != expected_chunk {
                    return Err(format!(
                        "chunk numbering broken: got {chunk}, expected {expected_chunk}"
                    ));
                }
                expected_chunk += 1;
                chunks += 1;
                let v: serde_json::Value = serde_json::from_slice(&payload)
                    .map_err(|e| format!("chunk payload not JSON: {e}"))?;
                if let Some(t) = v.get("text").and_then(|t| t.as_str()) {
                    text.push_str(t);
                }
                if v.get("meta").is_some() {
                    meta = Some(v["meta"].clone());
                    if !final_chunk {
                        return Err("meta present on non-final chunk".into());
                    }
                }
                if final_chunk && meta.is_none() {
                    return Err("final chunk must carry meta".into());
                }
            }
            Message::Done { job_id } if job_id == job => break,
            Message::Partial { .. } | Message::Progress { .. } => {}
            other => return Err(format!("unexpected message {other:?}")),
        }
    }
    if chunks < 2 {
        return Err(format!(
            "expected >= 2 chunks for a >8MB result, got {chunks}"
        ));
    }
    let meta = meta.ok_or("no meta received")?;
    let expected_chars = meta
        .get("chars")
        .and_then(|c| c.as_u64())
        .ok_or("meta.chars missing")? as usize;
    if text.chars().count() != expected_chars {
        return Err(format!(
            "reconstructed text has {} chars, expected {expected_chars}",
            text.chars().count()
        ));
    }
    s.shutdown()?;
    Ok(format!(
        "{chunks} chunks, last final=true, reconstruction {} chars matches meta.chars={expected_chars}",
        text.chars().count()
    ))
}
