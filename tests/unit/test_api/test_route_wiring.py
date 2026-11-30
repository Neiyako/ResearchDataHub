"""真实应用必须把本地路线发现接到对话上（否则对话永远生成不了计划）。"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.unit.test_studio.test_conversation import PLAN_JSON

from researchdatahub.api import routing_service
from researchdatahub.api.context import AppSettings, build_context
from researchdatahub.studio.assemble import RequirementPayload
from researchdatahub.studio.models import RouteProposal


def test_context_wires_local_route_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = build_context(
        AppSettings(config_path=Path("configs/defaults.yaml"), storage_root=str(tmp_path / "rdh"))
    )
    captured: dict[str, object] = {}

    def fake_discover(_context: object, request: object) -> list[RouteProposal]:
        captured["request"] = request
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

    monkeypatch.setattr(routing_service, "discover_routes", fake_discover)
    provider = ctx.conversations._route_provider  # type: ignore[attr-defined]
    payload = RequirementPayload.model_validate(PLAN_JSON["plan"])
    routes = provider.candidates(payload)
    assert [route.route_id for route in routes] == ["ncar-era5-https"]
    assert captured["request"] is not None
