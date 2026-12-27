//! Typed Engine Protocol v1 messages (`docs/protocol.md` §۳).

use serde_json::{Map, Value};

/// Convert a `serde_json::Value` object into a `Map`, rejecting non-objects.
fn as_object(v: Value, what: &str) -> Result<Map<String, Value>, String> {
    match v {
        Value::Object(m) => Ok(m),
        _ => Err(format!("{what} payload must be a JSON object")),
    }
}

/// Typed protocol messages.
///
/// Host -> engine: `Load`, `Start`, `AudioIn`, `TextIn`, `FileIn`, `End`, `Cancel`, `Shutdown`.
/// Engine -> host: `Hello`, `Ready`, `Partial`, `AudioOut`, `Result`, `Progress`, `Done`, `Cancelled`, `Error`.
///
/// Variants carrying a `payload: Vec<u8>` are raw bytes for transport; helpers below decode JSON payloads.
#[derive(Debug, Clone, PartialEq)]
pub enum Message {
    // ---- engine -> host ----
    Hello {
        protocol: u32,
        id: String,
        version: String,
    },
    Ready {
        output_rate: Option<u32>,
        sample_rate: Option<u32>,
        model_id: Option<String>,
    },
    Partial {
        job_id: String,
        payload: Vec<u8>,
    },
    AudioOut {
        job_id: String,
        rate: u32,
        channels: u32,
        format: String,
        payload: Vec<u8>,
    },
    Result {
        job_id: String,
        chunk: u32,
        final_chunk: bool,
        payload: Vec<u8>,
    },
    Progress {
        job_id: String,
        fraction: f32,
        current_ms: Option<u64>,
        total_ms: Option<u64>,
        message: Option<String>,
    },
    Done {
        job_id: String,
    },
    Cancelled {
        job_id: String,
    },
    Error {
        job_id: Option<String>,
        code: String,
        message: String,
        fatal: bool,
    },
    // ---- host -> engine ----
    Load {
        model_id: String,
        model_dir: String,
        params: Value,
    },
    Start {
        job_id: String,
        params: Value,
    },
    AudioIn {
        job_id: String,
        rate: u32,
        channels: u32,
        format: String,
        payload: Vec<u8>,
    },
    TextIn {
        job_id: String,
        lang: Option<String>,
        payload: Vec<u8>,
    },
    FileIn {
        job_id: String,
        path: String,
        mime: Option<String>,
    },
    End {
        job_id: String,
    },
    Cancel {
        job_id: String,
    },
    Shutdown,
}

