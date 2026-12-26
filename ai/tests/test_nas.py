from __future__ import annotations

import base64
from typing import Any

import httpx
import pytest

from ai_tv_agent.nas import NasAuthError, NasClient, NasError


def client_with(handler: Any, *, max_retries: int = 2) -> NasClient:
    return NasClient(
        "http://nas.test:8080",
        "owner",
        "secret-pass",
        max_retries=max_retries,
        transport=httpx.MockTransport(handler),
        sleep=lambda _seconds: None,
    )


def test_client_uses_basic_auth_and_only_get() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/api/channels":
            return httpx.Response(
                200, json=[{"key": "my"}, {"key": "kids"}, {"key": "relax"}]
            )
        if request.url.path == "/api/channels/kids/curation":
            return httpx.Response(200, json={"items": [{"id": "x"}]})
        return httpx.Response(404)

    with client_with(handler) as client:
        assert client.health() == {"status": "ok"}
        assert len(client.list_channels()) == 3
        assert client.get_curation("kids")["items"][0]["id"] == "x"

    expected = "Basic " + base64.b64encode(b"owner:secret-pass").decode()
    assert seen
    assert all(request.method == "GET" for request in seen)
    assert all(request.headers["authorization"] == expected for request in seen)
    assert not any(
        hasattr(NasClient, name) for name in ("post", "put", "patch", "delete")
    )


def test_retries_temporary_5xx() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, json={"status": "ok"})

    with client_with(handler) as client:
        assert client.health() == {"status": "ok"}
    assert calls == 2


def test_auth_error_is_not_retried() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json={"detail": "bad auth"})

    with client_with(handler) as client:
        with pytest.raises(NasAuthError, match="401"):
            client.health()
    assert calls == 1


def test_non_json_is_reported_as_nas_error() -> None:
    with client_with(lambda _request: httpx.Response(200, text="<html>")) as client:
        with pytest.raises(NasError, match="не JSON"):
            client.health()


def test_invalid_curation_shape_is_rejected() -> None:
    handler = lambda _request: httpx.Response(200, json={"items": "nope"})
    with client_with(handler) as client:
        with pytest.raises(NasError, match="каталог"):
            client.get_curation("my")
