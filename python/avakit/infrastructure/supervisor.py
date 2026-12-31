"""ProcessSupervisor: spawn/kill/restart engine sidecars (docs/architecture.md §۷).

Lifecycle of one engine process:
- spawn with start_new_session=True (own process group), stdin/stdout pipes, stderr to log file;
- wait for `hello` (timeout HELLO_TIMEOUT_S), validate protocol/id/version against manifest;
- `load` -> `ready` (timeout LOAD_TIMEOUT_S);
- one active job at a time: start -> inputs -> end -> result*/terminal;
- cancel: send `cancel`, wait up to CANCEL_TIMEOUT_S for terminal, else kill+restart and error timeout;
- shutdown: send `shutdown`, wait SHUTDOWN_TIMEOUT_S, else kill; kill with os.killpg;
- crash: one automatic restart, then error;
- any abnormal job end (`EngineCrashedError` or a host-side protocol/domain error) discards the
  engine process so the next job starts from a fresh process and stream position.
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..domain.engine import EngineDescriptor
from ..domain.errors import (
    DomainError,
    EngineCrashedError,
    EngineStartFailedError,
    ErrorCode,
)
from ..domain.protocol import (
    CANCEL_TIMEOUT_S,
    HELLO_TIMEOUT_S,
    LOAD_TIMEOUT_S,
    MAX_PAYLOAD_BYTES,
    PROTOCOL_VERSION,
    SEND_TIMEOUT_S,
    SHUTDOWN_TIMEOUT_S,
)
from .protocol_client import Frame, FrameError, encode_frame, read_frame, text_payload

log = logging.getLogger("avakit.supervisor")

# Audio frames sent to an engine are <= 100 ms (docs/protocol.md §3.1) so a single
# `audio_in` payload can never approach MAX_PAYLOAD_BYTES.
AUDIO_IN_FRAME_SECONDS = 0.1
# `text_in` payloads are split on UTF-8 character boundaries below the 8MB frame limit
# (docs/protocol.md §3.5); leave room for the header and the JSON envelope.
MAX_TEXT_PAYLOAD_BYTES = MAX_PAYLOAD_BYTES - 4096


def text_payload_chunks(text: str) -> list[bytes]:
    """Split `text` into `text_in` payloads each <= MAX_TEXT_PAYLOAD_BYTES (docs/protocol.md §3.5)."""
    whole = text_payload(text)
    if len(whole) <= MAX_TEXT_PAYLOAD_BYTES:
        return [whole]
    budget = MAX_TEXT_PAYLOAD_BYTES - len(text_payload(""))
    chunks: list[bytes] = []
    piece: list[str] = []
    size = 0
    for ch in text:
        # JSON-escaped UTF-8 size of this character (worst case for the chunk budget).
        code = ord(ch)
        if ch == '"' or ch == "\\":
            esc = 2
        elif code < 0x20:
            esc = 2 if ch in "\b\f\n\r\t" else 6
        else:
            esc = len(ch.encode("utf-8"))
        if piece and size + esc > budget:
            chunks.append(text_payload("".join(piece)))
            piece = []
            size = 0
        piece.append(ch)
        size += esc
    if piece:
        chunks.append(text_payload("".join(piece)))
    return chunks


def resolve_engine_executable(
    engine_dir: Path, exec_name: str, *, windows: bool | None = None
) -> Path:
    """Path of an engine executable, resolving the `.exe` suffix on Windows."""
    if windows is None:
        windows = os.name == "nt"
    engine_dir = Path(engine_dir)
    if windows and not exec_name.lower().endswith(".exe"):
        candidate = engine_dir / f"{exec_name}.exe"
        if candidate.is_file():
            return candidate
    return engine_dir / exec_name


def _spawn_options(windows: bool | None = None) -> dict[str, Any]:
    """Process-creation options: own process group on POSIX, hidden console on Windows."""
    if windows is None:
        windows = os.name == "nt"
    if windows:
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {"start_new_session": True}


def _kill_process(proc: Any, windows: bool | None = None) -> None:
    """Kill a sidecar process (and on POSIX its whole process group)."""
    if windows is None:
        windows = os.name == "nt"
    if windows:
        try:
            proc.kill()
        except (ProcessLookupError, OSError):
            pass
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            proc.kill()
        except (ProcessLookupError, OSError):
            pass


@dataclass
class EngineProcess:
    descriptor: EngineDescriptor
    proc: asyncio.subprocess.Process
    reader: asyncio.StreamReader
    stderr_task: asyncio.Task | None = None
    log_file: Any = None
    legacy: bool = False
    restarts: int = 0
    model_id: str | None = None
    model_dir: str | None = None
    load_params: dict[str, Any] = field(default_factory=dict)
    closed: bool = False
    last_used: float = 0.0
    busy: bool = False
    log_offset: int = 0


class Supervisor:
    def __init__(
        self,
        log_dir: Path,
        hello_timeout: float = HELLO_TIMEOUT_S,
        load_timeout: float = LOAD_TIMEOUT_S,
        cancel_timeout: float = CANCEL_TIMEOUT_S,
        shutdown_timeout: float = SHUTDOWN_TIMEOUT_S,
        send_timeout: float = SEND_TIMEOUT_S,
    ):
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.hello_timeout = hello_timeout
        self.load_timeout = load_timeout
        self.cancel_timeout = cancel_timeout
        self.shutdown_timeout = shutdown_timeout
        self.send_timeout = send_timeout
        self._processes: dict[str, EngineProcess] = {}
        # One job (load + protocol exchange) at a time per engine process: a sidecar has a
        # single stdin/stdout pipe and Engine Protocol v1 is strictly request/response per job.
        # Concurrent jobs for the same engine wait here instead of interleaving frames.
        self._engine_locks: dict[str, asyncio.Lock] = {}

    def engine_lock(self, engine_id: str) -> asyncio.Lock:
        lock = self._engine_locks.get(engine_id)
        if lock is None:
            lock = asyncio.Lock()
            self._engine_locks[engine_id] = lock
        return lock

    # ---- process management ----
    async def spawn(self, descriptor: EngineDescriptor) -> EngineProcess:
        # Resolve to an absolute path: the child runs with cwd=engine_dir.
        exec_path = resolve_engine_executable(
            descriptor.engine_dir, descriptor.manifest.exec
        ).resolve()
        if not exec_path.is_file():
            raise EngineStartFailedError(descriptor.id, f"executable not found: {exec_path}")
        if os.name != "nt" and not os.access(exec_path, os.X_OK):
            raise EngineStartFailedError(descriptor.id, f"executable not executable: {exec_path}")
        log_path = self.log_dir / f"engine-{descriptor.id}.log"
        try:
            log_offset = log_path.stat().st_size
        except OSError:
            log_offset = 0
        log_file = open(log_path, "ab")
        try:
            proc = await asyncio.create_subprocess_exec(
                str(exec_path),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=log_file,
                cwd=str(descriptor.engine_dir),
                env=_engine_env(),
                **_spawn_options(),
            )
        except OSError as e:
            log_file.close()
            raise EngineStartFailedError(descriptor.id, str(e)) from e
        assert proc.stdout is not None
        ep = EngineProcess(
            descriptor=descriptor, proc=proc, reader=proc.stdout, log_file=log_file, log_offset=log_offset
        )
        self._processes[descriptor.id] = ep
        return ep

    def _kill_group(self, ep: EngineProcess) -> None:
        # `ep.closed` is set before `_close` calls this, so it must not be checked here.
        if ep.proc.returncode is not None:
            return
        _kill_process(ep.proc)

    async def _close(self, ep: EngineProcess) -> None:
        if ep.closed:
            return
        ep.closed = True
        if ep.proc.returncode is None:
            self._kill_group(ep)
            try:
                await asyncio.wait_for(ep.proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass
        # Close the stdin pipe transport so it does not warn ("unclosed transport") when the
        # event loop ends; stdout is owned by the reader and closed by the transport itself.
        try:
            if ep.proc.stdin is not None and not ep.proc.stdin.is_closing():
                ep.proc.stdin.close()
        except OSError:
            pass
        if ep.log_file is not None:
            try:
                ep.log_file.close()
            except OSError:
                pass
        self._processes.pop(ep.descriptor.id, None)

    async def shutdown(self, engine_id: str) -> None:
        async with self.engine_lock(engine_id):
            await self._shutdown_unlocked(engine_id)

    async def _shutdown_unlocked(self, engine_id: str) -> None:
        ep = self._processes.get(engine_id)
        if ep is None:
            return
        if not ep.closed and ep.proc.returncode is None:
            try:
                await self.send(ep, {"type": "shutdown"}, timeout=1.0)
            except (DomainError, OSError):
                pass
            try:
                await asyncio.wait_for(ep.proc.wait(), timeout=self.shutdown_timeout)
            except asyncio.TimeoutError:
                self._kill_group(ep)
                try:
                    await asyncio.wait_for(ep.proc.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    pass
        await self._close(ep)

    async def shutdown_all(self) -> None:
        for engine_id in list(self._processes):
            await self.shutdown(engine_id)

    async def force_shutdown_all(self) -> None:
        """Kill every engine process without waiting on `engine_lock`.

        Used at server shutdown: a job that is still holding an engine lock must not keep the
        process from exiting. Safe to call after `shutdown_all` to clean up leftovers.
        """
        for ep in list(self._processes.values()):
            try:
                await self._close(ep)
            except Exception:  # noqa: BLE001
                log.exception("force shutdown of engine %s failed", ep.descriptor.id)

    async def kill(self, engine_id: str) -> None:
        async with self.engine_lock(engine_id):
            ep = self._processes.get(engine_id)
            if ep is not None:
                await self._close(ep)

    # ---- protocol I/O ----
    async def send(
        self,
        ep: EngineProcess,
        header: dict[str, Any],
        payload: bytes = b"",
        timeout: float | None = None,
    ) -> None:
        assert ep.proc.stdin is not None
        try:
            ep.proc.stdin.write(encode_frame(header, payload))
            await asyncio.wait_for(
                ep.proc.stdin.drain(),
                timeout=self.send_timeout if timeout is None else timeout,
            )
        except FrameError:
            raise
        except asyncio.TimeoutError as e:
            raise DomainError(
                ErrorCode.TIMEOUT, f"engine `{ep.descriptor.id}` is not reading input (send timed out)"
            ) from e
        except (BrokenPipeError, ConnectionResetError) as e:
            raise EngineCrashedError(ep.descriptor.id, f"write failed: {e}") from e

    async def recv(self, ep: EngineProcess, timeout: float | None = None) -> Frame:
        if timeout is not None and timeout <= 0:
            raise DomainError(ErrorCode.TIMEOUT, "timed out waiting for engine message")
        try:
            coro = read_frame(ep.reader)
            frame = (
                await asyncio.wait_for(coro, timeout=timeout)
                if timeout is not None
                else await coro
            )
        except asyncio.TimeoutError as e:
            raise DomainError(ErrorCode.TIMEOUT, "timed out waiting for engine message") from e
        except FrameError as e:
            raise DomainError(ErrorCode.PROTOCOL_ERROR, str(e)) from e
        if frame is None:
            rc = ep.proc.returncode
            raise EngineCrashedError(ep.descriptor.id, f"stdout closed (returncode={rc})")
        return frame

    def _new_log_tail(self, ep: EngineProcess, max_chars: int = 600) -> str:
        """Last non-empty line the engine wrote to its stderr log since it was spawned."""
        log_path = self.log_dir / f"engine-{ep.descriptor.id}.log"
        try:
            with open(log_path, "rb") as f:
                f.seek(ep.log_offset)
                data = f.read().decode("utf-8", errors="replace")
        except OSError:
            return ""
        lines = [ln.strip() for ln in data.splitlines() if ln.strip()]
        if not lines:
            return ""
        tail = lines[-1]
        return tail if len(tail) <= max_chars else tail[:max_chars] + "..."

    async def start_engine(self, descriptor: EngineDescriptor) -> EngineProcess:
        """Spawn and complete the hello handshake."""
        existing = self._processes.get(descriptor.id)
        if existing is not None:
            if existing.proc.returncode is None and not existing.closed:
                return existing
            await self._close(existing)
        ep = await self.spawn(descriptor)
        try:
            frame = await self.recv(ep, timeout=self.hello_timeout)
        except (DomainError, asyncio.TimeoutError) as e:
            returncode = ep.proc.returncode
            await self._close(ep)
            reason = f"no hello: {e}"
            if isinstance(e, EngineCrashedError) and returncode is not None:
                reason = f"engine exited with code {returncode} before hello"
            tail = self._new_log_tail(ep)
            if tail:
                reason = f"{reason}: {tail}"
            raise EngineStartFailedError(descriptor.id, reason) from e
        if frame.type != "hello":
            await self._close(ep)
            raise EngineStartFailedError(
                descriptor.id, f"first message was `{frame.type}`, expected `hello`"
            )
        h = frame.header
        if h.get("protocol") != PROTOCOL_VERSION:
            await self._close(ep)
            raise DomainError(
                ErrorCode.PROTOCOL_MISMATCH,
                f"engine protocol {h.get('protocol')} != host protocol {PROTOCOL_VERSION}",
            )
        if h.get("id") != descriptor.id or h.get("version") != descriptor.manifest.version:
            await self._close(ep)
            raise DomainError(
                ErrorCode.PROTOCOL_MISMATCH,
                f"hello id/version {h.get('id')}/{h.get('version')} != manifest "
                f"{descriptor.id}/{descriptor.manifest.version}",
            )
        return ep

    async def load(
        self, descriptor: EngineDescriptor, model_id: str, model_dir: str, params: dict | None = None
    ) -> EngineProcess:
        """Ensure the engine is running and loaded with `model_id` (+ `model_dir`/`params`).

        The same process is reused only when model, model dir and load params all match;
        otherwise a new `load` is sent (engines accept a reload while Loaded).
        """
        async with self.engine_lock(descriptor.id):
            return await self._load_unlocked(descriptor, model_id, model_dir, params)

    async def _load_unlocked(
        self, descriptor: EngineDescriptor, model_id: str, model_dir: str, params: dict | None = None
    ) -> EngineProcess:
        ep = await self.start_engine(descriptor)
        load_params = dict(params or {})
        if (
            ep.model_id == model_id
            and ep.model_dir == model_dir
            and ep.load_params == load_params
        ):
            ep.last_used = time.monotonic()
            return ep
        ep.busy = True
        try:
            return await self._load_on(ep, model_id, model_dir, load_params)
        except EngineCrashedError:
            await self._recover_after_crash(ep)
            raise
        finally:
            ep.busy = False
            ep.last_used = time.monotonic()

    async def _load_on(
        self, ep: EngineProcess, model_id: str, model_dir: str, load_params: dict[str, Any]
    ) -> EngineProcess:
        await self.send(
            ep,
            {
                "type": "load",
                "model_id": model_id,
                "model_dir": model_dir,
                "params": load_params,
            },
        )
        deadline = time.monotonic() + self.load_timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                await self._close(ep)
                raise DomainError(ErrorCode.TIMEOUT, f"load of `{model_id}` timed out")
            frame = await self.recv(ep, timeout=remaining)
            if frame.type == "ready":
                ep.model_id = model_id
                ep.model_dir = model_dir
                ep.load_params = load_params
                ep.last_used = time.monotonic()
                return ep
            if frame.type == "error":
                h = frame.header
                # The engine did not switch to the requested model; forget what the host
                # believed was loaded so the next job sends `load` again.
                ep.model_id = None
                ep.model_dir = None
                ep.load_params = {}
                raise DomainError(
                    h.get("code", "model_load_failed"),
                    h.get("message", "model load failed"),
                )
            log.warning("unexpected message during load: %s", frame.header)

    # ---- job execution ----
    async def run_job(
        self,
        ep: EngineProcess,
        job_id: str,
        params: dict[str, Any],
        inputs: list[dict[str, Any]],
        on_message: Callable[[Frame], Any] | None = None,
        on_audio_out: Callable[[list[float], int], None] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> dict[str, Any]:
        async with self.engine_lock(ep.descriptor.id):
            return await self._run_job_locked(
                ep, job_id, params, inputs, on_message, on_audio_out, cancel_event
            )

    async def load_and_run_job(
        self,
        descriptor: EngineDescriptor,
        model_id: str,
        model_dir: str,
        params: dict[str, Any],
        job_id: str,
        inputs: list[dict[str, Any]],
        on_message: Callable[[Frame], Any] | None = None,
        on_audio_out: Callable[[list[float], int], None] | None = None,
        cancel_event: asyncio.Event | None = None,
        load_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Load (if needed) and run one job while holding the engine lock, so no other job can
        interleave frames or reload the model between the load and the job.

        `load_params` (when given) are the manifest params marked `load: true` that the engine
        reads in `load`; the full `params` are still sent to `start`. Without it, `params`
        are used for both (backward-compatible callers).
        """
        async with self.engine_lock(descriptor.id):
            ep = await self._load_unlocked(
                descriptor,
                model_id,
                model_dir,
                params if load_params is None else load_params,
            )
            return await self._run_job_locked(
                ep, job_id, params, inputs, on_message, on_audio_out, cancel_event
            )

    async def _run_job_locked(
        self,
        ep: EngineProcess,
        job_id: str,
        params: dict[str, Any],
        inputs: list[dict[str, Any]],
        on_message: Callable[[Frame], Any] | None = None,
        on_audio_out: Callable[[list[float], int], None] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> dict[str, Any]:
        ep.busy = True
        try:
            return await self._run_job(
                ep, job_id, params, inputs, on_message, on_audio_out, cancel_event
            )
        except EngineCrashedError:
            await self._recover_after_crash(ep)
            raise
        except DomainError:
            # Host-side protocol error mid-job leaves leftover frames/partial state in the pipe;
            # discard the process so the next job starts clean instead of reading stale frames.
            await self._close(ep)
            raise
        finally:
            ep.busy = False
            ep.last_used = time.monotonic()

    async def _recover_after_crash(self, ep: EngineProcess) -> None:
        """One automatic restart after an engine crash (docs/architecture.md §7).

        The crashed process is closed (process group killed) and a fresh process is spawned and
        handshaken. If the restart itself fails, the failure is logged and the engine is left
        stopped; the next request tries to start it again. The crashed job still ends with
        `engine_crashed`.
        """
        descriptor = ep.descriptor
        await self._close(ep)
        try:
            await self.start_engine(descriptor)
            log.info("engine %s restarted automatically after crash", descriptor.id)
        except DomainError as e:
            log.warning(
                "engine %s could not be restarted after crash: %s (%s)",
                descriptor.id,
                e.message,
                e.details or "",
            )

    async def _run_job(
        self,
        ep: EngineProcess,
        job_id: str,
        params: dict[str, Any],
        inputs: list[dict[str, Any]],
        on_message: Callable[[Frame], Any] | None = None,
        on_audio_out: Callable[[list[float], int], None] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> dict[str, Any]:
        """Run one job synchronously on an engine process.

        `inputs` is an ordered list of input actions:
          {"type": "audio", "samples": [f32], "rate": 16000, "channels": 1}
          {"type": "text", "text": "...", "lang": "fa"}
          {"type": "file", "path": "...", "mime": "image/png"}

        Returns a dict: {"status": "done"|"cancelled"|"error", "result": dict|None,
        "error_code": str|None, "error_message": str|None, "partial": str, "chunks": [bytes]}
        Raises DomainError on protocol-level failure (bad frame, engine crash, ...).
        """
        import json as _json
        import struct as _struct

        await self.send(ep, {"type": "start", "job_id": job_id, "params": params or {}})
        committed = ""
        provisional = ""
        chunks: list[bytes] = []
        acc_text: list[str] = []
        acc_lists: dict[str, list[Any]] = {}
        final_result: dict[str, Any] | None = None
        expected_chunk = 0
        terminal: dict[str, Any] | None = None
        cancel_sent = False
        cancel_deadline: float | None = None

        # Set when a live-input job hits the send timeout (docs/protocol.md §5.1: the job ends
        # with error `audio_overflow` instead of silently dropping audio).
        overflow = asyncio.Event()
        live_stats = {"chunks": 0, "bytes": 0, "dropped_bytes": 0}

        async def _send_live(ep_ref: EngineProcess, header: dict[str, Any], chunk: bytes) -> bool:
            """Send one live audio frame with SEND_TIMEOUT backpressure. Returns False to stop.

            A timed-out `send` leaves the frame in the StreamWriter buffer, so it is never
            retried (re-sending would duplicate audio); the timeout sets `overflow` directly.
            """
            if cancel_event is not None and cancel_event.is_set():
                return False
            try:
                await self.send(ep_ref, header, chunk, timeout=self.send_timeout)
            except EngineCrashedError:
                raise
            except DomainError as e:
                if e.code != ErrorCode.TIMEOUT:
                    raise
                overflow.set()
                return False
            live_stats["chunks"] += 1
            live_stats["bytes"] += len(chunk)
            return True

        async def send_inputs() -> None:
            for item in inputs:
                if cancel_event is not None and cancel_event.is_set():
                    return
                t = item.get("type")
                if t == "live":
                    # Stream audio from an asyncio.Queue fed by the WebSocket mic endpoint.
                    # Queue items: bytes of f32le mono PCM, or None to finish.
                    q = item["queue"]
                    rate = int(item.get("rate", 16000))
                    header = {
                        "type": "audio_in",
                        "job_id": job_id,
                        "rate": rate,
                        "channels": 1,
                        "format": "f32le",
                    }
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            return
                        if overflow.is_set():
                            return
                        chunk = await q.get()
                        if chunk is None:
                            break
                        if not chunk:
                            continue
                        ok = await _send_live(ep, header, chunk)
                        if not ok:
                            return
                elif t == "audio":
                    samples = item.get("samples") or []
                    rate = int(item.get("rate", 16000))
                    header = {
                        "type": "audio_in",
                        "job_id": job_id,
                        "rate": rate,
                        "channels": int(item.get("channels", 1)),
                        "format": "f32le",
                    }
                    # docs/protocol.md §3.1: send audio in <= 100 ms frames so a frame can
                    # never approach MAX_PAYLOAD_BYTES (a single whole-file frame > 8MB used to
                    # make encode_frame raise and left the job hanging forever).
                    chunk_samples = max(1, int(rate * AUDIO_IN_FRAME_SECONDS))
                    for start in range(0, len(samples), chunk_samples):
                        part = samples[start : start + chunk_samples]
                        payload = _struct.pack(f"<{len(part)}f", *part)
                        await self.send(ep, header, payload)
                elif t == "text":
                    header = {"type": "text_in", "job_id": job_id}
                    if item.get("lang"):
                        header["lang"] = item["lang"]
                    # docs/protocol.md §3.5: texts larger than the frame limit are split on
                    # UTF-8 character boundaries; the engine concatenates them in order.
                    for payload in text_payload_chunks(str(item.get("text", ""))):
                        await self.send(ep, header, payload)
                elif t == "file":
                    await self.send(
                        ep,
                        {
                            "type": "file_in",
                            "job_id": job_id,
                            "path": item["path"],
                            "mime": item.get("mime"),
                        },
                    )
                else:
                    raise DomainError(ErrorCode.INVALID_INPUT, f"unknown input type {t!r}")
            await self.send(ep, {"type": "end", "job_id": job_id})

        input_task = asyncio.create_task(send_inputs())
        # Transport the input task's completion (and failure) to the read loop: an exception
        # that is never awaited would leave the job hanging forever while the engine is still
        # waiting for `end`, and a clean completion (e.g. after `audio_overflow`) must be able
        # to wake the loop too.
        input_done: asyncio.Future[BaseException | None] = asyncio.get_running_loop().create_future()

        def _on_input_done(task: asyncio.Task) -> None:
            if input_done.done():
                return
            if task.cancelled():
                input_done.set_result(None)
                return
            input_done.set_result(task.exception())

        input_task.add_done_callback(_on_input_done)
        recv_task: asyncio.Task[Frame] | None = None
        try:
            while terminal is None:
                input_exc = input_done.result() if input_done.done() else None
                if input_exc is not None:
                    # The inputs could not be delivered (frame too large, broken pipe, ...):
                    # close the job instead of waiting on an engine that will never finish.
                    # The engine is mid-job with missing inputs and cannot be reused as-is.
                    await self._close(ep)
                    if isinstance(input_exc, DomainError):
                        raise input_exc
                    raise DomainError(
                        ErrorCode.PROTOCOL_ERROR, f"could not send inputs: {input_exc}"
                    )
                # Arm the cancel deadline BEFORE computing the wait timeout, so the 5 s cancel
                # deadline also bounds the very first wait after `cancel` is sent.
                if overflow.is_set() and not cancel_sent:
                    cancel_sent = True
                    cancel_deadline = time.monotonic() + self.cancel_timeout
                    try:
                        await self.send(ep, {"type": "cancel", "job_id": job_id})
                    except DomainError:
                        pass
                if cancel_event is not None and cancel_event.is_set() and not cancel_sent:
                    cancel_sent = True
                    cancel_deadline = time.monotonic() + self.cancel_timeout
                    await self.send(ep, {"type": "cancel", "job_id": job_id})
                timeout: float | None = None
                if cancel_deadline is not None:
                    timeout = max(0.0, cancel_deadline - time.monotonic())
                    if timeout <= 0.0:
                        if overflow.is_set():
                            # The engine ignored cancel while we were overflowing: its read is
                            # still pending, so close the process before dropping the job (the
                            # next job gets a fresh engine instead of a busy one).
                            await self._close(ep)
                            terminal = {
                                "status": "error",
                                "error_code": ErrorCode.AUDIO_OVERFLOW.value,
                                "error_message": "audio input could not be delivered in time (engine is slower than real time)",
                                "fatal": True,
                            }
                            break
                        raise DomainError(
                            ErrorCode.TIMEOUT,
                            f"engine did not confirm cancel of `{job_id}` in time",
                        )
                # One persistent read per engine response: a pending read is never cancelled
                # (cancelling mid-frame would desync the stream), it is only timed out.
                if recv_task is None:
                    recv_task = asyncio.create_task(self.recv(ep, timeout=None))
                waiters: set[asyncio.Future[Any]] = {recv_task}
                if not input_done.done():
                    waiters.add(input_done)
                cancel_wait: asyncio.Task[bool] | None = None
                if cancel_event is not None and not cancel_sent:
                    # Waking on cancel matters when the engine is silent: otherwise the loop
                    # would only notice the cancel after the engine sends its next frame.
                    cancel_wait = asyncio.create_task(cancel_event.wait())
                    waiters.add(cancel_wait)
                try:
                    done, _pending = await asyncio.wait(
                        waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    if cancel_wait is not None and not cancel_wait.done():
                        cancel_wait.cancel()
                        try:
                            await cancel_wait
                        except (asyncio.CancelledError, Exception):
                            pass
                if not done:
                    # Timed out waiting for the engine while a cancel deadline was armed.
                    if overflow.is_set():
                        # Same as above: a persistent read is still pending on an engine that
                        # ignored cancel, so close it rather than leaving it busy.
                        await self._close(ep)
                        terminal = {
                            "status": "error",
                            "error_code": ErrorCode.AUDIO_OVERFLOW.value,
                            "error_message": "audio input could not be delivered in time (engine is slower than real time)",
                            "fatal": True,
                        }
                        break
                    raise DomainError(
                        ErrorCode.TIMEOUT,
                        f"engine did not confirm cancel of `{job_id}` in time",
                    )
                if (
                    input_done.done()
                    and input_done.result() is not None
                    and not recv_task.done()
                ):
                    # Input delivery failed while we were waiting for the engine: stop
                    # waiting, drop the engine and surface the real error.
                    await self._close(ep)
                    recv_task.cancel()
                    try:
                        await recv_task
                    except (asyncio.CancelledError, Exception):
                        pass
                    recv_task = None
                    exc = input_done.result()
                    if isinstance(exc, DomainError):
                        raise exc
                    raise DomainError(
                        ErrorCode.PROTOCOL_ERROR, f"could not send inputs: {exc}"
                    )
                if not recv_task.done():
                    # Woken by a cancel request or by the input task finishing (e.g. overflow):
                    # loop to send cancel / arm the deadline / re-check the state.
                    continue
                frame_task = recv_task
                recv_task = None
                frame = frame_task.result()
                if on_message is not None:
                    res = on_message(frame)
                    if asyncio.iscoroutine(res):
                        await res
                t = frame.type
                if t == "partial":
                    try:
                        d = _json.loads(frame.payload.decode("utf-8"))
                    except (UnicodeDecodeError, _json.JSONDecodeError) as e:
                        raise DomainError(
                            ErrorCode.PROTOCOL_ERROR, f"invalid partial payload: {e}"
                        ) from e
                    committed += str(d.get("committed", ""))
                    provisional = str(d.get("provisional", ""))
                    continue
                if t == "audio_out":
                    if frame.header.get("format") != "f32le":
                        raise DomainError(
                            ErrorCode.PROTOCOL_ERROR, "audio_out format must be f32le"
                        )
                    n = len(frame.payload)
                    if n % 4 != 0:
                        raise DomainError(
                            ErrorCode.PROTOCOL_ERROR, "audio_out payload length not multiple of 4"
                        )
                    samples = list(_struct.unpack(f"<{n // 4}f", frame.payload))
                    if on_audio_out is not None:
                        on_audio_out(samples, int(frame.header.get("rate", 0)))
                    continue
                if t == "progress":
                    continue
                if t == "result":
                    chunk = int(frame.header.get("chunk", 0))
                    is_final = bool(frame.header.get("final", True))
                    if chunk != expected_chunk:
                        raise DomainError(
                            ErrorCode.PROTOCOL_ERROR,
                            f"result chunk {chunk} != expected {expected_chunk}",
                        )
                    expected_chunk += 1
                    chunks.append(frame.payload)
                    if final_result is not None:
                        raise DomainError(
                            ErrorCode.PROTOCOL_ERROR, "result chunk after final chunk"
                        )
                    try:
                        part = _json.loads(frame.payload.decode("utf-8"))
                    except (UnicodeDecodeError, _json.JSONDecodeError) as e:
                        raise DomainError(
                            ErrorCode.PROTOCOL_ERROR, f"invalid result payload: {e}"
                        ) from e
                    if not isinstance(part, dict):
                        raise DomainError(
                            ErrorCode.PROTOCOL_ERROR, "result payload must be a JSON object"
                        )
                    # docs/protocol.md §3.3: concatenate `text` across chunks on UTF-8 char
                    # boundaries, extend `segments`/`lines`, `meta` only from the final chunk.
                    if isinstance(part.get("text"), str):
                        acc_text.append(part["text"])
                    for key in ("segments", "lines"):
                        if isinstance(part.get(key), list):
                            acc_lists.setdefault(key, []).extend(part[key])
                    if is_final:
                        final_result = {
                            "text": "".join(acc_text),
                            "segments": acc_lists.get("segments", []),
                            "lines": acc_lists.get("lines", []),
                            "meta": part.get("meta", {}),
                        }
                        # Preserve any other top-level fields of the final chunk.
                        for k, v in part.items():
                            if k not in final_result:
                                final_result[k] = v
                    continue
                if t == "done":
                    if final_result is None:
                        raise DomainError(
                            ErrorCode.PROTOCOL_ERROR, "done without a final result chunk"
                        )
                    terminal = {"status": "done", "result": final_result}
                elif t == "cancelled":
                    terminal = {"status": "cancelled"}
                elif t == "error":
                    terminal = {
                        "status": "error",
                        "error_code": frame.header.get("code", "internal"),
                        "error_message": frame.header.get("message", ""),
                        "fatal": bool(frame.header.get("fatal", False)),
                    }
                if terminal is None:
                    log.warning("unexpected message during job %s: %s", job_id, frame.header)
                    continue
                if overflow.is_set():
                    # docs/protocol.md §5.1: live input could not be delivered within
                    # SEND_TIMEOUT -> job ends with `audio_overflow` (partial text is kept).
                    terminal = {
                        "status": "error",
                        "error_code": ErrorCode.AUDIO_OVERFLOW.value,
                        "error_message": "audio input could not be delivered in time (engine is slower than real time)",
                        "fatal": False,
                    }
        finally:
            ep.last_used = time.monotonic()
            if recv_task is not None:
                if not recv_task.done():
                    recv_task.cancel()
                try:
                    await recv_task
                except (asyncio.CancelledError, Exception):
                    pass
            for item in inputs:
                if item.get("type") == "live":
                    try:
                        item["queue"].put_nowait(None)
                    except Exception:  # noqa: BLE001
                        pass
            if not input_task.done():
                input_task.cancel()
            try:
                await input_task
            except (asyncio.CancelledError, Exception):
                pass

        out: dict[str, Any] = {
            "status": terminal.get("status"),
            "result": terminal.get("result"),
            "error_code": terminal.get("error_code"),
            "error_message": terminal.get("error_message"),
            "fatal": terminal.get("fatal", False),
            "partial": committed + provisional,
            "committed": committed,
            "provisional": provisional,
            "chunks": chunks,
            "live_stats": dict(live_stats),
        }
        return out


    def running_engines(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        out: list[dict[str, Any]] = []
        for engine_id, ep in self._processes.items():
            alive = not ep.closed and ep.proc.returncode is None
            out.append(
                {
                    "id": engine_id,
                    "running": alive,
                    "busy": ep.busy,
                    "model_id": ep.model_id,
                    "model_dir": ep.model_dir,
                    "pid": ep.proc.pid if alive else None,
                    "idle_seconds": round(now - ep.last_used, 2) if alive else None,
                }
            )
        return out

    async def unload_idle(self, idle_seconds: float) -> list[str]:
        """Stop engine processes that have been idle for at least `idle_seconds` (0 = disabled)."""
        if idle_seconds <= 0:
            return []
        now = time.monotonic()
        unloaded: list[str] = []
        for engine_id, ep in list(self._processes.items()):
            if ep.closed or ep.proc.returncode is not None:
                continue
            if ep.busy:
                continue
            if now - ep.last_used >= idle_seconds:
                async with self.engine_lock(engine_id):
                    cur = self._processes.get(engine_id)
                    if (
                        cur is None
                        or cur.closed
                        or cur.proc.returncode is not None
                        or cur.busy
                        or time.monotonic() - cur.last_used < idle_seconds
                    ):
                        continue
                    log.info("unloading idle engine %s after %.1fs", engine_id, time.monotonic() - cur.last_used)
                    await self._shutdown_unlocked(engine_id)
                    unloaded.append(engine_id)
        return unloaded


def _engine_env() -> dict[str, str]:
    """Minimal, sanitized environment passed to engine processes."""
    env: dict[str, str] = {}
    for key in (
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "TMPDIR",
        "XDG_DATA_HOME",
        # Windows environment needed by DLL loading, temp files and child processes.
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "COMSPEC",
        "PATHEXT",
        "PROGRAMDATA",
        "SYSTEMDRIVE",
        "RAYON_NUM_THREADS",
        # Documented escape hatch for CPUs without AVX2 (crates/engine-sdk/src/cpu.rs).
        "AVAKIT_ALLOW_NO_AVX2",
        # bina: run the two detector branches sequentially (engines/bina/src/main.rs).
        "BINA_SEQUENTIAL",
    ):
        if key in os.environ:
            env[key] = os.environ[key]
    return env