impl Message {
    /// The wire header (the `type` field plus control fields; text/segments/lines are never here).
    pub fn header(&self) -> Value {
        let mut m = Map::new();
        let t = |obj: &mut Map<String, Value>, ty: &str| {
            obj.insert("type".into(), Value::String(ty.into()));
        };
        match self {
            Message::Hello {
                protocol,
                id,
                version,
            } => {
                t(&mut m, "hello");
                m.insert("protocol".into(), (*protocol).into());
                m.insert("id".into(), id.clone().into());
                m.insert("version".into(), version.clone().into());
            }
            Message::Ready {
                output_rate,
                sample_rate,
                model_id,
            } => {
                t(&mut m, "ready");
                if let Some(v) = output_rate {
                    m.insert("output_rate".into(), (*v).into());
                }
                if let Some(v) = sample_rate {
                    m.insert("sample_rate".into(), (*v).into());
                }
                if let Some(v) = model_id {
                    m.insert("model_id".into(), v.clone().into());
                }
            }
            Message::Partial { job_id, .. } => {
                t(&mut m, "partial");
                m.insert("job_id".into(), job_id.clone().into());
            }
            Message::AudioOut {
                job_id,
                rate,
                channels,
                format,
                ..
            } => {
                t(&mut m, "audio_out");
                m.insert("job_id".into(), job_id.clone().into());
                m.insert("rate".into(), (*rate).into());
                m.insert("channels".into(), (*channels).into());
                m.insert("format".into(), format.clone().into());
            }
            Message::Result {
                job_id,
                chunk,
                final_chunk,
                ..
            } => {
                t(&mut m, "result");
                m.insert("job_id".into(), job_id.clone().into());
                m.insert("chunk".into(), (*chunk).into());
                m.insert("final".into(), (*final_chunk).into());
            }
            Message::Progress {
                job_id,
                fraction,
                current_ms,
                total_ms,
                message,
            } => {
                t(&mut m, "progress");
                m.insert("job_id".into(), job_id.clone().into());
                m.insert("fraction".into(), (*fraction).into());
                if let Some(v) = current_ms {
                    m.insert("current_ms".into(), (*v).into());
                }
                if let Some(v) = total_ms {
                    m.insert("total_ms".into(), (*v).into());
                }
                if let Some(v) = message {
                    m.insert("message".into(), v.clone().into());
                }
            }
            Message::Done { job_id } => {
                t(&mut m, "done");
                m.insert("job_id".into(), job_id.clone().into());
            }
            Message::Cancelled { job_id } => {
                t(&mut m, "cancelled");
                m.insert("job_id".into(), job_id.clone().into());
            }
            Message::Error {
                job_id,
                code,
                message,
                fatal,
            } => {
                t(&mut m, "error");
                m.insert(
                    "job_id".into(),
                    match job_id {
                        Some(v) => v.clone().into(),
                        None => Value::Null,
                    },
                );
                m.insert("code".into(), code.clone().into());
                m.insert("message".into(), message.clone().into());
                m.insert("fatal".into(), (*fatal).into());
            }
            Message::Load {
                model_id,
                model_dir,
                params,
            } => {
                t(&mut m, "load");
                m.insert("model_id".into(), model_id.clone().into());
                m.insert("model_dir".into(), model_dir.clone().into());
                m.insert("params".into(), params.clone());
            }
            Message::Start { job_id, params } => {
                t(&mut m, "start");
                m.insert("job_id".into(), job_id.clone().into());
                m.insert("params".into(), params.clone());
            }
            Message::AudioIn {
                job_id,
                rate,
                channels,
                format,
                ..
            } => {
                t(&mut m, "audio_in");
                m.insert("job_id".into(), job_id.clone().into());
                m.insert("rate".into(), (*rate).into());
                m.insert("channels".into(), (*channels).into());
                m.insert("format".into(), format.clone().into());
            }
            Message::TextIn { job_id, lang, .. } => {
                t(&mut m, "text_in");
                m.insert("job_id".into(), job_id.clone().into());
                if let Some(v) = lang {
                    m.insert("lang".into(), v.clone().into());
                }
            }
            Message::FileIn { job_id, path, mime } => {
                t(&mut m, "file_in");
                m.insert("job_id".into(), job_id.clone().into());
                m.insert("path".into(), path.clone().into());
                if let Some(v) = mime {
                    m.insert("mime".into(), v.clone().into());
                }
            }
            Message::End { job_id } => {
                t(&mut m, "end");
                m.insert("job_id".into(), job_id.clone().into());
            }
            Message::Cancel { job_id } => {
                t(&mut m, "cancel");
                m.insert("job_id".into(), job_id.clone().into());
            }
            Message::Shutdown => {
                t(&mut m, "shutdown");
            }
        }
        Value::Object(m)
    }

    /// The wire payload bytes (`[]` when the message carries no payload).
    pub fn payload(&self) -> &[u8] {
        match self {
            Message::Partial { payload, .. }
            | Message::AudioOut { payload, .. }
            | Message::Result { payload, .. }
            | Message::AudioIn { payload, .. }
            | Message::TextIn { payload, .. } => payload,
            _ => &[],
        }
    }

