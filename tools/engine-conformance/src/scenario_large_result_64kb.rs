//! Test 7 (result > 64KB): the result JSON payload must be > 65,536 bytes, the frame header must
//! stay small, and the payload must arrive complete (reconstructed exactly).

use crate::harness::{Config, Session};
use engine_protocol::Message;

pub fn run(cfg: &Config) -> Result<String, String> {
    let mut s = Session::start(cfg)?;
    let job = "conf-64k-1";
    s.proc.send(&Message::Start {
        job_id: job.into(),
        params: cfg.big64k_params.clone(),
    })?;
    s.proc.send(&Message::End { job_id: job.into() })?;
    let mut payloads: Vec<Vec<u8>> = Vec::new();
    let start = std::time::Instant::now();
    loop {
        let left = cfg.timeout.saturating_sub(start.elapsed());
        if left.is_zero() {
            return Err("timed out waiting for done".into());
        }
        let f = s
            .proc
            .read_frame_timeout(left)?
            .ok_or("engine closed stdout")?;
        let hdr_len = serde_json::to_vec(&f.header())
            .map(|v| v.len())
            .unwrap_or(0);
        match Message::from_wire(&f.msg_type, &f.fields, f.payload)
            .map_err(|e| format!("decode error: {e}"))?
        {
            Message::Result {
                payload,
                final_chunk,
                ..
            } => {
                if hdr_len > 1024 {
                    return Err(format!("result frame header too large: {hdr_len} bytes"));
                }
                let _ = final_chunk;
                payloads.push(payload);
            }
            Message::Done { job_id } if job_id == job => break,
            Message::Partial { .. } | Message::Progress { .. } => {}
            other => return Err(format!("unexpected message {other:?}")),
        }
    }
    if payloads.is_empty() {
        return Err("no result payload".into());
    }
    let total: usize = payloads.iter().map(|p| p.len()).sum();
    if total <= 65_536 {
        return Err(format!("result payload is {total} bytes, expected > 65536"));
    }
    let joined: Vec<u8> = payloads.concat();
    let v: serde_json::Value =
        serde_json::from_slice(&joined).map_err(|e| format!("result payload not JSON: {e}"))?;
    let text = v
        .get("text")
        .and_then(|t| t.as_str())
        .ok_or("result has no text field")?;
    let chars = text.chars().count();
    s.shutdown()?;
    Ok(format!(
        "result payload {} bytes (> 64KB), {} frame(s), text chars={chars}, header stayed small",
        total,
        payloads.len()
    ))
}
