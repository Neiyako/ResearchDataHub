"""Chat API Adapter 端到端契约：agent 工具回路、SSE 形状与会话持久化。

上游用本地 HTTP 服务模拟一个 OpenAI 兼容 Provider（不访问外网、不使用真实密钥）。
这样做是为了验证**真实代码路径**：httpx 流、工具回路、SSE 编码、会话落盘，
而不是只测桩函数。
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from researchdatahub.api.app import create_app
from researchdatahub.api.context import AppSettings, build_context

SENTINEL = "sk-chat-adapter-sentinel-97531"


class _Upstream(BaseHTTPRequestHandler):
    """两轮对话：第一轮要求调用两个工具，第二轮给出正文。"""

    rounds = 0

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        self.rfile.read(length)
        type(self).rounds += 1
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        if type(self).rounds == 1:
            chunks = [
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_a",
                                        "function": {
                                            "name": "list_data_sources",
                                            "arguments": "{}",
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                },
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 1,
                                        "id": "call_b",
                                        "function": {
                                            "name": "update_todo_list",
                                            "arguments": json.dumps(
                                                {
                                                    "items": [
                                                        {
                                                            "text": "检查数据源",
                                                            "status": "completed",
                                                        },
                                                        {
                                                            "text": "汇总结果",
                                                            "status": "in_progress",
                                                        },
                                                    ]
                                                }
                                            ),
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                },
            ]
        else:
            chunks = [
                {"choices": [{"delta": {"content": "已检查。"}}]},
                {"choices": [{"delta": {"content": "当前没有已配置的数据源。"}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ]
        for chunk in chunks:
            self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, *args: object) -> None:  # 安静：测试不关心访问日志
        return


@pytest.fixture
def upstream() -> Iterator[str]:
    _Upstream.rounds = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        thread.join(timeout=5)


@pytest.fixture
def context(tmp_path: Path, upstream: str):
    ctx = build_context(
        AppSettings(
            config_path=Path("configs/defaults.yaml"),
            storage_root=str(tmp_path / "rdh"),
            ai_home=tmp_path / "ai-home",
        )
    )
    ctx.providers.create(
        provider_id="local-fake",
        label="Local fake",
        protocol="openai-compatible",
        base_url=upstream,
        default_model="fake-model",
        api_key=SENTINEL,
    )
    ctx.providers.set_default("local-fake")
    return ctx


def _events(body: str) -> list[tuple[str, dict[str, object]]]:
    parsed: list[tuple[str, dict[str, object]]] = []
    for block in body.split("\n\n"):
        if not block.strip():
            continue
        lines = block.splitlines()
        name = next(line[7:] for line in lines if line.startswith("event: "))
        data = next(line[6:] for line in lines if line.startswith("data: "))
        parsed.append((name, json.loads(data)))
    return parsed


def test_agent_stream_emits_tool_round_trip(context) -> None:
    client = TestClient(create_app(context=context, require_local_key=False))
    response = client.post(
        "/api/ai/chat/v1/messages",
        json={
            "model": "fake-model",
            "system": "",
            "messages": [{"role": "user", "content": "看看有哪些数据源"}],
            "thinking": {"type": "disabled"},
            "tools": [],
            "title": {"enabled": True},
            "stream": True,
        },
    )
    assert response.status_code == 200
    body = response.text
    names = [name for name, _ in _events(body)]

    assert names[0] == "message_start"
    assert names[-1] == "message_stop"
    payloads = dict(_events(body))
    assert payloads["content_block_start"]["content_block"]["type"] in (
        "text",
        "rdh_step",
        "tool_use",
    )
    assert "event: tool_use" not in body  # 内容块名不是事件名，防止协议漂移
    blocks = [
        data["content_block"]["type"]
        for name, data in _events(body)
        if name == "content_block_start"
    ]
    assert "rdh_step" in blocks
    assert "tool_use" in blocks
    assert "tool_result" in blocks
    assert "rdh_todos" in blocks
    assert "text" in blocks
    # Provider 密钥绝不能出现在任何响应里
    assert SENTINEL not in body
    assert "当前没有已配置的数据源" in body
    # 标题由首条用户消息生成（官方界面的会话自动命名）
    delta = payloads["message_delta"]
    assert delta["delta"]["title"]


def test_status_reports_capabilities_without_secret(context) -> None:
    client = TestClient(create_app(context=context, require_local_key=False))
    body = client.get("/api/ai/chat/v1/status").json()
    assert body["configured"] is True
    assert body["provider"]["provider_id"] == "local-fake"
    assert body["capabilities"]["streaming"] == "SUPPORTED"
    assert SENTINEL not in json.dumps(body)
    assert "list_data_sources" in body["tools"]


def test_sessions_round_trip_and_scrub(context) -> None:
    client = TestClient(create_app(context=context, require_local_key=False))
    session = {
        "id": "sess_0001",
        "title": "测试会话",
        "createdAt": 1,
        "updatedAt": 1,
        "messages": [{"id": "m1", "role": "user", "content": "你好", "files": [], "createdAt": 1}],
        "api_key": SENTINEL,
    }
    saved = client.put("/api/ai/chat/sessions/sess_0001", json=session).json()
    assert "api_key" not in saved
    listing = client.get("/api/ai/chat/sessions").json()
    assert [item["id"] for item in listing] == ["sess_0001"]
    renamed = client.patch("/api/ai/chat/sessions/sess_0001", json={"title": "改名"}).json()
    assert renamed["title"] == "改名"
    assert client.delete("/api/ai/chat/sessions/sess_0001").status_code == 204
    assert client.get("/api/ai/chat/sessions").json() == []


def test_session_id_traversal_is_rejected(context) -> None:
    from researchdatahub.chat.sessions import ChatSessionStore, SessionInvalidError

    store = ChatSessionStore(context.ai_home)
    for bad in ("../../etc/passwd", "a", "x" * 200, "sess/../x"):
        with pytest.raises(SessionInvalidError):
            store.get(bad)
    # 接口层同样拒绝非法 id（合法路径里不会出现分隔符）。
    client = TestClient(create_app(context=context, require_local_key=False))
    response = client.get("/api/ai/chat/sessions/zz")
    assert response.status_code == 400


def test_upload_and_delete_attachment(context) -> None:
    client = TestClient(create_app(context=context, require_local_key=False))
    response = client.post(
        "/api/ai/chat/v1/files",
        files={"file": ("notes.txt", b"hello rdh", "text/plain")},
    )
    assert response.status_code == 200
    meta = response.json()
    assert meta["type"] == "file"
    assert meta["filename"] == "notes.txt"
    assert client.delete(f"/api/ai/chat/v1/files/{meta['id']}").status_code == 204


def test_legacy_import_is_idempotent(context) -> None:
    record = context.conversations.start(title="旧对话")
    context.store.save_conversation(
        conversation_id=record.conversation_id,
        title="旧对话",
        messages=(
            {"role": "user", "content": "你好"},
            {"role": "assistant", "content": "在的"},
        ),
    )
    client = TestClient(create_app(context=context, require_local_key=False))
    first = client.post("/api/ai/chat/sessions/import-legacy").json()
    second = client.post("/api/ai/chat/sessions/import-legacy").json()
    assert first["imported"] == 1
    assert second["imported"] == 0
    sessions = client.get("/api/ai/chat/sessions").json()
    assert sessions[0]["id"] == f"legacy_{record.conversation_id}"
