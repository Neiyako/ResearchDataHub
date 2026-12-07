"""官方聊天界面使用的 HTTP 接口。

所有端点都在 ``/api/ai/chat`` 下，与 RDH 其余 REST 共用同源鉴权：
浏览器（``Sec-Fetch-Site: same-origin``）直接可用，外部 Agent 必须带 ``X-RDH-Key``。
**任何响应都不包含 Provider Key**。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import StreamingResponse

from researchdatahub.api.context import AppContext
from researchdatahub.api.deps import get_context
from researchdatahub.chat.service import ChatService
from researchdatahub.core.errors import RdhError

__all__ = ["get_chat", "router"]

router = APIRouter(prefix="/api/ai/chat", tags=["chat"])

Context = Annotated[AppContext, Depends(get_context)]


def get_chat(ctx: Context) -> ChatService:
    """按请求构造适配服务；SessionStore 的目录创建是幂等的。"""
    return ChatService(ctx)


Chat = Annotated[ChatService, Depends(get_chat)]


# --------------------------------------------------------------------------- #
# 状态与能力
# --------------------------------------------------------------------------- #
@router.get("/v1/status")
def chat_status(chat: Chat, provider: str | None = None) -> dict[str, object]:
    """当前 Provider、模型、能力表与工具清单（浏览器据此开关 UI）。"""
    return chat.status(provider_id=provider)


# 官方 demo 在保存 Key 前会 GET /models；RDH 把它映射到同一个状态接口，
# 以保持客户端代码不变（也便于自定义脚本探测）。
@router.get("/v1/models")
def chat_models(chat: Chat, provider: str | None = None) -> dict[str, object]:
    """返回“当前可用模型”，语义等同状态查询。"""
    status = chat.status(provider_id=provider)
    selected = status.get("provider")
    model = selected.get("default_model") if isinstance(selected, dict) else None
    return {"data": [{"id": model}] if model else []}


# --------------------------------------------------------------------------- #
# 对话
# --------------------------------------------------------------------------- #
@router.post("/v1/messages")
async def create_message(request: Request, chat: Chat) -> StreamingResponse:
    """Anthropic 兼容的流式对话（SSE）。请求体原样交给适配层翻译。"""
    payload = await request.json()
    if not isinstance(payload, dict):
        raise RdhError("chat payload must be a JSON object")
    provider = request.headers.get("x-rdh-provider") or None
    model = request.headers.get("x-rdh-model") or None

    def frames() -> Iterator[str]:
        yield from chat.stream(payload, provider_id=provider, model=model)

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache", "x-accel-buffering": "no"},
    )


# --------------------------------------------------------------------------- #
# 附件
# --------------------------------------------------------------------------- #
@router.post("/v1/files")
async def upload_file(chat: Chat, file: Annotated[UploadFile, File()]) -> dict[str, object]:
    """接收附件；返回官方 Files API 形状（``id`` 即请求里的 ``file_id``）。"""
    data = await file.read()
    return chat.files.save(
        filename=file.filename or "attachment",
        mime_type=file.content_type or "application/octet-stream",
        data=data,
    )


@router.delete("/v1/files/{file_id}", status_code=204, response_model=None)
def delete_file(file_id: str, chat: Chat) -> None:
    """删除附件（不存在时同样返回 204，客户端重试无副作用）。"""
    chat.files.delete(file_id)


# --------------------------------------------------------------------------- #
# 会话
# --------------------------------------------------------------------------- #
@router.get("/sessions")
def list_sessions(chat: Chat) -> list[dict[str, object]]:
    """会话摘要列表（官方侧边栏）。"""
    return chat.sessions.list_summaries()


@router.post("/sessions/import-legacy")
def import_legacy_sessions(chat: Chat, ctx: Context) -> dict[str, object]:
    """把旧版规划对话导入成新会话（幂等，不会覆盖已存在的会话）。"""
    conversations = ctx.store.list_conversations(limit=500)
    imported = chat.sessions.import_legacy(conversations)
    return {"imported": imported}


@router.get("/sessions/{session_id}")
def get_session(session_id: str, chat: Chat) -> dict[str, object]:
    """读取完整会话。"""
    return chat.sessions.get(session_id)


@router.put("/sessions/{session_id}")
async def put_session(session_id: str, request: Request, chat: Chat) -> dict[str, object]:
    """整体保存会话（官方前端在每次消息变更后调用）。"""
    payload = await request.json()
    if not isinstance(payload, dict):
        raise RdhError("chat session must be a JSON object")
    return chat.sessions.put(session_id, payload)


@router.patch("/sessions/{session_id}")
async def rename_session(session_id: str, request: Request, chat: Chat) -> dict[str, object]:
    """只改标题（列表页直接重命名，不需要加载全部消息）。"""
    payload = await request.json()
    title = payload.get("title") if isinstance(payload, dict) else None
    return chat.sessions.rename(session_id, str(title or ""))


@router.delete("/sessions/{session_id}", status_code=204, response_model=None)
def delete_session(session_id: str, chat: Chat) -> None:
    """删除会话。"""
    chat.sessions.delete(session_id)
