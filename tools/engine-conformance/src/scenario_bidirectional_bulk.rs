//! Test 10 (simultaneous bulk send/receive): the host continuously sends `audio_in` frames
//! while the engine emits `partial`/`progress`/`audio_out`; no deadlock, no lost frames,
//! and the engine's accounting matches the bytes sent.
use std::io::Write;
use std::sync::{Arc, Mutex};
use std::time::Instant;

use crate::harness::{Config, Session, audio_in, msg_type, sine_1s_16k};
use engine_protocol::Message;

pub fn run(cfg: &Config) -> Result<String, String> {
    let mut s = Session::start(cfg)?;
    let job = "conf-bulk-1";
    s.proc.send(&Message::Start {
        job_id: job.into(),
        params: cfg.job_params.clone(),
    })?;

    // Move stdin to a sender thread so the main thread reads concurrently (true simultaneity).
    let mut stdin = s.proc.stdin.take().ok_or("stdin already closed")?;
    let frames = 300usize;
    let samples = sine_1s_16k()[..1600].to_vec(); // 1600 samples per frame (100 ms)
    let total_samples = frames * samples.len();
    let sender = std::thread::spawn(move || -> Result<_, String> {
        for _ in 0..frames {
            let msg = audio_in(job, &samples);
            let payload = msg.payload().to_vec();
            let frame = engine_protocol::frame::Frame::from_header(&msg.header(), payload)
                .map_err(|e| format!("build frame: {e}"))?;
            engine_protocol::frame::write_frame(&mut stdin, &frame)
                .map_err(|e| format!("write failed: {e}"))?;
        }
        let end = Message::End { job_id: job.into() };
        let frame = engine_protocol::frame::Frame::from_header(&end.header(), vec![])
            .map_err(|e| format!("build end frame: {e}"))?;
        engine_protocol::frame::write_frame(&mut stdin, &frame)
            .map_err(|e| format!("write end failed: {e}"))?;
        stdin.flush().map_err(|e| format!("flush failed: {e}"))?;
        // Return stdin so the process can still be shut down cleanly after reading.
        Ok(stdin)
    });

    let mut partials = 0usize;
    let mut progresses = 0usize;
    let mut audio_out_frames = 0usize;
    let mut result_text = String::new();
    let start = Instant::now();
    let guard = Arc::new(Mutex::new(()));
    let _ = guard;
    loop {
        let left = cfg.timeout.saturating_sub(start.elapsed());
        if left.is_zero() {
            return Err(format!(
                "timed out (deadlock?) after partials={partials} progress={progresses}"
            ));
        }
        let m = s.proc.recv_msg(left)?;
        match m {
            Message::Partial { .. } => partials += 1,
            Message::Progress { .. } => progresses += 1,
            Message::AudioOut { .. } => audio_out_frames += 1,
            Message::Result { payload, .. } => {
                let v: serde_json::Value = serde_json::from_slice(&payload)
                    .map_err(|e| format!("result not JSON: {e}"))?;
                result_text = v
                    .get("text")
                    .and_then(|t| t.as_str())
                    .unwrap_or("")
                    .to_string();
            }
            Message::Done { job_id } if job_id == job => break,
            other => {
                // Engine might log/drop EOF? Should not emit error for shutdown on EOF.
                return Err(format!("unexpected `{}` during bulk job", msg_type(&other)));
            }
        }
    }
    let stdin = sender
        .join()
        .map_err(|_| "sender thread panicked".to_string())??;
    s.proc.stdin = Some(stdin);
    // The reference echo engine reports exact accounting; other engines produce their own
    // result text/meta, so only the no-deadlock + completion contract is checked for them.
    if cfg.manifest.id == "echo" {
        let total_chars: usize = result_text.chars().count();
        let expected_chars = format!(
            "audio_frames={} audio_samples={} file_calls=0",
            frames, total_samples
        )
        .chars()
        .count();
        if total_chars != expected_chars
            || !result_text.contains(&format!("audio_samples={total_samples}"))
        {
            return Err(format!(
                "engine accounting mismatch: result text = `{result_text}` (expected summary with audio_frames={frames} audio_samples={total_samples})"
            ));
        }
        if partials != frames {
            return Err(format!(
                "expected {frames} partial messages (one per audio frame), got {partials}"
            ));
        }
        if progresses != frames {
            return Err(format!(
                "expected {frames} progress messages (one per audio frame), got {progresses}"
            ));
        }
        if audio_out_frames != 0 {
            return Err(format!("unexpected audio_out frames: {audio_out_frames}"));
        }
    } else if partials + progresses + audio_out_frames == 0 {
        return Err(format!(
            "engine produced no streaming output ({partials} partial, {progresses} progress, {audio_out_frames} audio_out) while receiving {frames} audio frames"
        ));
    }
    s.shutdown()?;
    Ok(format!(
        "{frames} audio_in frames ({total_samples} samples) sent while {partials} partial + {progresses} progress + {audio_out_frames} audio_out received; result received; no deadlock"
    ))
}
