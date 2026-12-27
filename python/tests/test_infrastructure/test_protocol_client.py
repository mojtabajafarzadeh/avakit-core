import asyncio
import json
import struct

import pytest

from avakit.domain.protocol import MAX_HEADER_BYTES, MAX_PAYLOAD_BYTES
from avakit.infrastructure.protocol_client import (
    Frame,
    FrameError,
    encode_frame,
    read_frame,
)


async def _feed(data: bytes) -> asyncio.StreamReader:
    r = asyncio.StreamReader()
    r.feed_data(data)
    r.feed_eof()
    return r


def test_encode_decode_roundtrip():
    async def go():
        data = encode_frame({"type": "hello", "protocol": 1}, b"")
        r = await _feed(data)
        f = await read_frame(r)
        assert f == Frame(header={"type": "hello", "protocol": 1}, payload=b"")

    asyncio.run(go())


def test_hello_example_bytes_match_protocol_doc():
    # docs/protocol.md §2: header is 59 bytes, full frame 67 bytes.
    data = encode_frame({"type": "hello", "protocol": 1, "id": "echo", "version": "0.1.0"})
    assert len(data) == 67
    assert data[:8] == bytes([0x3B, 0, 0, 0, 0, 0, 0, 0])
    assert data[8:] == b'{"type":"hello","protocol":1,"id":"echo","version":"0.1.0"}'


def test_clean_eof_returns_none():
    async def go():
        r = await _feed(b"")
        assert await read_frame(r) is None

    asyncio.run(go())


def test_truncated_prefix_raises():
    async def go():
        r = await _feed(b"\x01\x02\x03")
        with pytest.raises(FrameError):
            await read_frame(r)

    asyncio.run(go())


def test_truncated_header_raises():
    async def go():
        r = await _feed(struct.pack("<II", 50, 0) + b'{"type":"x"')
        with pytest.raises(FrameError):
            await read_frame(r)

    asyncio.run(go())


def test_invalid_json_header_raises():
    async def go():
        h = b"{bad"
        r = await _feed(struct.pack("<II", len(h), 0) + h)
        with pytest.raises(FrameError):
            await read_frame(r)

    asyncio.run(go())


def test_header_missing_type_raises():
    async def go():
        h = b'{"a":1}'
        r = await _feed(struct.pack("<II", len(h), 0) + h)
        with pytest.raises(FrameError):
            await read_frame(r)

    asyncio.run(go())


def test_header_over_limit_rejected_on_read():
    async def go():
        r = await _feed(struct.pack("<II", MAX_HEADER_BYTES + 1, 0))
        with pytest.raises(FrameError):
            await read_frame(r)

    asyncio.run(go())


def test_payload_over_limit_rejected_on_read():
    async def go():
        r = await _feed(struct.pack("<II", 2, MAX_PAYLOAD_BYTES + 1) + b"{}")
        with pytest.raises(FrameError):
            await read_frame(r)

    asyncio.run(go())


def test_encode_rejects_over_limit():
    with pytest.raises(FrameError):
        encode_frame({"type": "x"}, b"\0" * (MAX_PAYLOAD_BYTES + 1))
    with pytest.raises(FrameError):
        encode_frame({"type": "x", "pad": "a" * MAX_HEADER_BYTES})


def test_payload_max_exact_accepted():
    data = encode_frame({"type": "audio_in"}, b"\0" * MAX_PAYLOAD_BYTES)
    assert len(data) == 8 + len(b'{"type":"audio_in"}') + MAX_PAYLOAD_BYTES


def test_utf8_text_payload():
    async def go():
        p = json.dumps({"text": "سلام دنیا"}, ensure_ascii=False).encode("utf-8")
        data = encode_frame({"type": "text_in", "job_id": "j"}, p)
        r = await _feed(data)
        f = await read_frame(r)
        assert json.loads(f.payload.decode("utf-8"))["text"] == "سلام دنیا"

    asyncio.run(go())
