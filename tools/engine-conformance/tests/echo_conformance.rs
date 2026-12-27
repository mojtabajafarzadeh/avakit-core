//! Runs all 10 conformance scenarios against the reference `engine-echo` binary.
//! The binary is built by cargo for the workspace; if it is not available the test is skipped.
use std::path::PathBuf;
use std::time::Duration;

use engine_conformance::harness::Config;
use engine_conformance::run_scenarios;
use engine_protocol::EngineManifest;

fn echo_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("engines")
        .join("echo")
}

fn target_debug() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("target")
        .join("debug")
}

#[test]
fn echo_passes_all_conformance_scenarios() {
    let dir = echo_dir();
    let manifest_raw = std::fs::read_to_string(dir.join("engine.json")).expect("echo engine.json");
    let manifest = EngineManifest::from_json_str(&manifest_raw).expect("valid manifest");
    let exec = target_debug().join(&manifest.exec);
    if !exec.is_file() {
        eprintln!(
            "skipping echo conformance: {} not built yet (run `cargo build -p engine-echo`)",
            exec.display()
        );
        return;
    }
    // Copy manifest + binary to a temp dir so the engine dir is self-contained.
    let tmp = std::env::temp_dir().join(format!("avakit-conf-echo-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&tmp);
    std::fs::create_dir_all(&tmp).unwrap();
    std::fs::copy(dir.join("engine.json"), tmp.join("engine.json")).unwrap();
    std::fs::copy(&exec, tmp.join(&manifest.exec)).unwrap();
    let cfg = Config {
        manifest,
        exec: tmp.join("engine-echo"),
        cwd: tmp.clone(),
        model_id: "echo".into(),
        model_dir: "/tmp".into(),
        load_params: serde_json::json!({"threads": 4}),
        job_params: serde_json::json!({}),
        cancel_params: serde_json::json!({"delay_ms": 100}),
        big64k_params: serde_json::json!({"mode": "big64k"}),
        big8m_params: serde_json::json!({"mode": "big8m"}),
        input_file: None,
        text: "سلام دنیا".into(),
        timeout: Duration::from_secs(30),
        read_timeout: Duration::from_secs(10),
    };
    let outcomes = run_scenarios(&cfg, None);
    assert_eq!(outcomes.len(), 10, "expected 10 scenarios");
    let mut failed = Vec::new();
    for o in &outcomes {
        if let Err(msg) = &o.result {
            failed.push(format!("{}: {msg}", o.name));
        }
    }
    let _ = std::fs::remove_dir_all(&tmp);
    assert!(
        failed.is_empty(),
        "conformance failures:\n{}",
        failed.join("\n")
    );
}
