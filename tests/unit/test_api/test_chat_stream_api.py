"""SSE 路由契约：事件格式、最终结构、错误事件。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from researchdatahub.api.app import create_app
from researchdatahub.api.context import AppSettings, build_context
from researchdatahub.core.errors import RdhError
from researchdatahub.studio.conversation import ConversationTurn
from researchdatahub.studio.llm import LLMResponse


@pytest.fixture
def context(tmp_path: Path):
    ctx = build_context(
        AppSettings(config_path=Path("configs/defaults.yaml"), storage_root=str(tmp_path / "rdh"))
    )
    ctx.providers.create(
        provider_id="fake",
        label="Fake",
        protocol="openai-compatible",
        base_url="https://example.invalid/v1",
        default_model="m",
        api_key="sk-fake",
    )
    return ctx


def _turn(conversation_id: str, text: str) -> ConversationTurn:
    return ConversationTurn(
        conversation_id=conversation_id,
        action="chat",
        message=text,
        questions=(),
        plan=None,
        response=LLMResponse.build(text=text, model="fake", latency_ms=1.0),
    )


def test_sse_endpoint_emits_meta_delta_final(context, monkeypatch: pytest.MonkeyPatch) -> None:
    record = context.conversations.start(title="流式接口")

    def fake_stream(conversation_id: str, message: str, **kwargs):
        yield "meta", {"conversation_id": conversation_id, "model": "fake"}
        yield "delta", {"text": "你好"}
        yield "final", _turn(conversation_id, "你好")

    monkeypatch.setattr(context.conversations, "send_stream", fake_stream)
    client = TestClient(create_app(context=context, require_local_key=False))
    response = client.post(
        f"/api/conversations/{record.conversation_id}/messages/stream",
        json={"provider_id": "fake", "message": "嗨"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    body = response.text
    assert "event: meta" in body
    assert "event: delta" in body
    assert "event: final" in body
    final_data = [
        line[len("data: ") :]
        for line in body.splitlines()
        if line.startswith("data: ") and '"action"' in line
    ][-1]
    assert json.loads(final_data)["action"] == "chat"


def test_sse_endpoint_reports_errors(context, monkeypatch: pytest.MonkeyPatch) -> None:
    record = context.conversations.start(title="错误")

    def failing_stream(conversation_id: str, message: str, **kwargs):
        yield "meta", {"conversation_id": conversation_id}
        raise RdhError("model exploded", detail={"why": "test"})

    monkeypatch.setattr(context.conversations, "send_stream", failing_stream)
    client = TestClient(create_app(context=context, require_local_key=False))
    response = client.post(
        f"/api/conversations/{record.conversation_id}/messages/stream",
        json={"provider_id": "fake", "message": "嗨"},
    )
    assert response.status_code == 200
    assert "event: error" in response.text
    assert "model exploded" in response.text
