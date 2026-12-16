"""Small Sonarr and Radarr v3 client. API keys travel only in the X-Api-Key header."""

from __future__ import annotations

from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError


def clip(text: object, limit: int = 500) -> str:
    if not isinstance(text, str) or not text:
        return ""
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


def year_of(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        try:
            if value is None or value == "":
                return None
            value = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
    if value <= 0:
        return None
    return value


def in_library(record: dict[str, Any]) -> bool:
    identifier = record.get("id")
    return isinstance(identifier, int) and identifier > 0


def human_size(num_bytes: object) -> str | None:
    if isinstance(num_bytes, bool) or not isinstance(num_bytes, int) or num_bytes < 0:
        return None
    size = float(num_bytes)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.1f} {unit}"
        size /= 1024
    return None


def _summarize_error(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return clip(response.text, 300) or response.reason_phrase
    messages: list[str] = []
    if isinstance(body, dict):
        for key in ("message", "error", "title"):
            if body.get(key):
                messages.append(str(body[key]))
        body = body.get("errors") or body.get("message") or []
    if isinstance(body, list):
        for item in body:
            if isinstance(item, dict):
                text = item.get("errorMessage") or item.get("message") or item.get("title")
                if text:
                    messages.append(str(text))
            elif item:
                messages.append(str(item))
    summary = "; ".join(messages)
    return clip(summary, 300) or f"HTTP {response.status_code}"


class ArrClient:
    def __init__(
        self,
        name: str,
        base_url: str,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._closed = False
        self._client = client or httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(30.0, connect=10.0),
            headers={"Accept": "application/json"},
        )

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._client.aclose()

    async def get(self, path: str, params: dict[str, Any] | None = None, *, timeout: float | None = None) -> Any:
        return await self._request("GET", path, params=params, timeout=timeout)

    async def post(self, path: str, payload: dict[str, Any]) -> Any:
        return await self._request("POST", path, json=payload)

    async def put(self, path: str, payload: dict[str, Any]) -> Any:
        return await self._request("PUT", path, json=payload)

    async def delete(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return await self._request("DELETE", path, params=params)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        request_timeout = httpx.Timeout(timeout, connect=10.0) if timeout is not None else httpx.USE_CLIENT_DEFAULT
        try:
            response = await self._client.request(
                method,
                path,
                params=params,
                json=json,
                headers={"X-Api-Key": self._api_key},
                timeout=request_timeout,
            )
        except httpx.TimeoutException as exc:
            raise ToolError(f"{self.name} timed out ({self.base_url})") from exc
        except httpx.HTTPError as exc:
            raise ToolError(f"Could not reach {self.name} at {self.base_url}") from exc
        if response.is_success:
            if response.status_code == 204 or not response.content:
                return None
            try:
                return response.json()
            except ValueError as exc:
                raise ToolError(f"{self.name} returned a response that was not JSON") from exc
        raise ToolError(f"{self.name} returned HTTP {response.status_code}: {_summarize_error(response)}")
