import json
import logging
from contextlib import asynccontextmanager

import httpx

from arr_mcp.auth import RedactToken, authorize
from arr_mcp.server import create_app
from tests.conftest import TOKEN, make_settings

PUBLIC = "http://plexrequest.christofferbraun.com"


def test_authorize_bearer_and_path() -> None:
    ok, path = authorize("/mcp", f"Bearer {TOKEN}", TOKEN)
    assert ok and path == "/mcp"
    ok, path = authorize(f"/{TOKEN}/mcp/", None, TOKEN)
    assert ok and path == "/mcp"
    ok, path = authorize("/mcp", None, TOKEN)
    assert not ok
    ok, path = authorize(f"/{TOKEN}/mcp", "Bearer wrong-token-wrong-token-wrong", TOKEN)
    assert not ok
    ok, path = authorize("/mcp", "Basic abc", TOKEN)
    assert not ok


def test_log_filter_redacts_path() -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        "%s %s",
        ("GET", f"/{TOKEN}/mcp"),
        None,
    )
    assert RedactToken(TOKEN).filter(record)
    assert TOKEN not in record.getMessage()
    assert "[redacted]" in record.getMessage()


async def _rpc(
    client: httpx.AsyncClient,
    method: str,
    *,
    token: str | None = None,
    path: str = "/mcp",
    params: dict | None = None,
) -> httpx.Response:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return await client.post(
        path,
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
    )


@asynccontextmanager
async def http_client():
    # Enter and leave the session-manager lifespan in this task. A pytest fixture
    # teardown can resume on another task and trip anyio's cancel scope.
    app = create_app(make_settings())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=PUBLIC) as client:
            yield client


async def test_missing_and_wrong_token_are_401() -> None:
    async with http_client() as http:
        missing = await _rpc(http, "tools/list")
        assert missing.status_code == 401
        assert missing.json() == {"error": "unauthorized"}
        assert TOKEN not in missing.text
        wrong = await _rpc(http, "tools/list", token="not-the-token-not-the-token-xxxx")
        assert wrong.status_code == 401
        assert "WWW-Authenticate" in wrong.headers


async def test_bearer_lists_tools() -> None:
    async with http_client() as http:
        response = await _rpc(http, "tools/list", token=TOKEN)
        assert response.status_code == 200, response.text
        body = response.json()
        names = {tool["name"] for tool in body["result"]["tools"]}
        assert names == {
            "search_movies",
            "search_series",
            "add_movie",
            "add_series",
            "monitor_series_seasons",
            "remove_queue_item",
            "list_releases",
            "get_indexer_status",
            "get_history",
            "grab_release",
            "list_quality_profiles",
            "list_root_folders",
            "get_queue",
            "get_calendar",
            "get_title_status",
        }
        assert TOKEN not in response.text
        search = next(tool for tool in body["result"]["tools"] if tool["name"] == "search_movies")
        assert "TMDB" in search["description"]
        add_series = next(tool for tool in body["result"]["tools"] if tool["name"] == "add_series")
        assert "anime" in add_series["description"]


async def test_path_secret_reaches_mcp_and_wrong_path_does_not() -> None:
    async with http_client() as http:
        allowed = await _rpc(http, "tools/list", path=f"/{TOKEN}/mcp")
        assert allowed.status_code == 200, allowed.text
        assert "search_movies" in allowed.text
        rejected = await _rpc(http, "tools/list", path="/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/mcp")
        assert rejected.status_code == 401


async def test_unknown_host_is_rejected() -> None:
    async with http_client() as http:
        response = await http.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {TOKEN}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "Host": "evil.example",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        assert response.status_code == 421


async def test_initialize_names_the_server() -> None:
    async with http_client() as http:
        response = await _rpc(
            http,
            "initialize",
            token=TOKEN,
            params={
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "curl", "version": "1.0"},
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["result"]["serverInfo"]["name"] == "arr-mcp"
