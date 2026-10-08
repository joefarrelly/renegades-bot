from collections.abc import Callable

import httpx
import pytest

from bot import wcl_client

EXPIRES_IN = 3600
# Captured before _serve_tokens patches httpx.AsyncClient for get_token's own calls.
_RealAsyncClient = httpx.AsyncClient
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
    monkeypatch.setattr(wcl_client, "_rejected_token", None)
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


def _graphql_client(
    graphql_requests: list[httpx.Request], accepted_tokens: set[str]
) -> httpx.AsyncClient:
    """A client for graphql()'s own calls: 200 for a Bearer token in accepted_tokens, else 401."""

    def handler(request: httpx.Request) -> httpx.Response:
        graphql_requests.append(request)
        token = request.headers["Authorization"].removeprefix("Bearer ")
        if token not in accepted_tokens:
            return httpx.Response(401)
        return httpx.Response(200, json={"data": {"ok": token}})

    return _RealAsyncClient(transport=httpx.MockTransport(handler))


def _bearer(request: httpx.Request) -> str:
    return request.headers["Authorization"].removeprefix("Bearer ")


async def test_graphql_refreshes_rejected_token_and_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token_requests: list[httpx.Request] = []
    _serve_tokens(monkeypatch, _numbered_tokens(token_requests))
    stale = await wcl_client.get_token()
    graphql_requests: list[httpx.Request] = []
    async with _graphql_client(graphql_requests, {"token-2"}) as client:
        assert await wcl_client.graphql(client, stale, "q", {}) == {"ok": "token-2"}
    assert [_bearer(r) for r in graphql_requests] == ["token-1", "token-2"]
    assert len(token_requests) == 2
    assert await wcl_client.get_token() == "token-2"


async def test_graphql_swaps_already_rejected_token_without_another_401(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token_requests: list[httpx.Request] = []
    _serve_tokens(monkeypatch, _numbered_tokens(token_requests))
    stale = await wcl_client.get_token()
    graphql_requests: list[httpx.Request] = []
    async with _graphql_client(graphql_requests, {"token-2"}) as client:
        await wcl_client.graphql(client, stale, "q", {})
        await wcl_client.graphql(client, stale, "q", {})
    assert [_bearer(r) for r in graphql_requests] == ["token-1", "token-2", "token-2"]
    assert len(token_requests) == 2


async def test_graphql_raises_when_fresh_token_is_also_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token_requests: list[httpx.Request] = []
    _serve_tokens(monkeypatch, _numbered_tokens(token_requests))
    stale = await wcl_client.get_token()
    graphql_requests: list[httpx.Request] = []
    async with _graphql_client(graphql_requests, set()) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await wcl_client.graphql(client, stale, "q", {})
    assert len(graphql_requests) == 2


async def test_graphql_keeps_accepted_token(monkeypatch: pytest.MonkeyPatch) -> None:
    token_requests: list[httpx.Request] = []
    _serve_tokens(monkeypatch, _numbered_tokens(token_requests))
    token = await wcl_client.get_token()
    graphql_requests: list[httpx.Request] = []
    async with _graphql_client(graphql_requests, {"token-1"}) as client:
        assert await wcl_client.graphql(client, token, "q", {}) == {"ok": "token-1"}
    assert len(graphql_requests) == 1
    assert len(token_requests) == 1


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
