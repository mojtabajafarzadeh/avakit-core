//! Test 6 (shutdown): `shutdown` -> exit code 0 in under 3 seconds.
use std::time::Instant;

use crate::harness::{Config, Session, wait_exit};
use engine_protocol::Message;

pub fn run(cfg: &Config) -> Result<String, String> {
    let mut s = Session::start(cfg)?;
    let t0 = Instant::now();
    s.proc.send(&Message::Shutdown)?;
    let code = wait_exit(&mut s.proc, std::time::Duration::from_secs(3))?;
    let elapsed = t0.elapsed();
    if code != 0 {
        return Err(format!("shutdown exit code {code}, expected 0"));
    }
    Ok(format!(
        "shutdown -> exit code 0 in {:.3}s",
        elapsed.as_secs_f64()
    ))
}
