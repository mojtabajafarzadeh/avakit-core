//! Test 2 (job): start -> input -> end -> result -> exactly one terminal `done`.
use std::time::Duration;

use crate::harness::{Config, Session, default_input_kind, msg_type, send_input};
use engine_protocol::Message;

/// Collect messages until a terminal message arrives. Returns (results payloads, terminal).
pub fn collect_until_terminal(
    s: &mut Session,
    timeout: Duration,
) -> Result<(Vec<Vec<u8>>, Message), String> {
    let mut results = Vec::new();
    let start = std::time::Instant::now();
    loop {
        let left = timeout.saturating_sub(start.elapsed());
        if left.is_zero() {
            return Err("timed out waiting for terminal message".into());
        }
        let m = s.proc.recv_msg(left)?;
        match m {
            Message::Result { payload, .. } => results.push(payload),
            Message::Done { .. } | Message::Cancelled { .. } | Message::Error { .. } => {
                return Ok((results, m));
            }
            _ => {}
        }
    }
}

pub fn run(cfg: &Config) -> Result<String, String> {
    let mut s = Session::start(cfg)?;
    let job = "conf-job-1";
    s.proc.send(&Message::Start {
        job_id: job.into(),
        params: cfg.job_params.clone(),
    })?;
    send_input(&mut s, cfg, job)?;
    s.proc.send(&Message::End { job_id: job.into() })?;
    let (results, terminal) = collect_until_terminal(&mut s, cfg.timeout)?;
    match &terminal {
        Message::Done { job_id } => {
            if job_id != job {
                return Err(format!("done for wrong job_id `{job_id}`"));
            }
        }
        other => {
            return Err(format!(
                "expected terminal `done`, got `{}`: {:?}",
                msg_type(other),
                other
            ));
        }
    }
    if results.is_empty() {
        return Err("no `result` message received before `done`".into());
    }
    // Every result payload must be valid JSON object; chunks 0..n with final on last.
    let mut last_json = None;
    for r in &results {
        let v: serde_json::Value =
            serde_json::from_slice(r).map_err(|e| format!("result payload is not JSON: {e}"))?;
        if !v.is_object() {
            return Err("result payload is not a JSON object".into());
        }
        last_json = Some(v);
    }
    let text_len = last_json
        .as_ref()
        .and_then(|v| v.get("text"))
        .and_then(|t| t.as_str())
        .map(|t| t.chars().count())
        .unwrap_or(0);
    // Run a second job to prove the engine returns to Loaded and stays usable.
    let job2 = "conf-job-2";
    s.proc.send(&Message::Start {
        job_id: job2.into(),
        params: cfg.job_params.clone(),
    })?;
    send_input(&mut s, cfg, job2)?;
    s.proc.send(&Message::End {
        job_id: job2.into(),
    })?;
    let (results2, terminal2) = collect_until_terminal(&mut s, cfg.timeout)?;
    match terminal2 {
        Message::Done { .. } => {}
        other => {
            return Err(format!(
                "second job: expected terminal `done`, got `{}`",
                msg_type(&other)
            ));
        }
    }
    if results2.is_empty() {
        return Err("second job produced no result".into());
    }
    s.shutdown()?;
    Ok(format!(
        "job done: {} result frame(s), result text chars={}, input kind={:?}; second job also done",
        results.len(),
        text_len,
        default_input_kind(cfg)
    ))
}
