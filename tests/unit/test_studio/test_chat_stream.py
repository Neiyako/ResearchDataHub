"""Chat 流式契约：SSE 解析、自然语言 + JSON 计划、工具事件顺序。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from tests.unit.test_studio.test_conversation_tools import PLAN_JSON, StaticRoutes

from researchdatahub.manifest.connection import ManifestConnectionFactory
from researchdatahub.studio.conversation import (
    PlanningConversationService,
    parse_assistant_text,
)
from researchdatahub.studio.llm import HttpLLMClient, ToolCall, ToolSpec, ToolStreamEvent, ToolTurn
from researchdatahub.studio.models import AIProviderConfig
from researchdatahub.studio.providers import ProviderStore
from researchdatahub.studio.secrets import FileSecretStore
from researchdatahub.studio.store import StudioStore

TOOL_SPEC = ToolSpec(
    name="list_data_sources",
    description="列出数据源",
    parameters={"type": "object", "properties": {}, "additionalProperties": False},
)


# --------------------------------------------------------------------------- #
# 解析
# --------------------------------------------------------------------------- #
def test_parse_prose_with_fenced_plan() -> None:
    text = "我先检查了数据源。\n\n```json\n" + json.dumps(PLAN_JSON["plan"]) + "\n```"
    parsed = parse_assistant_text(text)
    assert parsed["action"] == "plan"
    assert parsed["message"].startswith("我先检查了数据源")
    assert isinstance(parsed["plan"], dict)


def test_parse_pure_prose_is_chat() -> None:
    parsed = parse_assistant_text("CDS 还没有配置，先按下面的步骤授权。")
    assert parsed["action"] == "chat"
    assert "CDS" in str(parsed["message"])


def test_parse_legacy_json_is_unchanged() -> None:
    parsed = parse_assistant_text(json.dumps(PLAN_JSON))
    assert parsed["action"] == "plan"


# --------------------------------------------------------------------------- #
# SSE 解析
# --------------------------------------------------------------------------- #
def _config(protocol: str) -> AIProviderConfig:
    from datetime import UTC, datetime

    return AIProviderConfig(
        provider_id="fake",
        label="Fake",
        protocol=protocol,
        base_url="https://api.example.test/v1"
        if protocol == "openai-compatible"
        else "https://api.example.test",
        default_model="fake-model",
        models=["fake-model"],
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


def test_openai_sse_stream_yields_delta_and_tool_call() -> None:
    body = (
        'data: {"choices":[{"delta":{"content":"你好"}}]}\n\n'
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1",'
        '"function":{"name":"list_data_sources","arguments":"{}"}}]}}]}\n\n'
        "data: [DONE]\n\n"
    ).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    client = HttpLLMClient(
        _config("openai-compatible"),
        "sk-test",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    events = list(client.stream_with_tools([{"role": "user", "content": "hi"}], [TOOL_SPEC]))
    assert events[0].kind == "delta"
    assert events[0].text == "你好"
    done = events[-1]
    assert done.kind == "done"
    assert done.turn is not None
    assert done.turn.tool_calls[0].name == "list_data_sources"


def test_anthropic_sse_stream_yields_delta_and_tool_call() -> None:
    body = (
        'data: {"type":"content_block_start","index":0,"content_block":{"type":"text"}}\n\n'
        'data: {"type":"content_block_delta","index":0,'
        '"delta":{"type":"text_delta","text":"检查中"}}\n\n'
        'data: {"type":"content_block_start","index":1,'
        '"content_block":{"type":"tool_use","id":"t1","name":"list_data_sources"}}\n\n'
        'data: {"type":"content_block_delta","index":1,'
        '"delta":{"type":"input_json_delta","partial_json":"{}"}}\n\n'
        'data: {"type":"message_stop"}\n\n'
    ).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    client = HttpLLMClient(
        _config("anthropic-compatible"),
        "sk-test",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    events = list(client.stream_with_tools([{"role": "user", "content": "hi"}], [TOOL_SPEC]))
    assert [event.text for event in events if event.kind == "delta"] == ["检查中"]
    assert events[-1].turn is not None
    assert events[-1].turn.tool_calls[0].call_id == "t1"


# --------------------------------------------------------------------------- #
# 对话流
# --------------------------------------------------------------------------- #
class FakeStreamLLM:
    def __init__(self) -> None:
        self.rounds = 0

    def complete(self, messages, **kwargs):  # pragma: no cover
        raise AssertionError("stream client must be used")

    def list_models(self) -> tuple[str, ...]:
        return ("fake",)

    def stream_with_tools(self, messages, tools, *, model=None):
        self.rounds += 1
        if self.rounds == 1:
            yield ToolStreamEvent("delta", text="我先查一下数据源。")
            yield ToolStreamEvent(
                "done",
                turn=ToolTurn.build(
                    text="我先查一下数据源。",
                    tool_calls=(ToolCall("c1", "list_data_sources", {}),),
                    model="fake",
                    latency_ms=1.0,
                ),
            )
        else:
            text = "已确认。\n```json\n" + json.dumps(PLAN_JSON["plan"]) + "\n```"
            yield ToolStreamEvent("delta", text=text)
            yield ToolStreamEvent(
                "done",
                turn=ToolTurn.build(
                    text=text, tool_calls=(), model="fake", latency_ms=1.0
                ),
            )


@pytest.fixture
def stream_service(tmp_path: Path):
    factory = ManifestConnectionFactory(tmp_path / "manifest.db")
    factory.initialize()
    store = StudioStore(factory)
    providers = ProviderStore(tmp_path, secrets=FileSecretStore(tmp_path / "secrets.json"))
    providers.create(
        provider_id="fake",
        label="Fake",
        protocol="openai-compatible",
        base_url="https://example.invalid/v1",
        default_model="fake",
        api_key="sk-fake",
    )
    client = FakeStreamLLM()

    def runner(name: str, arguments):
        return {"ok": True, "data": {"presets": []}}

    service = PlanningConversationService(
        store,
        providers,
        route_provider=StaticRoutes(),
        storage_root=str(tmp_path / "raw"),
        client_factory=lambda config, key: client,
        tool_specs=(TOOL_SPEC,),
        tool_runner=runner,
    )
    return service, store


def test_stream_event_order_and_final_plan(stream_service) -> None:
    service, store = stream_service
    record = service.start(title="流式")
    events = list(service.send_stream(record.conversation_id, "下载 ERA5", provider_id="fake"))
    kinds = [kind for kind, _payload in events]
    assert kinds[0] == "meta"
    assert "delta" in kinds
    assert "tool" in kinds
    assert kinds[-1] == "final"
    turn = events[-1][1]
    assert turn.action == "plan"  # type: ignore[union-attr]
    assert turn.plan is not None  # type: ignore[union-attr]
    saved = store.get_conversation(record.conversation_id)
    assert saved.draft is not None


def test_send_consumes_stream(stream_service) -> None:
    service, _store = stream_service
    record = service.start(title="send")
    turn = service.send(record.conversation_id, "下载", provider_id="fake")
    assert turn.action == "plan"
    assert turn.tool_calls[0].name == "list_data_sources"
