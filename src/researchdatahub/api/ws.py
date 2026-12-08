"""WebSocket 实时推送：事件驱动 + 快照对齐 + 断线回放。

为什么不再"每秒重读整库"
------------------------
上一版每秒把 SQLite 全量快照推给前端，本质是**服务端高频轮询**：任务越多，
数据库读放大越严重，而且进度分辨率仍被 1 秒钉死。这一版改成：

1. 引擎在传输回调里按 4 Hz 采样，worker 在生命周期节点立即发布事件；
2. :class:`~researchdatahub.progress.events.EventBroker` 在进程内扇出；
3. WebSocket 只在**有事件时**推送，慢客户端由有界队列隔离；
4. 连接建立/重连时先发**权威快照**（DB 事实 + 内存 live 叠加），再用
   ``?since=<sequence>`` 回放遗漏的生命周期事件；客户端按 ``event_id`` 去重。
5. 每 15 秒补一次快照做最终一致性对账，不承担进度更新职责。

帧协议
------
``{"type":"snapshot", "seq", "snapshot", "tasks", "views", "live"}``
``{"type":"events", "seq", "events": [ProgressEvent, ...]}``
``{"type":"heartbeat", "seq"}``
``{"type":"error", "message"}``
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from researchdatahub.api.context import AppContext
from researchdatahub.api.local_auth import websocket_authorized
from researchdatahub.api.views import download_snapshot, task_rows

__all__ = ["router"]

router = APIRouter()
_LOG = logging.getLogger(__name__)

_TASK_LIMIT = 300
_HEARTBEAT_SECONDS = 5.0
_RECONCILE_SECONDS = 15.0
_MAX_BATCH = 200


@router.websocket("/ws/downloads")
async def downloads_stream(websocket: WebSocket) -> None:
    """事件流：先快照，再增量；断开不影响任何下载任务。"""
    token = getattr(websocket.app.state, "local_api_key", None)
    if token and not websocket_authorized(
        websocket.headers,
        token,
        allow_browser=not getattr(websocket.app.state, "allow_remote", False),
    ):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    context: AppContext = websocket.app.state.context
    plan_id = websocket.query_params.get("plan_id")
    since = _parse_since(websocket.query_params.get("since"))
    bus = context.progress_bus()
    loop = asyncio.get_running_loop()
    subscription = bus.subscribe(loop)

    try:
        resync = False
        if since > 0:
            _memory, resync = bus.events_since(since)
            replay = await asyncio.to_thread(context.progress_events_since, since)
            replay = [event for event in replay if _matches(event, plan_id)]
            if replay:
                # 先回放、后快照：客户端可以先把断线期间的寿命周期事件补进本地，
                # 再由权威快照覆盖对齐（快照永远优先）。
                await _send_events(websocket, bus, replay)
        await _send_snapshot(websocket, context, plan_id, bus, resync=resync)
        last_heartbeat = time.monotonic()
        last_reconcile = time.monotonic()
        while True:
            try:
                first = await asyncio.wait_for(subscription.queue.get(), timeout=1.0)
            except TimeoutError:
                now = time.monotonic()
                if now - last_reconcile >= _RECONCILE_SECONDS:
                    await _send_snapshot(websocket, context, plan_id, bus)
                    last_reconcile = now
                    last_heartbeat = now
                elif now - last_heartbeat >= _HEARTBEAT_SECONDS:
                    await websocket.send_text(
                        json.dumps({"type": "heartbeat", "seq": bus.sequence})
                    )
                    last_heartbeat = now
                continue
            batch = [event for event in [first] if _matches_event(event, plan_id)]
            while len(batch) < _MAX_BATCH:
                try:
                    item = subscription.queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if _matches_event(item, plan_id):
                    batch.append(item)
            if batch:
                await _send_events(websocket, bus, [event.to_dict() for event in batch])
                last_heartbeat = time.monotonic()
    except WebSocketDisconnect:
        return
    except Exception as exc:  # pragma: no cover - 断开/网络异常
        _LOG.debug("websocket closed: %s", exc)
        with contextlib.suppress(Exception):
            await websocket.close(code=1011)
    finally:
        bus.unsubscribe(subscription)


def _parse_since(raw: str | None) -> int:
    if not raw:
        return 0
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def _matches(event: dict[str, object], plan_id: str | None) -> bool:
    return plan_id is None or event.get("plan_id") in (plan_id, None)


def _matches_event(event: object, plan_id: str | None) -> bool:
    if plan_id is None:
        return True
    return getattr(event, "plan_id", None) == plan_id


async def _send_events(websocket: WebSocket, bus: object, events: list[dict[str, object]]) -> None:
    frame = {
        "type": "events",
        "seq": getattr(bus, "sequence", 0),
        "events": events,
    }
    await websocket.send_text(json.dumps(frame, ensure_ascii=False))


async def _send_snapshot(
    websocket: WebSocket,
    context: AppContext,
    plan_id: str | None,
    bus: object,
    *,
    resync: bool = False,
) -> None:
    frame = await asyncio.to_thread(_build_payload, context, plan_id, bus)
    frame["resync"] = resync
    await websocket.send_text(json.dumps(frame, ensure_ascii=False))


def _build_payload(context: AppContext, plan_id: str | None, bus: object) -> dict[str, object]:
    from researchdatahub.api.task_view import collect_views
    from researchdatahub.platform.power import describe_keep_awake

    try:
        snapshot = download_snapshot(context, plan_id=plan_id)
        tasks = task_rows(context, plan_id=plan_id, limit=_TASK_LIMIT)
        views = collect_views(context, include_archived=True)
        if plan_id is not None:
            views = [item for item in views if item.plan_id == plan_id]
        live: dict[str, dict[str, object]] = getattr(bus, "live_snapshot", lambda: {})()
        if plan_id is not None:
            live = {
                task_id: state for task_id, state in live.items() if state.get("plan_id") == plan_id
            }
        return {
            "type": "snapshot",
            "seq": getattr(bus, "sequence", 0),
            "snapshot": snapshot,
            "tasks": tasks,
            "views": [item.as_dict() for item in views],
            "live": live,
            "power": describe_keep_awake(),
        }
    except Exception:
        _LOG.exception("failed to build WebSocket snapshot")
        return {"type": "error", "code": "snapshot_failed", "message": "快照暂时不可用"}
