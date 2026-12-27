//! Test 9 (cancel during streaming): while `audio_in` is sent continuously and `partial`/
//! `progress`/`audio_out` arrive, `cancel` is sent; the engine emits exactly one `cancelled`
//! within 5 s, no further message for that job, and the next job works without a restart.
use std::time::{Duration, Instant};

use crate::harness::{Config, Session, default_input_kind, msg_type};
use engine_protocol::Message;

pub fn run(cfg: &Config) -> Result<String, String> {
    let mut s = Session::start(cfg)?;
    let job = "conf-stream-1";
    // Use cancel_params so the engine has a per-input delay (echo: delay_ms)
    s.proc.send(&Message::Start {
        job_id: job.into(),
        params: cfg.cancel_params.clone(),
    })?;

    // Use the configured input (real speech raw file or the 1 s test sine).
    let samples = crate::harness::make_audio(cfg)?;
    let mut sent = 0usize;
    for _ in 0..2 {
        s.proc.send(&crate::harness::audio_in(job, &samples))?;
        sent += 1;
    }
    // Wait briefly for a streaming message (partial/progress/audio_out). Engines that only
    // produce output in `end` (file-style engines) will not send one: cancel anyway after a
    // short window, which still tests cancel during input.
    let mut saw_stream = false;
    let t0 = Instant::now();
    let stream_wait = Duration::from_millis(cfg.read_timeout.as_millis().min(500) as u64);
    if t0.elapsed() < stream_wait {
        let left = stream_wait.saturating_sub(t0.elapsed());
        match s.proc.recv_msg(left) {
            Ok(Message::Partial { .. } | Message::Progress { .. } | Message::AudioOut { .. }) => {
                saw_stream = true;
            }
            Ok(Message::Error { code, .. }) => {
                return Err(format!(
                    "engine error `{code}` while streaming (inputs sent={sent})"
                ));
            }
            Ok(other) => {
                return Err(format!("unexpected `{}` while streaming", msg_type(&other)));
            }
            Err(e) if e.starts_with("timeout") => {}
            Err(e) => return Err(e),
        }
    }
    // Send the cancel while the engine may still be processing the queued audio.
    s.proc.send(&Message::Cancel { job_id: job.into() })?;
    let tc = Instant::now();
    let mut cancelled = 0usize;
    loop {
        let left = Duration::from_secs(5).saturating_sub(tc.elapsed());
        if left.is_zero() {
            return Err("no `cancelled` within 5 s".into());
        }
        let m = s.proc.recv_msg(left)?;
        match &m {
            Message::Cancelled { job_id } => {
                if job_id != job {
                    return Err(format!("cancelled for wrong job `{job_id}`"));
                }
                cancelled += 1;
                break;
            }
            Message::Partial { .. } | Message::Progress { .. } | Message::AudioOut { .. } => {}
            other => {
                return Err(format!("expected `cancelled`, got `{}`", msg_type(other)));
            }
        }
    }
    let elapsed = tc.elapsed();
    if cancelled != 1 {
        return Err(format!("expected exactly 1 cancelled, got {cancelled}"));
    }

    // Next job must work on the same process without restart.
    let job2 = "conf-stream-2";
    s.proc.send(&Message::Start {
        job_id: job2.into(),
        params: cfg.job_params.clone(),
    })?;
    match default_input_kind(cfg) {
        crate::harness::InputKind::Audio => {
            s.proc
                .send(&crate::harness::audio_in(job2, &samples[..16_000]))?;
        }
        _ => {
            crate::harness::send_input(&mut s, cfg, job2)?;
        }
    }
    s.proc.send(&Message::End {
        job_id: job2.into(),
    })?;
    let deadline = Instant::now() + cfg.timeout;
    loop {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err("next job after streaming cancel did not finish".into());
        }
        let m = s.proc.recv_msg(left)?;
        match &m {
            Message::Done { job_id } if job_id == job2 => break,
            Message::Partial { job_id, .. }
            | Message::Progress { job_id, .. }
            | Message::AudioOut { job_id, .. }
            | Message::Result { job_id, .. }
                if job_id == job2 => {}
            Message::Cancelled { job_id }
            | Message::Error {
                job_id: Some(job_id),
                ..
            } if job_id == job => {
                return Err(format!(
                    "stray message for cancelled job: `{}`",
                    msg_type(&m)
                ));
            }
            other => {
                return Err(format!(
                    "unexpected `{}` while running the job after cancel",
                    msg_type(other)
                ));
            }
        }
    }
    s.shutdown()?;
    Ok(format!(
        "cancel during streaming (streaming messages observed={saw_stream}) -> exactly one `cancelled` in {:.3}s; next job done on same process",
        elapsed.as_secs_f64()
    ))
}
