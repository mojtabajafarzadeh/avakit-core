//! Test 1 (load): `hello` with protocol=1, id, version matching the manifest, then `ready` after `load`.
use crate::harness::{Config, Process, msg_type};

pub fn run(cfg: &Config) -> Result<String, String> {
    let mut proc = Process::spawn(&cfg.exec, &cfg.cwd)?;
    let first = proc.recv_msg(cfg.read_timeout)?;
    match &first {
        engine_protocol::Message::Hello {
            protocol,
            id,
            version,
        } => {
            if *protocol != engine_protocol::PROTOCOL_VERSION {
                return Err(format!(
                    "hello.protocol={protocol}, expected {}",
                    engine_protocol::PROTOCOL_VERSION
                ));
            }
            if *id != cfg.manifest.id {
                return Err(format!(
                    "hello.id=`{id}` != manifest.id=`{}`",
                    cfg.manifest.id
                ));
            }
            if *version != cfg.manifest.version {
                return Err(format!(
                    "hello.version=`{version}` != manifest.version=`{}`",
                    cfg.manifest.version
                ));
            }
        }
        other => {
            return Err(format!(
                "first message was `{}`, expected `hello`",
                msg_type(other)
            ));
        }
    }
    // load -> ready (or an error for a bad model)
    proc.send(&engine_protocol::Message::Load {
        model_id: cfg.model_id.clone(),
        model_dir: cfg.model_dir.clone(),
        params: cfg.load_params.clone(),
    })?;
    let ready = proc.recv_msg(cfg.timeout)?;
    match ready {
        engine_protocol::Message::Ready { output_rate, .. } => {
            proc.send(&engine_protocol::Message::Shutdown)?;
            let code = crate::harness::wait_exit(&mut proc, std::time::Duration::from_secs(3))?;
            if code != 0 {
                return Err(format!("exit code after shutdown was {code}, expected 0"));
            }
            Ok(format!(
                "hello ok (protocol=1, id={}, version={}); ready ok (output_rate={:?})",
                cfg.manifest.id, cfg.manifest.version, output_rate
            ))
        }
        engine_protocol::Message::Error { code, message, .. } => {
            Err(format!("load returned error: {code}: {message}"))
        }
        other => Err(format!(
            "expected `ready` after load, got `{}`",
            msg_type(&other)
        )),
    }
}
