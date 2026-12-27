//! Shared runtime for Rust sidecar engines implementing Engine Protocol v1 (`docs/protocol.md`).
//!
//! ```no_run
//! use engine_sdk::{Engine, EngineContext, JobContext, Result, run};
//! struct MyEngine;
//! impl Engine for MyEngine {
//!     fn id(&self) -> &str { "my-engine" }
//!     fn version(&self) -> &str { "0.1.0" }
//!     fn load(&mut self, _ctx: &EngineContext) -> Result<()> { Ok(()) }
//!     fn start(&mut self, _job: &JobContext, _params: &serde_json::Value) -> Result<()> { Ok(()) }
//!     fn audio(&mut self, _job: &JobContext, _pcm: &[f32], _rate: u32, _channels: u32) -> Result<()> { Ok(()) }
//!     fn text(&mut self, _job: &JobContext, _lang: Option<&str>, _text: &str) -> Result<()> { Ok(()) }
//!     fn file(&mut self, _job: &JobContext, _path: &str, _mime: Option<&str>) -> Result<()> { Ok(()) }
//!     fn end(&mut self, _job: &JobContext) -> Result<()> { Ok(()) }
//! }
//! fn main() { std::process::exit(run(MyEngine)); }
//! ```

pub mod channel;
pub mod cpu;
pub mod engine;
pub mod logging;
pub mod runtime;

pub use channel::{
    Receiver, RecvError, RecvTimeoutError, SendError, SendTimeoutError, Sender, bounded,
};
pub use cpu::{REQUIRED_FEATURES, check_cpu_features};
pub use engine::{Engine, EngineContext, EngineError, JobContext, Output, Result};
pub use runtime::run;

/// Default capacity of the `in_tx`/`out_tx` frame channels (`docs/protocol.md` §۷).
pub const FRAME_CHANNEL_CAPACITY: usize = 256;
/// Default capacity of the `control_tx` channel.
pub const CONTROL_CHANNEL_CAPACITY: usize = 16;
