//! `engine-conformance`: spawns an engine and runs the mandatory conformance scenarios of
//! `docs/protocol.md` §۱۴ against it.
//!
//! Usage:
//! ```text
//! engine-conformance --manifest path/to/engine.json [options]
//!   --manifest <file>     engine.json (required); exec = <manifest dir>/<manifest.exec>
//!   --model-id <id>      model id sent in `load` (default: manifest default model or "default")
//!   --model-dir <dir>    model_dir sent in `load` (default: <manifest dir>/models)
//!   --load-params <json> params for `load` (default {"threads":4})
//!   --params <json>      params for normal jobs (default {})
//!   --cancel-params <json> params for cancel tests (echo: {"delay_ms":100}; default --params)
//!   --big64k-params <json> params for the >64KB test (echo: {"mode":"big64k"})
//!   --big8m-params <json>  params for the >8MB test (echo: {"mode":"big8m"})
//!   --input-file <file>  audio raw f32le 16k mono input for audio engines, or image path
//!   --text <text>        text input for text engines (default "سلام دنیا")
//!   --timeout <seconds>  per-job timeout (default 60)
//!   --only <n[,m...]>    run only these scenario numbers (1-10)
//! ```

use std::path::PathBuf;
use std::time::Duration;

use engine_conformance::harness::Config;
use engine_conformance::run_scenarios;

fn usage() -> ! {
    eprintln!(
        "usage: engine-conformance --manifest <engine.json> [--model-id ID] [--model-dir DIR] \
         [--load-params JSON] [--params JSON] [--cancel-params JSON] [--big64k-params JSON] \
         [--big8m-params JSON] [--input-file FILE] [--text TEXT] [--timeout SECS] \
         [--only 1,2,...]"
    );
    std::process::exit(2)
}

fn parse_json(s: &str, what: &str) -> serde_json::Value {
    serde_json::from_str(s).unwrap_or_else(|e| {
        eprintln!("invalid JSON for {what}: {e}");
        std::process::exit(2)
    })
}

struct Args {
    cfg: Config,
    only: Option<Vec<u32>>,
}

fn parse_args() -> Args {
    let argv: Vec<String> = std::env::args().skip(1).collect();
    let mut manifest_path: Option<PathBuf> = None;
    let mut model_id: Option<String> = None;
    let mut model_dir: Option<String> = None;
    let mut load_params = serde_json::json!({"threads": 4});
    let mut params = serde_json::json!({});
    let mut cancel_params: Option<serde_json::Value> = None;
    let mut big64k_params: Option<serde_json::Value> = None;
    let mut big8m_params: Option<serde_json::Value> = None;
    let mut input_file: Option<PathBuf> = None;
    let mut text = "سلام دنیا".to_string();
    let mut timeout = Duration::from_secs(60);
    let mut only: Option<Vec<u32>> = None;

    let mut i = 0;
    while i < argv.len() {
        let need = |i: usize| -> String { argv.get(i + 1).cloned().unwrap_or_else(|| usage()) };
        match argv[i].as_str() {
            "--manifest" => manifest_path = Some(PathBuf::from(need(i))),
            "--model-id" => model_id = Some(need(i)),
            "--model-dir" => model_dir = Some(need(i)),
            "--load-params" => load_params = parse_json(&need(i), "--load-params"),
            "--params" => params = parse_json(&need(i), "--params"),
            "--cancel-params" => cancel_params = Some(parse_json(&need(i), "--cancel-params")),
            "--big64k-params" => big64k_params = Some(parse_json(&need(i), "--big64k-params")),
            "--big8m-params" => big8m_params = Some(parse_json(&need(i), "--big8m-params")),
            "--input-file" => input_file = Some(PathBuf::from(need(i))),
            "--text" => text = need(i),
            "--timeout" => {
                let secs: u64 = need(i).parse().unwrap_or_else(|_| usage());
                timeout = Duration::from_secs(secs);
            }
            "--only" => {
                let list = need(i)
                    .split(',')
                    .filter(|s| !s.trim().is_empty())
                    .map(|s| s.trim().parse::<u32>().unwrap_or_else(|_| usage()))
                    .collect::<Vec<_>>();
                only = Some(list);
            }
            "-h" | "--help" => usage(),
            other => {
                eprintln!("unknown argument: {other}");
                usage()
            }
        }
        i += 2;
    }
    let manifest_path = manifest_path.unwrap_or_else(|| usage());
    let raw = std::fs::read_to_string(&manifest_path).unwrap_or_else(|e| {
        eprintln!("cannot read {}: {e}", manifest_path.display());
        std::process::exit(2)
    });
    let manifest = engine_protocol::EngineManifest::from_json_str(&raw).unwrap_or_else(|e| {
        eprintln!("invalid manifest {}: {e}", manifest_path.display());
        std::process::exit(2)
    });
    let cwd = manifest_path
        .parent()
        .map(|p| p.to_path_buf())
        .unwrap_or_else(|| PathBuf::from("."));
    let exec = cwd.join(&manifest.exec);
    let model_id = model_id
        .or_else(|| manifest.default_model_id().map(str::to_string))
        .unwrap_or_else(|| "default".to_string());
    let model_dir = model_dir.unwrap_or_else(|| cwd.join("models").display().to_string());
    let cancel_params = cancel_params.unwrap_or_else(|| params.clone());
    // Defaults for the reference echo engine so its 10 scenarios run without extra flags.
    let is_echo = manifest.id == "echo";
    let big64k_params = big64k_params.unwrap_or_else(|| {
        if is_echo {
            serde_json::json!({"mode": "big64k"})
        } else {
            serde_json::json!({})
        }
    });
    let big8m_params = big8m_params.unwrap_or_else(|| {
        if is_echo {
            serde_json::json!({"mode": "big8m"})
        } else {
            serde_json::json!({})
        }
    });
    let cfg = Config {
        manifest,
        exec,
        cwd,
        model_id,
        model_dir,
        load_params,
        job_params: params,
        cancel_params,
        big64k_params,
        big8m_params,
        input_file,
        text,
        timeout,
        read_timeout: Duration::from_secs(10),
    };
    Args { cfg, only }
}

fn main() {
    let args = parse_args();
    let cfg = args.cfg;
    if !cfg.exec.is_file() {
        eprintln!("engine executable not found: {}", cfg.exec.display());
        std::process::exit(2);
    }
    let outcomes = run_scenarios(&cfg, args.only.as_deref());
    let mut passed = 0usize;
    let mut failed = 0usize;
    let mut skipped = 0usize;
    for o in &outcomes {
        match &o.result {
            Ok(msg) => {
                passed += 1;
                println!("PASS  {}: {msg}", o.name);
            }
            Err(msg) if msg.starts_with("SKIP:") => {
                skipped += 1;
                println!("SKIP  {}: {}", o.name, msg.trim_start_matches("SKIP: "));
            }
            Err(msg) => {
                failed += 1;
                println!("FAIL  {}: {msg}", o.name);
            }
        }
    }
    println!("SUMMARY passed={passed} failed={failed} skipped={skipped}");
    if failed > 0 {
        std::process::exit(1);
    }
}
