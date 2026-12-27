//! Round-trip and framing tests for Engine Protocol v1.

use engine_protocol::frame::{Frame, read_frame, write_frame};
use engine_protocol::message::Message;

fn frame_of(m: &Message) -> Frame {
    let wire = m.header();
    Frame::from_header(&wire, m.payload().to_vec()).unwrap()
}

#[test]
fn hello_example_bytes() {
    // docs/protocol.md §2: hello echo frame is 67 bytes.
    let msg = Message::Hello {
        protocol: 1,
        id: "echo".into(),
        version: "0.1.0".into(),
    };
    let f = frame_of(&msg);
    let mut out = Vec::new();
    write_frame(&mut out, &f).unwrap();
    assert_eq!(out.len(), 67);
    assert_eq!(&out[0..4], &[0x3b, 0, 0, 0]); // header_len = 59
    assert_eq!(&out[4..8], &[0, 0, 0, 0]); // payload_len = 0
    let back = read_frame(&mut out.as_slice()).unwrap().unwrap();
    assert_eq!(back.msg_type, "hello");
    assert_eq!(back.payload.len(), 0);
}

#[test]
fn all_messages_roundtrip() {
    let msgs = vec![
        Message::Hello {
            protocol: 1,
            id: "echo".into(),
            version: "0.1.0".into(),
        },
        Message::Ready {
            output_rate: Some(24000),
            sample_rate: Some(16000),
            model_id: Some("m1".into()),
        },
        Message::Partial {
            job_id: "j1".into(),
            payload: r#"{"committed":"سلام ","provisional":"دنیا"}"#.as_bytes().to_vec(),
        },
        Message::AudioOut {
            job_id: "j1".into(),
            rate: 24000,
            channels: 1,
            format: "f32le".into(),
            payload: vec![1, 2, 3, 4],
        },
        Message::Result {
            job_id: "j1".into(),
            chunk: 2,
            final_chunk: false,
            payload: b"{\"text\":\"ok\"}".to_vec(),
        },
        Message::Progress {
            job_id: "j1".into(),
            fraction: 0.5,
            current_ms: Some(100),
            total_ms: Some(200),
            message: Some("language:fa".into()),
        },
        Message::Done {
            job_id: "j1".into(),
        },
        Message::Cancelled {
            job_id: "j1".into(),
        },
        Message::Error {
            job_id: Some("j1".into()),
            code: "invalid_input".into(),
            message: "bad".into(),
            fatal: false,
        },
        Message::Error {
            job_id: None,
            code: "protocol_error".into(),
            message: "bad".into(),
            fatal: true,
        },
        Message::Load {
            model_id: "en-fa".into(),
            model_dir: "/tmp/en-fa".into(),
            params: serde_json::json!({"threads": 4}),
        },
        Message::Start {
            job_id: "j1".into(),
            params: serde_json::json!({"language": "fa", "beam": 4}),
        },
        Message::AudioIn {
            job_id: "j1".into(),
            rate: 16000,
            channels: 1,
            format: "f32le".into(),
            payload: vec![0u8; 6400],
        },
        Message::TextIn {
            job_id: "j1".into(),
            lang: Some("fa".into()),
            payload: "{\"text\":\"سلام دنیا\"}".as_bytes().to_vec(),
        },
        Message::FileIn {
            job_id: "j1".into(),
            path: "/tmp/page.png".into(),
            mime: Some("image/png".into()),
        },
        Message::End {
            job_id: "j1".into(),
        },
        Message::Cancel {
            job_id: "j1".into(),
        },
        Message::Shutdown,
    ];
    let mut buf = Vec::new();
    for m in &msgs {
        write_frame(&mut buf, &frame_of(m)).unwrap();
    }
    let mut cur = buf.as_slice();
    for m in &msgs {
        let f = read_frame(&mut cur).unwrap().unwrap();
        let back = Message::from_wire(&f.msg_type, &f.fields, f.payload).unwrap();
        assert_eq!(&back, m);
    }
    assert!(cur.is_empty());
}

#[test]
fn header_carries_no_text() {
    let m = Message::TextIn {
        job_id: "j1".into(),
        lang: Some("fa".into()),
        payload: "{\"text\":\"سلام\"}".as_bytes().to_vec(),
    };
    let h = m.header();
    assert!(h.get("text").is_none());
    assert_eq!(m.payload(), "{\"text\":\"سلام\"}".as_bytes());
}

#[test]
fn fresh_buffer_eof_is_none() {
    let mut empty: &[u8] = &[];
    assert!(read_frame(&mut empty).unwrap().is_none());
}
