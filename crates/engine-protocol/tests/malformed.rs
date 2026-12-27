//! Malformed input tests: bad header JSON, truncated frames, bad types, non-object headers.
use engine_protocol::frame::{FrameError, read_frame};

#[test]
fn invalid_json_header() {
    let mut buf = Vec::new();
    let header = b"{not json";
    buf.extend_from_slice(&(header.len() as u32).to_le_bytes());
    buf.extend_from_slice(&0u32.to_le_bytes());
    buf.extend_from_slice(header);
    let err = read_frame(&mut buf.as_slice()).unwrap_err();
    assert!(matches!(err, FrameError::InvalidHeader(_)), "{err:?}");
}

#[test]
fn header_missing_type() {
    let header = b"{\"protocol\":1}";
    let mut buf = Vec::new();
    buf.extend_from_slice(&(header.len() as u32).to_le_bytes());
    buf.extend_from_slice(&0u32.to_le_bytes());
    buf.extend_from_slice(header);
    let err = read_frame(&mut buf.as_slice()).unwrap_err();
    assert!(matches!(err, FrameError::InvalidHeader(_)), "{err:?}");
}

#[test]
fn header_not_object() {
    let header = b"[1,2,3]";
    let mut buf = Vec::new();
    buf.extend_from_slice(&(header.len() as u32).to_le_bytes());
    buf.extend_from_slice(&0u32.to_le_bytes());
    buf.extend_from_slice(header);
    let err = read_frame(&mut buf.as_slice()).unwrap_err();
    assert!(matches!(err, FrameError::InvalidHeader(_)), "{err:?}");
}

#[test]
fn truncated_header() {
    let mut buf = Vec::new();
    buf.extend_from_slice(&50u32.to_le_bytes());
    buf.extend_from_slice(&0u32.to_le_bytes());
    buf.extend_from_slice(b"{\"type\":\"hello\"");
    let err = read_frame(&mut buf.as_slice()).unwrap_err();
    assert!(matches!(err, FrameError::UnexpectedEof), "{err:?}");
}

#[test]
fn truncated_payload() {
    let header = b"{\"type\":\"audio_in\"}";
    let mut buf = Vec::new();
    buf.extend_from_slice(&(header.len() as u32).to_le_bytes());
    buf.extend_from_slice(&100u32.to_le_bytes());
    buf.extend_from_slice(header);
    buf.extend_from_slice(&[0u8; 10]);
    let err = read_frame(&mut buf.as_slice()).unwrap_err();
    assert!(matches!(err, FrameError::UnexpectedEof), "{err:?}");
}

#[test]
fn truncated_prefix() {
    let buf = vec![1u8, 2, 3];
    let err = read_frame(&mut buf.as_slice()).unwrap_err();
    assert!(matches!(err, FrameError::UnexpectedEof), "{err:?}");
}

#[test]
fn unknown_message_type_kept_by_frame() {
    let header = b"{\"type\":\"future_type\",\"x\":1}";
    let mut buf = Vec::new();
    buf.extend_from_slice(&(header.len() as u32).to_le_bytes());
    buf.extend_from_slice(&0u32.to_le_bytes());
    buf.extend_from_slice(header);
    let f = read_frame(&mut buf.as_slice()).unwrap().unwrap();
    assert_eq!(f.msg_type, "future_type");
    assert!(engine_protocol::Message::from_wire(&f.msg_type, &f.fields, f.payload).is_err());
}
