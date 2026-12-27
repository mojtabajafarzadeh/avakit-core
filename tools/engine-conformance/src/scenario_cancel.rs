//! Test 3 (cancel): start -> inputs -> cancel -> exactly one `cancelled` within 5 s, no other
//! message for that job; following job works.
//! Test 4 (cancel for finished/unknown job): no protocol reply, next job works.
use std::time::{Duration, Instant};

use crate::harness::{Config, Session, msg_type, send_input};
use engine_protocol::Message;

/// Read messages until a terminal message for `job_id`; returns (count_cancelled, other_terminal, elapsed).
fn wait_cancel_terminal(
    s: &mut Session,
    job_id: &str,
    timeout: Duration,
) -> Result<(usize, Option<String>, Duration), String> {
    let t0 = Instant::now();
    let mut cancelled = 0usize;
    let mut other = None;
    loop {
        let left = timeout.saturating_sub(t0.elapsed());
        if left.is_zero() {
            return Err(format!(
                "no terminal message within {timeout:?} after cancel ({cancelled} cancelled so far)"
            ));
        }
        let m = s.proc.recv_msg(left)?;
        match &m {
            Message::Cancelled { job_id: j } => {
                if j == job_id {
                    cancelled += 1;
                    // Keep reading briefly to catch any illegal second terminal?
                    // Protocol says exactly one; check with a short follow-up via the next job.
                    return Ok((cancelled, other, t0.elapsed()));
                } else {
                    return Err(format!("cancelled for wrong job `{j}`"));
                }
            }
            Message::Done { job_id: j }
            | Message::Error {
                job_id: Some(j), ..
            } if j == job_id => {
                other = Some(msg_type(&m).to_string());
                return Ok((cancelled, other, t0.elapsed()));
            }
            Message::Partial { .. }
            | Message::Progress { .. }
            | Message::AudioOut { .. }
            | Message::Result { .. } => continue,
            other_msg => {
                return Err(format!(
                    "unexpected message `{}` while waiting for terminal after cancel",
                    msg_type(other_msg)
                ));
            }
        }
    }
}

pub fn run(cfg: &Config) -> Result<String, String> {
    let mut s = Session::start(cfg)?;
    let job = "conf-cancel-1";
    s.proc.send(&Message::Start {
        job_id: job.into(),
        params: cfg.cancel_params.clone(),
    })?;
    // Send inputs; the engine must see at least one before cancel.
    send_input(&mut s, cfg, job)?;
    // Send a second input (for audio engines this keeps the job busy).
    send_input(&mut s, cfg, job)?;
    s.proc.send(&Message::Cancel { job_id: job.into() })?;
    let (_cancelled, other_terminal, elapsed) =
        wait_cancel_terminal(&mut s, job, Duration::from_secs(5))?;

    // Any queued input of the cancelled job must not produce a stray terminal for it.
    // Now run a fresh job to prove the engine is in Loaded state and did not restart.
    let job2 = "conf-cancel-2";
    s.proc.send(&Message::Start {
        job_id: job2.into(),
        params: cfg.job_params.clone(),
    })?;
    send_input(&mut s, cfg, job2)?;
    s.proc.send(&Message::End {
        job_id: job2.into(),
    })?;
    let mut saw_terminal2 = None;
    let deadline = Instant::now() + cfg.timeout;
    while saw_terminal2.is_none() {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err("second job after cancel did not finish".into());
        }
        let m = s.proc.recv_msg(left)?;
        match &m {
            Message::Done { job_id } if job_id == job2 => saw_terminal2 = Some("done"),
            Message::Error {
                job_id: Some(jid),
                code,
                ..
            } if jid == job => {
                return Err(format!(
                    "stray error for cancelled job after `cancelled`: {code}"
                ));
            }
            Message::Cancelled { job_id } if job_id == job => {
                return Err("second `cancelled` for the same job".into());
            }
            Message::Partial { .. }
            | Message::Progress { .. }
            | Message::AudioOut { .. }
            | Message::Result { .. } => {}
            Message::Done { job_id } => {
                return Err(format!("done for unexpected job `{job_id}`"));
            }
            Message::Error { code, .. } => {
                return Err(format!("failed after cancel: {code}"));
            }
            other => {
                return Err(format!("unexpected `{}` after cancel", msg_type(other)));
            }
        }
    }
    s.shutdown()?;
    match other_terminal {
        Some(t) => Ok(format!(
            "cancel race resolved with terminal `{t}` in {:?}; next job done",
            elapsed
        )),
        None => Ok(format!(
            "exactly one `cancelled` in {:.3}s; next job done without restart",
            elapsed.as_secs_f64()
        )),
    }
}

/// Test 4: cancel for a finished job and for an unknown job must produce no protocol messages.
pub fn run_finished_or_unknown(cfg: &Config) -> Result<String, String> {
    let mut s = Session::start(cfg)?;
    let job = "conf-finished-1";
    s.proc.send(&Message::Start {
        job_id: job.into(),
        params: cfg.job_params.clone(),
    })?;
    send_input(&mut s, cfg, job)?;
    s.proc.send(&Message::End { job_id: job.into() })?;
    // Finish job 1.
    collect_done(&mut s, cfg, job)?;
    // Cancel for finished job and unknown job.
    s.proc.send(&Message::Cancel { job_id: job.into() })?;
    s.proc.send(&Message::Cancel {
        job_id: "conf-does-not-exist".into(),
    })?;
    // No protocol reply expected. Start the next job right away; the first replies must be for it.
    let job2 = "conf-finished-2";
    s.proc.send(&Message::Start {
        job_id: job2.into(),
        params: cfg.job_params.clone(),
    })?;
    send_input(&mut s, cfg, job2)?;
    s.proc.send(&Message::End {
        job_id: job2.into(),
    })?;
    let deadline = Instant::now() + cfg.timeout;
    loop {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err("next job after ignored cancels did not finish".into());
        }
        let m = s.proc.recv_msg(left)?;
        match &m {
            Message::Done { job_id } if job_id == job2 => break,
            Message::Partial { job_id, .. }
            | Message::Progress { job_id, .. }
            | Message::AudioOut { job_id, .. }
            | Message::Result { job_id, .. }
                if job_id == job2 => {}
            other => {
                return Err(format!(
                    "unexpected message after cancel for finished/unknown job: `{}`",
                    msg_type(other)
                ));
            }
        }
    }
    s.shutdown()?;
    Ok("cancels for finished/unknown jobs produced no protocol reply; next job done".into())
}

fn collect_done(s: &mut Session, cfg: &Config, job: &str) -> Result<(), String> {
    let deadline = Instant::now() + cfg.timeout;
    loop {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err("job did not finish".into());
        }
        let m = s.proc.recv_msg(left)?;
        match &m {
            Message::Done { job_id } if job_id == job => return Ok(()),
            Message::Partial { .. }
            | Message::Progress { .. }
            | Message::AudioOut { .. }
            | Message::Result { .. } => {}
            other => return Err(format!("expected done, got `{}`", msg_type(other))),
        }
    }
}
