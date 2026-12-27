"""WebSocket endpoints:

- `/ws`     : pushes job / engine / pipeline events to connected UI clients.
- `/ws/mic` : streams microphone PCM from the browser into a live job (PLAN §5, docs/architecture.md).
"""
from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..domain.errors import DomainError
from ..domain.protocol import PROTOCOL_VERSION
from .security import token_valid
from .state import AppState, audio_target_rate, cancel_job, start_job

log = logging.getLogger("avakit.ws")

router = APIRouter()

# Maximum binary PCM frame accepted from the browser microphone (1 second of f32 @ 48 kHz).
MAX_MIC_FRAME_BYTES = 48000 * 4
# Maximum live audio per mic job (~30 minutes at the negotiated rate).
MAX_MIC_SECONDS = 60 * 30


@router.websocket("/ws")
async def ws_events(ws: WebSocket):
    state: AppState = ws.app.state.avakit
    token = ws.query_params.get("token")
    if not token_valid(state.token, token):
        await ws.close(code=4401)
        return
    await ws.accept()
    q = state.events.subscribe()
    try:
        await ws.send_json({"event": "hello", "protocol": PROTOCOL_VERSION})
        while True:
            get_task = asyncio.create_task(q.get())
            recv_task = asyncio.create_task(ws.receive_text())
            done, pending = await asyncio.wait(
                {get_task, recv_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for t in pending:
                t.cancel()
            if get_task in done:
                ev = get_task.result()
                await ws.send_text(json.dumps(ev, ensure_ascii=False))
            if recv_task in done:
                try:
                    recv_task.result()
                except WebSocketDisconnect:
                    break
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        pass
    finally:
        state.events.unsubscribe(q)


@router.websocket("/ws/mic")
async def ws_mic(ws: WebSocket):
    """Stream browser microphone PCM (f32le mono) into a live job.

    Client protocol (text JSON messages, binary frames are PCM):
      1. send {"type": "start", "engine_id": "tinyasr", "model_id": null, "params": {...}, "rate": 16000}
         host replies {"event": "mic://started", "job_id": ..., "rate": 16000}
      2. send binary frames: raw little-endian f32 mono PCM at the negotiated rate
      3. send {"type": "end"}   -> host finishes the audio input and waits for the job
         send {"type": "cancel"} -> host cancels the job
      4. host sends job events (job://partial, job://audio, job://terminal, ...) on this socket and
         finally {"event": "mic://closed", "job_id": ..., "status": ...}
    """
    state: AppState = ws.app.state.avakit
    token = ws.query_params.get("token")
    if not token_valid(state.token, token):
        await ws.close(code=4401)
        return
    await ws.accept()
    q: asyncio.Queue = asyncio.Queue(maxsize=256)
    job = None
    job_id: str | None = None
    total_bytes = 0
    ended = False
    subscribed: asyncio.Queue | None = None
    try:
        first = await ws.receive_text()
        try:
            cfg = json.loads(first)
        except json.JSONDecodeError:
            await ws.send_json({"event": "mic://error", "code": "invalid_request", "message": "first message must be JSON"})
            await ws.close(code=4400)
            return
        if not isinstance(cfg, dict) or cfg.get("type") != "start":
            await ws.send_json({"event": "mic://error", "code": "invalid_request", "message": "first message must be {type: start}"})
            await ws.close(code=4400)
            return
        engine_id = str(cfg.get("engine_id") or "")
        params = cfg.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        try:
            descriptor = state.engines.get(engine_id)
        except DomainError as e:
            await ws.send_json({"event": "mic://error", "code": e.code, "message": e.message})
            await ws.close(code=4400)
            return
        # The engine reads PCM at the rate declared in its manifest; negotiate that rate with the
        # browser (which resamples on capture). A client-chosen rate would be mislabeled in the
        # `audio_in` frames and corrupt transcription/denoising.
        rate = audio_target_rate(descriptor)
        max_bytes = MAX_MIC_SECONDS * rate * 4
        try:
            job = start_job(
                state,
                engine_id,
                cfg.get("model_id"),
                cfg.get("model_dir"),
                params,
                [{"type": "live", "queue": q, "rate": rate}],
            )
        except DomainError as e:
            await ws.send_json({"event": "mic://error", "code": e.code, "message": e.message})
            await ws.close(code=4400)
            return
        job_id = job.id
        subscribed = state.events.subscribe()
        await ws.send_json({"event": "mic://started", "job_id": job_id, "rate": rate})

        terminal_ev = asyncio.Event()
        terminal_msg: dict = {}

        async def forward_events() -> None:
            assert subscribed is not None
            while True:
                ev = await subscribed.get()
                ev_job_id = ev.get("job_id") or (ev.get("job") or {}).get("id")
                if ev_job_id != job_id and ev.get("event") not in ("engine://status",):
                    continue
                await ws.send_text(json.dumps(ev, ensure_ascii=False))
                if ev.get("event") == "job://terminal":
                    terminal_msg.update(ev)
                    terminal_ev.set()
                    return

        fwd_task = asyncio.create_task(forward_events())
        try:
            while not terminal_ev.is_set():
                recv_task = asyncio.create_task(ws.receive())
                term_task = asyncio.create_task(terminal_ev.wait())
                done, pending = await asyncio.wait(
                    {recv_task, term_task}, return_when=asyncio.FIRST_COMPLETED
                )
                if recv_task in pending:
                    recv_task.cancel()
                if term_task in pending:
                    term_task.cancel()
                if recv_task not in done:
                    break
                msg = recv_task.result()
                if msg.get("type") == "websocket.disconnect":
                    break
                if msg.get("bytes") is not None:
                    data: bytes = msg["bytes"] or b""
                    if ended or len(data) == 0:
                        continue
                    if len(data) % 4 != 0:
                        await ws.send_json(
                            {"event": "mic://error", "code": "invalid_input", "message": "PCM frame length must be a multiple of 4"}
                        )
                        continue
                    if len(data) > MAX_MIC_FRAME_BYTES:
                        await ws.send_json(
                            {"event": "mic://error", "code": "resource_exhausted", "message": "PCM frame too large"}
                        )
                        continue
                    total_bytes += len(data)
                    if total_bytes > max_bytes:
                        await ws.send_json(
                            {"event": "mic://error", "code": "resource_exhausted", "message": "live audio exceeds the limit"}
                        )
                        try:
                            q.put_nowait(None)
                        except asyncio.QueueFull:
                            pass
                        ended = True
                        continue
                    # Bounded queue: backpressure (await) instead of dropping audio silently.
                    await q.put(data)
                    continue
                text = msg.get("text")
                if text is None:
                    continue
                try:
                    cmd = json.loads(text)
                except json.JSONDecodeError:
                    await ws.send_json({"event": "mic://error", "code": "invalid_request", "message": "invalid JSON"})
                    continue
                if cmd.get("type") == "end":
                    if not ended:
                        ended = True
                        await q.put(None)
                elif cmd.get("type") == "cancel":
                    try:
                        cancel_job(state, job_id)
                    except DomainError as e:
                        await ws.send_json({"event": "mic://error", "code": e.code, "message": e.message})
                else:
                    await ws.send_json({"event": "mic://error", "code": "invalid_request", "message": f"unknown command {cmd.get('type')!r}"})
            if not ended:
                try:
                    q.put_nowait(None)
                except asyncio.QueueFull:
                    pass
            # Wait for the job's real terminal state: a long recording must not be cut off
            # after load_timeout just because the socket closed. The job keeps running in the
            # background and its events still reach /ws subscribers.
            if job is not None and not terminal_ev.is_set():
                task = state.job_tasks.get(job_id or "")
                if task is not None:
                    try:
                        await asyncio.shield(task)
                    except Exception:  # noqa: BLE001
                        pass
            if not terminal_ev.is_set() and not fwd_task.done():
                try:
                    await asyncio.wait_for(terminal_ev.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    pass
            if not fwd_task.done():
                fwd_task.cancel()
            try:
                await fwd_task
            except (asyncio.CancelledError, Exception):
                pass
            if job is not None:
                await ws.send_json(
                    {
                        "event": "mic://closed",
                        "job_id": job_id,
                        "status": job.status.value,
                        "artifact_id": job.artifact_id,
                        "error_code": job.error_code,
                        "error_message": job.error_message,
                    }
                )
        finally:
            if not fwd_task.done():
                fwd_task.cancel()
    except WebSocketDisconnect:
        pass
    except Exception as e:  # noqa: BLE001
        log.warning("ws/mic error: %s", e)
    finally:
        if subscribed is not None:
            state.events.unsubscribe(subscribed)
        if job is not None and job.status.value in ("queued", "running"):
            try:
                cancel_job(state, job_id or job.id)
            except DomainError:
                pass
        try:
            q.put_nowait(None)
        except asyncio.QueueFull:
            pass
