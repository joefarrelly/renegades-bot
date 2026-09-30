from collections.abc import Callable

import httpx
import pytest

from bot import wcl_client

EXPIRES_IN = 3600
START = 1000.0


def _serve_tokens(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]
) -> None:
    """Routes get_token()'s HTTP call to `handler` and starts from an empty token cache with a
    clock frozen at START.
    """
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        wcl_client.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    monkeypatch.setattr(wcl_client, "_cached_token", None)
    monkeypatch.setattr(wcl_client, "_cached_token_expires_at", 0.0)
    monkeypatch.setattr(wcl_client, "monotonic", lambda: START)


def _numbered_tokens(
    requests: list[httpx.Request],
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"expires_in": EXPIRES_IN, "access_token": f"token-{len(requests)}"},
        )

    return handler


async def test_get_token_reuses_cached_token(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[httpx.Request] = []
    _serve_tokens(monkeypatch, _numbered_tokens(requests))
    assert await wcl_client.get_token() == "token-1"
    assert await wcl_client.get_token() == "token-1"
    assert len(requests) == 1


async def test_get_token_refetches_near_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[httpx.Request] = []
    _serve_tokens(monkeypatch, _numbered_tokens(requests))
    await wcl_client.get_token()
    refresh_at = START + EXPIRES_IN - wcl_client._TOKEN_EXPIRY_MARGIN_S

    monkeypatch.setattr(wcl_client, "monotonic", lambda: refresh_at - 1)
    assert await wcl_client.get_token() == "token-1"
    monkeypatch.setattr(wcl_client, "monotonic", lambda: refresh_at)
    assert await wcl_client.get_token() == "token-2"
    assert len(requests) == 2


async def test_get_token_does_not_cache_failed_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = [
        httpx.Response(429),
        httpx.Response(200, json={"expires_in": EXPIRES_IN, "access_token": "ok"}),
    ]
    _serve_tokens(monkeypatch, lambda request: responses.pop(0))
    with pytest.raises(httpx.HTTPStatusError):
        await wcl_client.get_token()
    assert await wcl_client.get_token() == "ok"
