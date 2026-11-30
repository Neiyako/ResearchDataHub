"""数据源配置的环境隔离：一个源缺凭据不能拖垮其它源。

回归背景：CDS 的 ``env:CDSAPI_KEY`` 未设置时，整份 ``sources.yaml`` 加载失败，
NCAR 也随之不可用、健康检查 ``sources_ready=false``、页面整段提示"不联通"，
对话里的 agent 也会把"一个源没配好"说成"全都不能下载"。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from researchdatahub.api.app import create_app
from researchdatahub.api.context import AppSettings, build_context
from researchdatahub.api.toolbox import LocalToolbox
from researchdatahub.config.loader import load_sources_isolated

CDS_VAR = "RDH_TEST_CDS_KEY"

_SOURCES_YAML = f"""
sources:
  ncar:
    provider: NSF NCAR RDA
    display_name: NCAR
    adapter: rda
    implemented: true
    transports:
      - route: https
        adapter: https
        implemented: true
  cds:
    provider: Copernicus CDS
    display_name: CDS
    adapter: cds
    implemented: true
    transports:
      - route: cds_api
        adapter: cds_api
        implemented: true
    credentials:
      url: https://cds.climate.copernicus.eu/api
      key: env:{CDS_VAR}
  local:
    provider: Local
    display_name: Local
    adapter: local
    implemented: false
    enabled: false
    transports:
      - route: local
        adapter: local
    credentials:
      key: env:RDH_TEST_UNUSED_KEY
"""


@pytest.fixture
def sources_path(tmp_path: Path) -> Path:
    path = tmp_path / "sources.yaml"
    path.write_text(_SOURCES_YAML, encoding="utf-8")
    return path


def _context(tmp_path: Path, sources_path: Path):
    return build_context(
        AppSettings(
            config_path=Path("configs/defaults.yaml"),
            sources_path=sources_path,
            storage_root=str(tmp_path / "rdh"),
            ai_home=tmp_path / "rdh",
        )
    )


def test_missing_source_credentials_only_disable_that_source(
    tmp_path: Path, sources_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(CDS_VAR, raising=False)
    monkeypatch.delenv("RDH_TEST_UNUSED_KEY", raising=False)

    ctx = _context(tmp_path, sources_path)

    assert ctx.sources_config is not None
    assert set(ctx.sources_config.sources) == {"ncar"}
    assert ctx.sources_error is None
    assert set(ctx.sources_errors) == {"cds"}
    assert CDS_VAR in ctx.sources_errors["cds"]
    # 停用的源不参与展开：它缺的变量不应出现在任何错误里。
    assert "local" not in ctx.sources_errors
    runtime = ctx.describe()
    assert runtime["sources_ready"] is True
    assert runtime["sources_degraded"] == ["cds"]


def test_health_and_sources_api_report_degraded_source(
    tmp_path: Path, sources_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(CDS_VAR, raising=False)
    client = TestClient(
        create_app(context=_context(tmp_path, sources_path), require_local_key=False)
    )

    health = client.get("/api/health").json()
    assert health["runtime"]["sources_ready"] is True
    assert health["runtime"]["sources_degraded"] == ["cds"]

    sources = client.get("/api/sources").json()
    assert sources["ready"] is True
    assert sources["error"] is None
    assert set(sources["config_errors"]) == {"cds"}
    by_id = {item["source_id"]: item for item in sources["sources"]}
    assert by_id["ncar"]["config_error"] is None
    assert by_id["cds"]["config_error"]

    setup = client.get("/api/sources/setup").json()
    states = {item["source_id"]: item["status"] for item in setup["sources"]}
    assert states["ncar"] == "CONFIGURED"
    assert states["cds"] == "CONFIG_ERROR"
    assert set(setup["config_errors"]) == {"cds"}


def test_agent_tool_sees_per_source_status(
    tmp_path: Path, sources_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(CDS_VAR, raising=False)
    ctx = _context(tmp_path, sources_path)

    result = LocalToolbox(ctx).run("list_data_sources", {})
    assert result["ok"] is True
    data = result["data"]
    presets = {item["source_id"]: item for item in data["presets"]}
    assert presets["ncar"]["status"] == "CONFIGURED"
    assert presets["cds"]["status"] == "CONFIG_ERROR"
    assert set(data["config_errors"]) == {"cds"}


def test_full_configuration_clears_errors(
    tmp_path: Path, sources_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CDS_VAR, "dummy-token")
    ctx = _context(tmp_path, sources_path)

    assert ctx.sources_config is not None
    assert set(ctx.sources_config.sources) == {"ncar", "cds"}
    assert ctx.sources_errors == {}


def test_all_sources_failing_is_still_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(CDS_VAR, raising=False)
    path = tmp_path / "only-cds.yaml"
    path.write_text(
        f"""
sources:
  cds:
    provider: Copernicus CDS
    display_name: CDS
    adapter: cds
    transports:
      - route: cds_api
        adapter: cds_api
    credentials:
      key: env:{CDS_VAR}
""",
        encoding="utf-8",
    )
    result = load_sources_isolated(path)
    assert result.config is None
    assert result.error is not None
    assert set(result.errors) == {"cds"}


def test_file_level_error_is_not_hidden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("sources: [not-a-mapping]\n", encoding="utf-8")
    result = load_sources_isolated(bad)
    assert result.config is None
    assert result.error is not None
    assert result.errors == {}
