"""Engine Protocol v1 framing over async stdio (docs/protocol.md §2).

Frame layout: u32 LE header_len | u32 LE payload_len | header JSON (UTF-8) | payload bytes.
"""
from __future__ import annotations

import asyncio
import json
import struct
from dataclasses import dataclass
from typing import Any

from ..domain.errors import ProtocolError
from ..domain.protocol import MAX_HEADER_BYTES, MAX_PAYLOAD_BYTES

_PREFIX = struct.Struct("<II")


@dataclass
class Frame:
    header: dict[str, Any]
    payload: bytes = b""

    @property
    def type(self) -> str:
        return str(self.header.get("type", ""))


class FrameError(ProtocolError):
    pass


def encode_frame(header: dict[str, Any], payload: bytes = b"") -> bytes:
    """Serialize one frame, enforcing the header/payload limits."""
    h = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(h) > MAX_HEADER_BYTES:
        raise FrameError(f"header too large: {len(h)} bytes > {MAX_HEADER_BYTES}")
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise FrameError(f"payload too large: {len(payload)} bytes > {MAX_PAYLOAD_BYTES}")
    return _PREFIX.pack(len(h), len(payload)) + h + payload


async def read_frame(reader: asyncio.StreamReader) -> Frame | None:
    """Read one frame. Returns None on a clean EOF at a frame boundary."""
    try:
        prefix = await reader.readexactly(8)
    except asyncio.IncompleteReadError as e:
        if not e.partial:
            return None
        raise FrameError(f"truncated frame prefix ({len(e.partial)} bytes)") from e
    header_len, payload_len = _PREFIX.unpack(prefix)
    if header_len > MAX_HEADER_BYTES:
        raise FrameError(f"header too large: {header_len} bytes > {MAX_HEADER_BYTES}")
    if payload_len > MAX_PAYLOAD_BYTES:
        raise FrameError(f"payload too large: {payload_len} bytes > {MAX_PAYLOAD_BYTES}")
    try:
        header_bytes = await reader.readexactly(header_len) if header_len else b""
        payload = await reader.readexactly(payload_len) if payload_len else b""
    except asyncio.IncompleteReadError as e:
        raise FrameError("connection closed before a complete frame was read") from e
    try:
        header = json.loads(header_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise FrameError(f"invalid header JSON: {e}") from e
    if not isinstance(header, dict) or not isinstance(header.get("type"), str):
        raise FrameError("header must be a JSON object with a string `type`")
    return Frame(header=header, payload=payload)


def text_payload(text: str) -> bytes:
    return json.dumps({"text": text}, ensure_ascii=False).encode("utf-8")


def f32le_payload(samples: list[float]) -> bytes:
    return struct.pack(f"<{len(samples)}f", *samples)
