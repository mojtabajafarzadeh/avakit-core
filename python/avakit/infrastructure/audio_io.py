"""AudioIO: ffmpeg decode/resample and pypdfium2 PDF rendering (docs/architecture.md §4, §6.3, decision 008).

All audio processing is done by `ffmpeg` (subprocess); PDF pages are rendered by `pypdfium2`.
No inference library is imported here.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import struct
import subprocess
import sys
from array import array
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..domain.errors import DomainError, ErrorCode, ResourceExhaustedError
from . import paths

log = logging.getLogger("avakit.audio_io")

# Limits (mission §7 and docs/architecture.md)
MAX_AUDIO_SECONDS = 30 * 60          # hard cap on decoded audio
MAX_PDF_PAGES = 200                   # hard cap on PDF pages per job
PDF_RENDER_DPI = 200                  # docs/architecture.md §6.3: 200 DPI
MAX_PDF_PAGE_PIXELS = 40_000_000      # ~40 MP per rendered page (A4 @ 200 DPI is ~3.9 MP)

SUPPORTED_AUDIO_EXT = {"wav", "mp3", "ogg", "opus", "flac", "m4a", "aac", "webm"}
SUPPORTED_IMAGE_EXT = {"png", "jpg", "jpeg", "webp", "tiff", "tif"}


class FfmpegNotFoundError(DomainError):
    def __init__(self):
        super().__init__(
            ErrorCode.RUNTIME_ERROR,
            "ffmpeg not found; set AVAKIT_FFMPEG_BIN, install ffmpeg in PATH, or use the "
            "bundled avakit-core executable",
        )


class PdfiumNotFoundError(DomainError):
    def __init__(self):
        super().__init__(
            ErrorCode.RUNTIME_ERROR,
            "pypdfium2 is not installed; install it with: pip install pypdfium2",
        )


def _is_executable_file(path: Path) -> bool:
    return path.is_file() and (os.name == "nt" or os.access(path, os.X_OK))


def _resolve_ffmpeg_candidate(value: str) -> str | None:
    value = value.strip()
    if not value:
        return None
    path = Path(value).expanduser()
    if _is_executable_file(path):
        return str(path)
    return shutil.which(value)


def ffmpeg_bin(data_dir: Path | None = None) -> str | None:
    """Resolve ffmpeg: AVAKIT_FFMPEG_BIN, then <data_dir>/bin/ffmpeg, then PATH."""
    override = os.environ.get("AVAKIT_FFMPEG_BIN")
    if override:
        resolved = _resolve_ffmpeg_candidate(override)
        if resolved:
            return resolved
        log.warning("AVAKIT_FFMPEG_BIN does not point to an executable file: %s", override)
    root = Path(data_dir) if data_dir is not None else paths.data_root()
    extracted = root / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if _is_executable_file(extracted):
        return str(extracted)
    return shutil.which("ffmpeg")


def ffmpeg_available(data_dir: Path | None = None) -> bool:
    return ffmpeg_bin(data_dir) is not None


def ffmpeg_subprocess_kwargs(windows: bool | None = None) -> dict[str, Any]:
    """Extra Popen flags for spawning ffmpeg (hide the console window on Windows)."""
    if windows is None:
        windows = os.name == "nt"
    if windows:
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def wav_pcm16_chunks(samples: Sequence[float], rate: int, channels: int = 1) -> list[bytes]:
    """One 16-bit PCM WAV clip per call is not possible with a streaming header; returns
    the raw 16-bit PCM payload (little-endian) for `samples`."""
    clipped = [
        32767 if x >= 1.0 else (-32768 if x <= -1.0 else int(round(x * 32767)))
        for x in samples
    ]
    return [struct.pack(f"<{len(clipped)}h", *clipped)]


def wav_header(rate: int, channels: int = 1, bits: int = 16) -> bytes:
    """A streaming-compatible 44-byte RIFF/WAVE header with unknown (max) data size.

    Browsers (Chrome/Firefox) play PCM WAV streams with `0xFFFFFFFF` data size; final
    downloads use `encode_f32_to_wav` which writes exact sizes.
    """
    byte_rate = rate * channels * bits // 8
    block_align = channels * bits // 8
    data_size = 0xFFFFFFFF
    riff_size = 0xFFFFFFFF
    return (
        b"RIFF"
        + struct.pack("<I", riff_size)
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, channels, rate, byte_rate, block_align, bits)
        + b"data"
        + struct.pack("<I", data_size)
    )


def encode_f32_to_wav(samples: Sequence[float], rate: int, channels: int = 1) -> bytes:
    """Encode mono f32 samples as 16-bit PCM WAV bytes (stdlib `wave`)."""
    import io
    import wave

    if rate <= 0:
        raise DomainError(ErrorCode.INVALID_REQUEST, f"invalid sample rate: {rate}")
    buf = io.BytesIO()
    w = wave.open(buf, "wb")
    w.setnchannels(channels)
    w.setsampwidth(2)
    w.setframerate(rate)
    w.writeframes(wav_pcm16_chunks(samples, rate, channels)[0])
    w.close()
    return buf.getvalue()


async def decode_audio_to_f32(
    input_path: Path,
    target_rate: int,
    channels: int = 1,
    max_seconds: float = MAX_AUDIO_SECONDS,
    data_dir: Path | None = None,
) -> array:
    """Decode any ffmpeg-supported audio file to mono f32 samples at `target_rate`.

    Returns `array("f")` (4 bytes per sample) so a 30-minute file is ~115MB instead of the
    hundreds of MB a list of Python floats would take; callers only slice/iterate it.
    """
    if not Path(input_path).is_file():
        raise DomainError(ErrorCode.INVALID_INPUT, f"audio file not found: {input_path}")
    if not ffmpeg_available(data_dir):
        raise FfmpegNotFoundError()
    ffmpeg = ffmpeg_bin(data_dir)
    assert ffmpeg is not None
    if target_rate <= 0:
        raise DomainError(ErrorCode.INVALID_REQUEST, f"invalid target rate: {target_rate}")
    if channels != 1:
        raise DomainError(
            ErrorCode.INVALID_REQUEST, f"only mono (channels=1) is supported, got {channels}"
        )
    if Path(input_path).stat().st_size == 0:
        raise DomainError(ErrorCode.INVALID_INPUT, f"audio file is empty: {input_path}")
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
        "-i", str(input_path),
        "-vn", "-ac", "1", "-ar", str(target_rate), "-f", "f32le", "pipe:1",
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        **ffmpeg_subprocess_kwargs(),
    )
    assert proc.stdout is not None and proc.stderr is not None
    max_bytes = int(max_seconds * target_rate) * 4
    samples = array("f")
    leftover = b""
    total = 0
    try:
        while True:
            chunk = await proc.stdout.read(1 << 16)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                proc.kill()
                await proc.wait()
                raise ResourceExhaustedError(
                    f"audio is longer than the {int(max_seconds)} second limit"
                )
            data = leftover + chunk
            usable = (len(data) // 4) * 4
            if usable:
                samples.frombytes(data[:usable])
            leftover = data[usable:]
        stderr = await proc.stderr.read()
        await proc.wait()
    finally:
        if proc.returncode is None:
            proc.kill()
            try:
                await proc.wait()
            except Exception:  # noqa: BLE001
                pass
    if proc.returncode != 0:
        msg = stderr.decode("utf-8", "replace").strip().splitlines()
        raise DomainError(
            ErrorCode.INVALID_INPUT,
            f"ffmpeg could not decode audio: {msg[-1] if msg else 'unknown error'}",
        )
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples:
        raise DomainError(ErrorCode.INVALID_INPUT, "decoded audio is empty")
    return samples


def pdf_page_count(path: Path) -> int:
    if not Path(path).is_file():
        raise DomainError(ErrorCode.INVALID_INPUT, f"PDF file not found: {path}")
    try:
        import pypdfium2 as pdfium
    except ImportError as e:
        raise PdfiumNotFoundError() from e
    try:
        doc = pdfium.PdfDocument(str(path))
    except Exception as e:  # noqa: BLE001
        raise DomainError(ErrorCode.INVALID_INPUT, f"cannot open PDF (corrupt or not a PDF): {e}") from e
    try:
        return len(doc)
    finally:
        doc.close()


def render_pdf_pages(
    pdf_path: Path,
    out_dir: Path,
    artifact_id: str,
    dpi: int = PDF_RENDER_DPI,
    max_pages: int = MAX_PDF_PAGES,
) -> list[Path]:
    """Render PDF pages to PNG at `dpi` named `<artifact-id>-p001.png`, ... (docs/architecture.md §6.3)."""
    pdf_path = Path(pdf_path)
    if not pdf_path.is_file():
        raise DomainError(ErrorCode.INVALID_INPUT, f"PDF file not found: {pdf_path}")
    try:
        import pypdfium2 as pdfium
    except ImportError as e:
        raise PdfiumNotFoundError() from e
    try:
        doc = pdfium.PdfDocument(str(pdf_path))
    except Exception as e:  # noqa: BLE001
        raise DomainError(ErrorCode.INVALID_INPUT, f"cannot open PDF (corrupt or not a PDF): {e}") from e
    try:
        n = len(doc)
        if n == 0:
            raise DomainError(ErrorCode.INVALID_INPUT, "PDF has no pages")
        if n > max_pages:
            raise ResourceExhaustedError(
                f"PDF has {n} pages; the limit is {max_pages} pages per job"
            )
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        scale = dpi / 72.0
        outputs: list[Path] = []
        for i in range(n):
            page = doc[i]
            try:
                w = int(page.get_width() * scale)
                h = int(page.get_height() * scale)
                if w * h > MAX_PDF_PAGE_PIXELS:
                    raise ResourceExhaustedError(
                        f"PDF page {i + 1} renders to {w}x{h}; the limit is {MAX_PDF_PAGE_PIXELS} pixels"
                    )
                bitmap = page.render(scale=scale)
                try:
                    pil = bitmap.to_pil()
                except ImportError as e:
                    # pypdfium2's to_pil() needs Pillow; without it every PDF job failed with
                    # an opaque "internal error".
                    raise DomainError(
                        ErrorCode.RUNTIME_ERROR,
                        "Pillow is not installed (needed to save rendered PDF pages); "
                        "install it with: pip install Pillow",
                    ) from e
                out = out_dir / f"{artifact_id}-p{i + 1:03d}.png"
                pil.save(out, format="PNG")
                outputs.append(out)
            finally:
                page.close()
        return outputs
    finally:
        doc.close()
