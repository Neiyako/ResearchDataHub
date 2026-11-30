"""CLI 与 MCP 入口的数据源隔离：一个源缺凭据不能拖垮其它源。

回归背景：Web API 已按源加载，但 CLI（``rdh source list`` / ``plan create``）与
MCP 上下文仍走全有或全无的 ``load_sources``——CDS 的 ``env:CDSAPI_KEY`` 未设置时
整份配置被丢弃，NCAR 也随之被 Agent 报成"未配置"。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from researchdatahub.cli.main import app
from researchdatahub.interfaces.mcp.context import _load_sources_config
from researchdatahub.interfaces.mcp.tools.catalog_tools import _configuration_note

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
    datasets: [era5-pressure-levels]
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
"""


def _write_sources(tmp_path: Path) -> Path:
    path = tmp_path / "sources.yaml"
    path.write_text(_SOURCES_YAML, encoding="utf-8")
    return path


def test_source_list_keeps_ncar_when_cds_credentials_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(CDS_VAR, raising=False)
    path = _write_sources(tmp_path)

    result = CliRunner().invoke(
        app,
        ["source", "list", "--sources", str(path)],
        env={"COLUMNS": "240", "TERM": "dumb", "NO_COLOR": "1"},
    )

    assert result.exit_code == 0, result.output
    assert "ncar" in result.output
    # 失败的源必须单独占一行并点名缺失的变量，而不是让整份配置消失。
    assert "cds" in result.output
    assert CDS_VAR in result.output
    assert "加载失败" in result.output


def test_mcp_context_keeps_ncar_when_cds_credentials_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(CDS_VAR, raising=False)
    path = _write_sources(tmp_path)

    loaded = _load_sources_config(path)

    assert loaded is not None
    assert loaded.error is None
    assert loaded.config is not None
    assert set(loaded.config.sources) == {"ncar"}
    assert set(loaded.errors) == {"cds"}
    assert CDS_VAR in loaded.errors["cds"]


def test_mcp_tool_note_reports_degraded_source_without_hiding_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(CDS_VAR, raising=False)
    path = _write_sources(tmp_path)
    loaded = _load_sources_config(path)
    assert loaded is not None
    assert loaded.config is not None

    context = SimpleNamespace(
        sources_config=loaded.config, sources_errors=dict(loaded.errors)
    )
    note = _configuration_note(context)

    assert note is not None
    assert "cds" in note
    assert CDS_VAR in note
    assert "unaffected" in note
