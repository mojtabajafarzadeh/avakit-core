//! Logging: engine logs go ONLY to stderr, never to stdout (stdout is the protocol channel).

/// Write one log line to stderr with the engine id prefix.
pub fn log(engine_id: &str, message: &str) {
    eprintln!("[{engine_id}] {message}");
}
