"""Chat + 本地工具：模型只能通过白名单工具读取事实，命令不能下发。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from researchdatahub.manifest.connection import ManifestConnectionFactory
from researchdatahub.studio.conversation import (
    PlanningConversationService,
    RouteProvider,
    describe_turn,
)
from researchdatahub.studio.llm import (
    HttpLLMClient,
    LLMResponse,
    ToolCall,
    ToolSpec,
    ToolTurn,
)
from researchdatahub.studio.models import AIProviderConfig, RouteProposal
from researchdatahub.studio.providers import ProviderStore
from researchdatahub.studio.secrets import FileSecretStore
from researchdatahub.studio.store import StudioStore

PLAN_JSON = {
    "action": "plan",
    "message": "已根据工具结果整理成草稿",
    "questions": [],
    "plan": {
        "title": "ERA5 云水 2010",
        "dataset_id": "era5-pressure-levels",
        "product": "ERA5",
        "product_type": "reanalysis",
        "time_definition": "utc_hourly",
        "variables": [{"name": "clwc", "units": "kg kg-1"}],
        "temporal": {
            "start": "2010-05-01T00:00:00+00:00",
            "end": "2010-10-01T00:00:00+00:00",
        },
        "spatial": {"west": 70, "east": 105, "south": 25, "north": 40, "grid_degrees": 0.25},
        "vertical": {"kind": "pressure", "levels": [1000, 975], "units": "hPa"},
        "split_granularity": "variable-year",
        "assertions": [
            {
                "topic": "spatial_resolution",
                "statement": "0.25° 需要按产品定义确认",
                "kind": "NEEDS_CONFIRMATION",
                "evidence": [],
            }
        ],
    },
}

TOOL_SPEC = ToolSpec(
    name="list_data_sources",
    description="列出数据源",
    parameters={"type": "object", "properties": {}, "additionalProperties": False},
)


class FakeToolLLM:
    """第一轮请求工具，第二轮给出最终 JSON。"""

    def __init__(self) -> None:
        self.rounds: list[list[dict[str, object]]] = []

    def complete(self, messages, **kwargs):  # pragma: no cover - 不应走到这里
        raise AssertionError("tool-capable client must use complete_with_tools")

    def list_models(self) -> tuple[str, ...]:
        return ("fake-model",)

    def complete_with_tools(self, messages, tools, *, model=None) -> ToolTurn:
        self.rounds.append([dict(item) for item in messages])
        if len(self.rounds) == 1:
            return ToolTurn.build(
                text="我先检查数据源。",
                tool_calls=(ToolCall(call_id="call-1", name="list_data_sources", arguments={}),),
                model="fake-model",
                latency_ms=4.0,
            )
        return ToolTurn.build(
            text=json.dumps(PLAN_JSON, ensure_ascii=False),
            tool_calls=(),
            model="fake-model",
            latency_ms=4.0,
        )


class StaticRoutes(RouteProvider):
    def candidates(self, payload):
        return [
            RouteProposal(
                route_id="ncar-era5-https",
                source_id="ncar",
                dataset_id="era5-pressure-levels",
                transport="https",
                adapter="https",
                qualification="QUALIFIED",
                capability_status="PASS",
                reason="fixture",
            )
        ]


@pytest.fixture
def service(tmp_path: Path):
    factory = ManifestConnectionFactory(tmp_path / "manifest.db")
    factory.initialize()
    store = StudioStore(factory)
    providers = ProviderStore(tmp_path, secrets=FileSecretStore(tmp_path / "secrets.json"))
    providers.create(
        provider_id="fake",
        label="Fake",
        protocol="openai-compatible",
        base_url="https://example.invalid/v1",
        default_model="fake-model",
        api_key="sk-fake",
    )
    client = FakeToolLLM()
    calls: list[tuple[str, dict[str, object]]] = []

    def runner(name: str, arguments):
        calls.append((name, dict(arguments)))
        return {"ok": True, "data": {"presets": [{"source_id": "ncar", "status": "CONFIGURED"}]}}

    conversation = PlanningConversationService(
        store,
        providers,
        route_provider=StaticRoutes(),
        storage_root=str(tmp_path / "raw"),
        client_factory=lambda config, key: client,
        tool_specs=(TOOL_SPEC,),
        tool_runner=runner,
    )
    return conversation, client, calls


def test_tool_round_trip_is_recorded_and_plan_still_assembles(service) -> None:
    conversation, client, calls = service
    record = conversation.start(title="工具回路")
    turn = conversation.send(record.conversation_id, "下载 ERA5 云水", provider_id="fake")

    assert calls == [("list_data_sources", {})]
    assert len(turn.tool_calls) == 1
    assert turn.tool_calls[0].ok is True
    assert turn.plan is not None
    assert turn.plan.selected_route is not None
    assert len(client.rounds) == 2
    # 第二轮应带上第一轮的工具结果
    second_round = client.rounds[1]
    assert any(item.get("role") == "tool" for item in second_round)

    view = describe_turn(turn)
    assert view["tool_calls"][0]["name"] == "list_data_sources"  # type: ignore[index]


def test_tool_failure_is_surfaced_not_hidden(tmp_path: Path) -> None:
    factory = ManifestConnectionFactory(tmp_path / "manifest.db")
    factory.initialize()
    store = StudioStore(factory)
    providers = ProviderStore(tmp_path, secrets=FileSecretStore(tmp_path / "secrets.json"))
    providers.create(
        provider_id="fake",
        label="Fake",
        protocol="openai-compatible",
        base_url="https://example.invalid/v1",
        default_model="fake-model",
        api_key="sk-fake",
    )
    client = FakeToolLLM()

    def failing_runner(name: str, arguments):
        return {"ok": False, "error": "storage unavailable"}

    conversation = PlanningConversationService(
        store,
        providers,
        route_provider=StaticRoutes(),
        storage_root=str(tmp_path / "raw"),
        client_factory=lambda config, key: client,
        tool_specs=(TOOL_SPEC,),
        tool_runner=failing_runner,
    )
    record = conversation.start(title="工具失败")
    turn = conversation.send(record.conversation_id, "下载", provider_id="fake")
    assert turn.tool_calls[0].ok is False
    assert "storage unavailable" in turn.tool_calls[0].summary


def _config(protocol: str) -> AIProviderConfig:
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


def test_openai_tool_payload_and_response_parsing() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": "fake-model",
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call-9",
                                    "type": "function",
                                    "function": {
                                        "name": "list_data_sources",
                                        "arguments": '{"limit": 3}',
                                    },
                                }
                            ],
                        }
                    }
                ],
            },
        )

    client = HttpLLMClient(
        _config("openai-compatible"),
        "sk-test",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    turn = client.complete_with_tools([{"role": "user", "content": "有哪些数据源"}], [TOOL_SPEC])
    assert turn.tool_calls[0].name == "list_data_sources"
    assert turn.tool_calls[0].arguments == {"limit": 3}
    body = captured["body"]
    assert body["tool_choice"] == "auto"
    assert body["tools"][0]["function"]["name"] == "list_data_sources"


def test_anthropic_translates_system_and_tool_results() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": "fake-model",
                "content": [
                    {"type": "text", "text": "检查完成"},
                    {
                        "type": "tool_use",
                        "id": "toolu-1",
                        "name": "get_storage_config",
                        "input": {},
                    },
                ],
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        )

    client = HttpLLMClient(
        _config("anthropic-compatible"),
        "sk-test",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    turn = client.complete_with_tools(
        [
            {"role": "system", "content": "系统提示"},
            {"role": "user", "content": "存储在哪"},
        ],
        [TOOL_SPEC],
    )
    body = captured["body"]
    assert body["system"] == "系统提示"
    assert body["tools"][0]["input_schema"]["type"] == "object"
    assert turn.tool_calls[0].call_id == "toolu-1"
    assert turn.text == "检查完成"


def test_plain_client_without_tools_still_works() -> None:
    """没有 complete_with_tools 的客户端走原路径（已由既有测试覆盖），这里只验证判定条件。"""
    assert not hasattr(LLMResponse, "complete_with_tools")


def test_tool_turn_hash_is_stable() -> None:
    one = ToolTurn.build(
        text="x",
        tool_calls=(ToolCall("1", "a", {"b": 1}),),
        model="m",
        latency_ms=1.0,
    )
    two = ToolTurn.build(
        text="x",
        tool_calls=(ToolCall("1", "a", {"b": 1}),),
        model="m",
        latency_ms=2.0,
    )
    assert one.raw_hash == two.raw_hash
    assert one.raw_hash is not None
    assert one.raw_hash.startswith("sha256:")
