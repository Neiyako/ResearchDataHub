"""Provider JSON 读取的响应上限与总预算：不把超大/慢速响应整块读进内存。"""

from __future__ import annotations

import json

import httpx
import pytest
from tests.unit.test_providers.conftest import LocalHttpServer, Response

from researchdatahub.core.errors import MetadataError, RetryableTransportError
from researchdatahub.providers._http import request_json


def test_oversized_json_response_is_rejected(
    httpserver: LocalHttpServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("researchdatahub.providers._http.MAX_JSON_RESPONSE_BYTES", 1024)
    httpserver.add(
        "GET",
        "/huge",
        Response.json({"data": "x" * 4096}),
    )
    client = httpx.Client(base_url=httpserver.url, timeout=5.0, trust_env=False)
    try:
        with pytest.raises(MetadataError, match="exceeded 1024 bytes"):
            request_json(client, url="/huge", provider="unit-test")
    finally:
        client.close()


def test_total_deadline_is_enforced(
    httpserver: LocalHttpServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("researchdatahub.providers._http._total_deadline", lambda _client: 0.0)
    httpserver.add("GET", "/slow", Response.json({"ok": True}))
    client = httpx.Client(base_url=httpserver.url, timeout=5.0, trust_env=False)
    try:
        with pytest.raises(RetryableTransportError, match="total deadline"):
            request_json(client, url="/slow", provider="unit-test")
    finally:
        client.close()


def test_normal_json_is_parsed(httpserver: LocalHttpServer) -> None:
    httpserver.add("GET", "/ok", Response.json({"value": 42}))
    client = httpx.Client(base_url=httpserver.url, timeout=5.0, trust_env=False)
    try:
        assert request_json(client, url="/ok", provider="unit-test") == {"value": 42}
    finally:
        client.close()


def test_retry_after_is_still_reported(httpserver: LocalHttpServer) -> None:
    httpserver.add(
        "GET",
        "/busy",
        Response(
            status=429,
            body=json.dumps({"error": "busy"}).encode(),
            headers={"Content-Type": "application/json", "Retry-After": "7"},
        ),
    )
    client = httpx.Client(base_url=httpserver.url, timeout=5.0, trust_env=False)
    try:
        with pytest.raises(RetryableTransportError) as info:
            request_json(client, url="/busy", provider="unit-test")
    finally:
        client.close()
    assert info.value.retry_after_seconds == 7.0
