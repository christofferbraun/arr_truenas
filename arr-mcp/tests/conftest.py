"""Shared fixtures. Tokens and API keys here are fixtures, not real secrets."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from arr_mcp.arr import ArrClient
from arr_mcp.config import Settings

TOKEN = "a" * 8 + "b" * 8 + "c" * 8 + "d" * 8
SONARR_KEY = "s" * 32
RADARR_KEY = "r" * 32


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "token": TOKEN,
        "sonarr_url": "http://sonarr.test",
        "sonarr_api_key": SONARR_KEY,
        "radarr_url": "http://radarr.test",
        "radarr_api_key": RADARR_KEY,
        "sonarr_root": "/tv",
        "sonarr_anime_root": "/anime",
        "radarr_root": "/movies",
        "sonarr_quality_profile": None,
        "radarr_quality_profile": None,
        "host": "0.0.0.0",
        "port": 8000,
        "public_host": "plexrequest.christofferbraun.com",
        "allowed_hosts": [
            "plexrequest.christofferbraun.com",
            "plexrequest.christofferbraun.com:*",
            "172.20.0.20",
            "172.20.0.20:*",
            "127.0.0.1",
            "127.0.0.1:*",
            "localhost",
            "localhost:*",
            "arr-mcp",
            "arr-mcp:*",
        ],
        "allowed_origins": [
            "https://plexrequest.christofferbraun.com",
            "http://127.0.0.1:*",
            "http://localhost:*",
            "http://172.20.0.20:*",
        ],
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


class Recorder:
    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._handler = handler

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return self._handler(request)

        return httpx.MockTransport(handle)


def client_for(base_url: str, recorder: Recorder) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=base_url, transport=recorder.transport())


def arr_client(name: str, base_url: str, api_key: str, recorder: Recorder) -> ArrClient:
    return ArrClient(name, base_url, api_key, client=client_for(base_url, recorder))


@pytest.fixture
def settings() -> Settings:
    return make_settings()
