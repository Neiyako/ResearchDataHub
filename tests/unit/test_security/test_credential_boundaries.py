"""凭证边界负向测试：日志、异常信封、API 响应、SQLite 都不得出现明文。"""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.unit.test_mcp.conftest import REQUEST_DOCUMENT, Harness

from researchdatahub.api.app import create_app
from researchdatahub.api.context import AppSettings, build_context
from researchdatahub.core.errors import CredentialError
from researchdatahub.core.redaction import (
    REDACTED,
    SecretRedactingFilter,
    SecretRedactingFormatter,
)
from researchdatahub.interfaces.mcp.errors import error_from_exception
from researchdatahub.interfaces.mcp.server import call_tool

SECRETS = {
    "CDSAPI_KEY": "cds-sentinel-0123456789",  # pragma: allowlist secret
    "CDSE_TOKEN": "cdse-sentinel-0123456789",  # pragma: allowlist secret
    "EARTHDATA_TOKEN": "earthdata-sentinel-0123456789",  # pragma: allowlist secret
}

_SOURCES_YAML = """
sources:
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
      key: env:CDSAPI_KEY
  ncar:
    provider: NSF NCAR RDA
    display_name: NCAR
    adapter: rda
    implemented: true
    transports:
      - route: https
        adapter: https
        implemented: true
    credentials:
      key: env:EARTHDATA_TOKEN
      token: env:CDSE_TOKEN
"""


@pytest.fixture
def sentinel_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    return SECRETS


def _sources_file(tmp_path: Path) -> Path:
    path = tmp_path / "sources.yaml"
    path.write_text(_SOURCES_YAML, encoding="utf-8")
    return path


def test_logging_formatter_redacts_messages_and_tracebacks(sentinel_env: dict[str, str]) -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(SecretRedactingFormatter("%(message)s"))
    handler.addFilter(SecretRedactingFilter())
    logger = logging.getLogger("rdh.test.credential_redaction")
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    try:
        raise RuntimeError(f"upstream rejected {sentinel_env['CDSE_TOKEN']}")
    except RuntimeError:
        logger.exception("request failed with key=%s", sentinel_env["CDSAPI_KEY"])

    text = stream.getvalue()
    for value in sentinel_env.values():
        assert value not in text
    assert REDACTED in text


def test_mcp_error_envelope_redacts_message_and_detail(
    sentinel_env: dict[str, str],
) -> None:
    token = sentinel_env["CDSAPI_KEY"]
    error = CredentialError(
        f"credentials rejected: {token}",
        detail={"api_key": token, "nested": {"message": f"value={token}"}},
    )
    payload = error_from_exception(error)
    text = json.dumps(payload, ensure_ascii=False)
    assert token not in text
    assert payload["code"] == "source_unavailable"
    assert payload["retryable"] is False


def test_api_responses_never_contain_credential_values(
    tmp_path: Path, sentinel_env: dict[str, str]
) -> None:
    context = build_context(
        AppSettings(
            config_path=Path("configs/defaults.yaml"),
            sources_path=_sources_file(tmp_path),
            storage_root=str(tmp_path / "rdh"),
            ai_home=tmp_path / "rdh",
        )
    )
    assert context.sources_config is not None
    client = TestClient(create_app(context=context, require_local_key=False))
    for path in ("/api/health", "/api/sources", "/api/sources/setup"):
        body = client.get(path).text
        for value in sentinel_env.values():
            assert value not in body, f"{path} leaked a credential"
    # 结构化对象同样不显示明文（SecretStr）。
    dumped = context.sources_config.model_dump_json()
    for value in sentinel_env.values():
        assert value not in dumped


def test_credentials_never_reach_sqlite(
    tmp_path: Path, sentinel_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path)
    try:
        harness.add_source(
            [harness.make_asset(http_path="/data/a.nc", body=b"CDF\x01payload", file_name="a.nc")]
        )
        context = harness.context()
        sources = build_context(
            AppSettings(
                config_path=Path("configs/defaults.yaml"),
                sources_path=_sources_file(tmp_path),
                storage_root=str(tmp_path / "state"),
                ai_home=tmp_path / "state",
            )
        ).sources_config
        context.sources_config = sources
        created = call_tool(context, "create_execution_plan", {"request": dict(REQUEST_DOCUMENT)})
        assert created["ok"] is True, created
        raw = harness.db_target.db_path.read_bytes()
        for value in sentinel_env.values():
            assert value.encode() not in raw
    finally:
        harness.close()