    /// Decode a frame's header+payload into a typed message.
    pub fn from_wire(
        msg_type: &str,
        fields: &Map<String, Value>,
        payload: Vec<u8>,
    ) -> Result<Message, String> {
        let s = |k: &str| -> Result<String, String> {
            fields
                .get(k)
                .and_then(Value::as_str)
                .map(str::to_string)
                .ok_or_else(|| format!("missing string field `{k}`"))
        };
        let opt_s = |k: &str| -> Option<String> {
            fields.get(k).and_then(Value::as_str).map(str::to_string)
        };
        let u64f = |k: &str| -> Result<u64, String> {
            fields
                .get(k)
                .and_then(Value::as_u64)
                .ok_or_else(|| format!("missing integer field `{k}`"))
        };
        let msg = match msg_type {
            "hello" => Message::Hello {
                protocol: u64f("protocol")? as u32,
                id: s("id")?,
                version: s("version")?,
            },
            "ready" => Message::Ready {
                output_rate: fields
                    .get("output_rate")
                    .and_then(Value::as_u64)
                    .map(|v| v as u32),
                sample_rate: fields
                    .get("sample_rate")
                    .and_then(Value::as_u64)
                    .map(|v| v as u32),
                model_id: opt_s("model_id"),
            },
            "partial" => Message::Partial {
                job_id: s("job_id")?,
                payload,
            },
            "audio_out" => Message::AudioOut {
                job_id: s("job_id")?,
                rate: u64f("rate")? as u32,
                channels: u64f("channels")? as u32,
                format: s("format")?,
                payload,
            },
            "result" => Message::Result {
                job_id: s("job_id")?,
                chunk: fields.get("chunk").and_then(Value::as_u64).unwrap_or(0) as u32,
                final_chunk: fields.get("final").and_then(Value::as_bool).unwrap_or(true),
                payload,
            },
            "progress" => Message::Progress {
                job_id: s("job_id")?,
                fraction: fields
                    .get("fraction")
                    .and_then(Value::as_f64)
                    .unwrap_or(0.0) as f32,
                current_ms: fields.get("current_ms").and_then(Value::as_u64),
                total_ms: fields.get("total_ms").and_then(Value::as_u64),
                message: opt_s("message"),
            },
            "done" => Message::Done {
                job_id: s("job_id")?,
            },
            "cancelled" => Message::Cancelled {
                job_id: s("job_id")?,
            },
            "error" => Message::Error {
                job_id: opt_s("job_id"),
                code: s("code")?,
                message: fields
                    .get("message")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string(),
                fatal: fields
                    .get("fatal")
                    .and_then(Value::as_bool)
                    .unwrap_or(false),
            },
            "load" => Message::Load {
                model_id: s("model_id")?,
                model_dir: s("model_dir")?,
                params: fields
                    .get("params")
                    .cloned()
                    .unwrap_or(Value::Object(Map::new())),
            },
            "start" => Message::Start {
                job_id: s("job_id")?,
                params: fields
                    .get("params")
                    .cloned()
                    .unwrap_or(Value::Object(Map::new())),
            },
            "audio_in" => Message::AudioIn {
                job_id: s("job_id")?,
                rate: u64f("rate")? as u32,
                channels: u64f("channels")? as u32,
                format: s("format")?,
                payload,
            },
            "text_in" => Message::TextIn {
                job_id: s("job_id")?,
                lang: opt_s("lang"),
                payload,
            },
            "file_in" => Message::FileIn {
                job_id: s("job_id")?,
                path: s("path")?,
                mime: opt_s("mime"),
            },
            "end" => Message::End {
                job_id: s("job_id")?,
            },
            "cancel" => Message::Cancel {
                job_id: s("job_id")?,
            },
            "shutdown" => Message::Shutdown,
            other => return Err(format!("unknown message type `{other}`")),
        };
        Ok(msg)
    }
}

/// True when `t` is one of the Engine Protocol v1 message types.
pub fn is_known_type(t: &str) -> bool {
    matches!(
        t,
        "hello"
            | "ready"
            | "partial"
            | "audio_out"
            | "result"
            | "progress"
            | "done"
            | "cancelled"
            | "error"
            | "load"
            | "start"
            | "audio_in"
            | "text_in"
            | "file_in"
            | "end"
            | "cancel"
            | "shutdown"
    )
}

/// Convenience wrapper: a wire message is a header object + payload.
#[derive(Debug, Clone, PartialEq)]
pub struct WireMessage {
    pub header: Value,
    pub payload: Vec<u8>,
}

impl WireMessage {
    pub fn new(header: Value, payload: Vec<u8>) -> Self {
        Self { header, payload }
    }

    pub fn to_message(&self) -> Result<Message, String> {
        let obj = as_object(self.header.clone(), "message")?;
        let msg_type = obj
            .get("type")
            .and_then(Value::as_str)
            .ok_or_else(|| "missing string field `type`".to_string())?
            .to_string();
        let mut fields = obj;
        fields.remove("type");
        Message::from_wire(&msg_type, &fields, self.payload.clone())
    }

    pub fn from_message(m: &Message) -> Self {
        Self {
            header: m.header(),
            payload: m.payload().to_vec(),
        }
    }
}
