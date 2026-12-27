//! Library part of `engine-conformance`: scenario runners usable from the CLI and from tests.

pub mod harness;
pub mod scenario_bad_input;
pub mod scenario_bidirectional_bulk;
pub mod scenario_cancel;
pub mod scenario_cancel_streaming;
pub mod scenario_job;
pub mod scenario_large_result_64kb;
pub mod scenario_large_result_8mb;
pub mod scenario_load;
pub mod scenario_shutdown;

use harness::Config;

/// Outcome of one scenario.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Outcome {
    pub number: u32,
    pub name: &'static str,
    pub result: Result<String, String>,
}

impl Outcome {
    pub fn is_skip(&self) -> bool {
        matches!(&self.result, Err(m) if m.starts_with("SKIP:"))
    }
}

/// Run scenarios 1-10 (filtered by `only` when given) against the engine described by `cfg`.
pub fn run_scenarios(cfg: &Config, only: Option<&[u32]>) -> Vec<Outcome> {
    let accepts_audio = cfg.manifest.accept_types().contains(&"audio");
    let is_echo = cfg.manifest.id == "echo";
    let run = |n: u32| -> bool { only.is_none_or(|list| list.contains(&n)) };

    type Scenario = (&'static str, Box<dyn Fn() -> Result<String, String>>);
    let tests: Vec<Scenario> = vec![
        (
            "1. load",
            Box::new({
                let c = cfg.clone();
                move || scenario_load::run(&c)
            }),
        ),
        (
            "2. job",
            Box::new({
                let c = cfg.clone();
                move || scenario_job::run(&c)
            }),
        ),
        (
            "3. cancel",
            Box::new({
                let c = cfg.clone();
                move || scenario_cancel::run(&c)
            }),
        ),
        (
            "4. cancel finished/unknown",
            Box::new({
                let c = cfg.clone();
                move || scenario_cancel::run_finished_or_unknown(&c)
            }),
        ),
        (
            "5. bad input",
            Box::new({
                let c = cfg.clone();
                move || scenario_bad_input::run(&c)
            }),
        ),
        (
            "6. shutdown",
            Box::new({
                let c = cfg.clone();
                move || scenario_shutdown::run(&c)
            }),
        ),
        (
            "7. result > 64KB",
            Box::new({
                let c = cfg.clone();
                move || {
                    if is_echo || !c.big64k_params.as_object().is_none_or(|o| o.is_empty()) {
                        scenario_large_result_64kb::run(&c)
                    } else {
                        Err("SKIP: pass --big64k-params for this engine".to_string())
                    }
                }
            }),
        ),
        (
            "8. result > 8MB",
            Box::new({
                let c = cfg.clone();
                move || {
                    if is_echo || !c.big8m_params.as_object().is_none_or(|o| o.is_empty()) {
                        scenario_large_result_8mb::run(&c)
                    } else {
                        Err("SKIP: pass --big8m-params for this engine".to_string())
                    }
                }
            }),
        ),
        (
            "9. cancel during streaming",
            Box::new({
                let c = cfg.clone();
                move || {
                    if accepts_audio {
                        scenario_cancel_streaming::run(&c)
                    } else {
                        Err("SKIP: engine does not accept audio input".to_string())
                    }
                }
            }),
        ),
        (
            "10. bulk bidirectional",
            Box::new({
                let c = cfg.clone();
                move || {
                    if accepts_audio {
                        scenario_bidirectional_bulk::run(&c)
                    } else {
                        Err("SKIP: engine does not accept audio input".to_string())
                    }
                }
            }),
        ),
    ];

    let mut out = Vec::new();
    for (idx, (name, f)) in tests.iter().enumerate() {
        let number = (idx + 1) as u32;
        if !run(number) {
            continue;
        }
        out.push(Outcome {
            number,
            name,
            result: f(),
        });
    }
    out
}
