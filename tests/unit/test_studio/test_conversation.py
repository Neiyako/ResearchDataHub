"""多轮对话：严格 JSON 解析、澄清路径、路线来自本地而非模型。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from researchdatahub.manifest.connection import ManifestConnectionFactory
from researchdatahub.studio.conversation import (
    PlanningConversationService,
    RouteProvider,
    parse_model_payload,
)
from researchdatahub.studio.errors import AIProviderError
from researchdatahub.studio.llm import LLMResponse
from researchdatahub.studio.models import RouteProposal
from researchdatahub.studio.providers import ProviderStore
from researchdatahub.studio.secrets import FileSecretStore
from researchdatahub.studio.store import StudioStore

PLAN_JSON = {
    "action": "plan",
    "message": "已整理成草稿",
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


class FakeLLM:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload
        self.calls: list[list[object]] = []

    def complete(self, messages, **kwargs):
        self.calls.append(list(messages))
        return LLMResponse.build(
            text=json.dumps(self.payload, ensure_ascii=False),
            model="fake-model",
            latency_ms=3.0,
        )

    def list_models(self) -> tuple[str, ...]:
        return ("fake-model",)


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
def service(tmp_path: Path) -> tuple[PlanningConversationService, StudioStore]:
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
    service = PlanningConversationService(
        store,
        providers,
        route_provider=StaticRoutes(),
        storage_root=str(tmp_path / "raw"),
        client_factory=lambda config, key: FakeLLM(PLAN_JSON),
    )
    return service, store


def test_plan_turn_assembles_local_routes(service) -> None:
    conv_service, store = service
    conversation = conv_service.start(title="ERA5 规划")
    turn = conv_service.send(
        conversation.conversation_id,
        "获取 2010 年 5-9 月 ERA5 clwc",
        provider_id="fake",
    )
    assert turn.action == "plan"
    assert turn.plan is not None
    assert turn.plan.selected_route is not None
    assert turn.plan.selected_route.route_id == "ncar-era5-https"
    assert turn.plan.storage.targets
    saved = store.get_conversation(conversation.conversation_id)
    assert saved.draft is not None
    assert len(saved.messages) == 2


def test_clarify_turn_returns_questions() -> None:
    payload = {
        "action": "clarify",
        "message": "还缺少空间范围",
        "questions": ["区域范围是多少？"],
    }
    parsed = parse_model_payload(json.dumps(payload))
    assert parsed["action"] == "clarify"
    assert parsed["questions"] == ["区域范围是多少？"]


def test_invalid_json_is_rejected() -> None:
    with pytest.raises(AIProviderError):
        parse_model_payload("这不是 JSON")
    with pytest.raises(AIProviderError):
        parse_model_payload('{"action": "execute"}')


def test_unknown_fields_are_rejected(service) -> None:
    conv_service, _store = service
    conversation = conv_service.start(title="strict")
    payload = json.loads(json.dumps(PLAN_JSON))
    payload["plan"]["secret_command"] = "rm -rf /"
    conv_service._client_factory = lambda config, key: FakeLLM(payload)
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        conv_service.send(conversation.conversation_id, "plan", provider_id="fake")


def test_no_routes_reports_gap_without_fake_plan(tmp_path: Path) -> None:
    factory = ManifestConnectionFactory(tmp_path / "m.db")
    factory.initialize()
    store = StudioStore(factory)
    providers = ProviderStore(tmp_path, secrets=FileSecretStore(tmp_path / "s.json"))
    providers.create(
        provider_id="fake",
        label="Fake",
        protocol="openai-compatible",
        base_url="https://example.invalid/v1",
        default_model="fake-model",
        api_key="sk-fake",
    )
    service = PlanningConversationService(
        store,
        providers,
        route_provider=RouteProvider(),
        storage_root=str(tmp_path / "raw"),
        client_factory=lambda config, key: FakeLLM(PLAN_JSON),
    )
    conversation = service.start(title="no routes")
    turn = service.send(conversation.conversation_id, "plan", provider_id="fake")
    # 没有本地路线时如实报告缺口，而不是伪造计划或把整轮对话变成 400。
    assert turn.action == "chat"
    assert turn.plan is None
    assert "没有找到可用的候选路线" in turn.message
    assert turn.questions


def test_timestamps_round_trip(service) -> None:
    conv_service, _store = service
    conversation = conv_service.start(title="ts")
    turn = conv_service.send(conversation.conversation_id, "plan", provider_id="fake")
    assert turn.plan is not None
    assert turn.plan.created_at.tzinfo == UTC
    assert isinstance(turn.plan.created_at, datetime)
