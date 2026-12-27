//! Limit tests: MAX_HEADER_BYTES = 65,536 and MAX_PAYLOAD_BYTES = 8,388,608.
use engine_protocol::frame::{
    Frame, FrameError, MAX_HEADER_BYTES, MAX_PAYLOAD_BYTES, read_frame, write_frame,
};

#[test]
fn constants_match_spec() {
    assert_eq!(MAX_HEADER_BYTES, 64 * 1024);
    assert_eq!(MAX_PAYLOAD_BYTES, 8 * 1024 * 1024);
}

#[test]
fn header_at_limit_is_accepted() {
    // Build a header JSON of exactly MAX_HEADER_BYTES bytes: {"type":"x","pad":"..."}
    let prefix = b"{\"type\":\"x\",\"pad\":\"";
    let suffix = b"\"}";
    let pad_len = MAX_HEADER_BYTES - prefix.len() - suffix.len();
    let mut header = Vec::new();
    header.extend_from_slice(prefix);
    header.extend(std::iter::repeat_n(b'a', pad_len));
    header.extend_from_slice(suffix);
    assert_eq!(header.len(), MAX_HEADER_BYTES);
    let mut buf = Vec::new();
    buf.extend_from_slice(&(header.len() as u32).to_le_bytes());
    buf.extend_from_slice(&0u32.to_le_bytes());
    buf.extend_from_slice(&header);
    let f = read_frame(&mut buf.as_slice()).unwrap().unwrap();
    assert_eq!(f.msg_type, "x");
}

#[test]
fn header_over_limit_is_rejected() {
    let mut buf = Vec::new();
    buf.extend_from_slice(&((MAX_HEADER_BYTES + 1) as u32).to_le_bytes());
    buf.extend_from_slice(&0u32.to_le_bytes());
    let err = read_frame(&mut buf.as_slice()).unwrap_err();
    assert!(matches!(err, FrameError::HeaderTooLarge(n) if n == MAX_HEADER_BYTES + 1));
}

#[test]
fn payload_at_limit_is_accepted() {
    let header = b"{\"type\":\"audio_in\"}";
    let mut buf = Vec::new();
    buf.extend_from_slice(&(header.len() as u32).to_le_bytes());
    buf.extend_from_slice(&(MAX_PAYLOAD_BYTES as u32).to_le_bytes());
    buf.extend_from_slice(header);
    // Don't allocate the full payload in the writer: append it in chunks.
    let chunk = vec![7u8; 1 << 20];
    let mut left = MAX_PAYLOAD_BYTES;
    while left > 0 {
        let n = left.min(chunk.len());
        buf.extend_from_slice(&chunk[..n]);
        left -= n;
    }
    let f = read_frame(&mut buf.as_slice()).unwrap().unwrap();
    assert_eq!(f.payload.len(), MAX_PAYLOAD_BYTES);
}

#[test]
fn payload_over_limit_is_rejected() {
    let mut buf = Vec::new();
    buf.extend_from_slice(&2u32.to_le_bytes());
    buf.extend_from_slice(&((MAX_PAYLOAD_BYTES + 1) as u32).to_le_bytes());
    let err = read_frame(&mut buf.as_slice()).unwrap_err();
    assert!(matches!(err, FrameError::PayloadTooLarge(n) if n == MAX_PAYLOAD_BYTES + 1));
}

#[test]
fn write_frame_enforces_limits() {
    let mut sink = Vec::new();
    let big = Frame {
        msg_type: "x".into(),
        fields: Default::default(),
        payload: vec![0u8; MAX_PAYLOAD_BYTES + 1],
    };
    let err = write_frame(&mut sink, &big).unwrap_err();
    assert!(matches!(err, FrameError::PayloadTooLarge(_)));
}

#[test]
fn result_over_64kb_fits_in_payload_not_header() {
    // docs/protocol.md §14 test 7: a result whose JSON is > 64KB must travel in payload while header stays small.
    let text = "سلام ".repeat(30_000); // ~180 KB UTF-8
    let payload = serde_json::json!({"text": text, "segments": []}).to_string();
    assert!(payload.len() > MAX_HEADER_BYTES);
    let msg = engine_protocol::Message::Result {
        job_id: "j".into(),
        chunk: 0,
        final_chunk: true,
        payload: payload.clone().into_bytes(),
    };
    let hdr = msg.header();
    let mut buf = Vec::new();
    write_frame(
        &mut buf,
        &Frame::from_header(&hdr, msg.payload().to_vec()).unwrap(),
    )
    .unwrap();
    let f = read_frame(&mut buf.as_slice()).unwrap().unwrap();
    assert!(serde_json::to_vec(&f.header()).unwrap().len() < 256);
    assert_eq!(String::from_utf8(f.payload).unwrap(), payload);
}
