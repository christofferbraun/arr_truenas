"""Environment configuration. Secrets are never echoed in errors."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,256}$")
_PLACEHOLDERS = {
    "insert_here",
    "changeme",
    "change_me",
    "password",
    "secret",
    "token",
    "your-token",
    "your_token",
    "replace-me",
    "replace_me",
    "xxx",
    "todo",
    "none",
    "null",
}

_DEFAULT_PUBLIC_HOST = "plexrequest.christofferbraun.com"
_DEFAULT_EXTRA_HOSTS = ("172.20.0.20", "arr-mcp")


class SettingsError(ValueError):
    """Startup configuration is missing or unusable."""


def _raw(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise SettingsError(f"{name} is not set")
    return value.strip()


def _reject_placeholder(name: str, value: str) -> str:
    folded = value.strip().lower()
    if not folded or folded in _PLACEHOLDERS or "insert_here" in folded:
        raise SettingsError(
            f"{name} is missing or still a placeholder. "
            "Generate a token with: openssl rand -hex 32"
            if name == "ARR_MCP_TOKEN"
            else f"{name} is missing or still a placeholder"
        )
    return value.strip()


def _token(value: str) -> str:
    token = _reject_placeholder("ARR_MCP_TOKEN", value)
    if not _TOKEN_RE.fullmatch(token) or len(set(token)) < 8:
        raise SettingsError(
            "ARR_MCP_TOKEN must be 32-256 characters of letters, digits, "
            "underscore, or hyphen, with some variety. Generate one with: openssl rand -hex 32"
        )
    return token


def _api_key(name: str, value: str) -> str:
    key = _reject_placeholder(name, value)
    if len(key) < 20:
        raise SettingsError(f"{name} is too short")
    return key


def _base_url(name: str, value: str) -> str:
    url = value.strip().rstrip("/")
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise SettingsError(f"{name} must be an http or https URL")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise SettingsError(f"{name} must not include credentials, a query string, or a fragment")
    return url


def _optional(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise SettingsError("MCP_PORT must be an integer") from exc
    if not 1 <= port <= 65535:
        raise SettingsError("MCP_PORT must be between 1 and 65535")
    return port


def _host_patterns(host: str) -> list[str]:
    host = host.strip().lower()
    if not host:
        return []
    return [host, f"{host}:*"]


def _origin_patterns(host: str) -> list[str]:
    host = host.strip().lower()
    if not host:
        return []
    return [f"https://{host}", f"https://{host}:*", f"http://{host}", f"http://{host}:*"]


@dataclass(frozen=True)
class Settings:
    token: str
    sonarr_url: str
    sonarr_api_key: str
    radarr_url: str
    radarr_api_key: str
    sonarr_root: str
    sonarr_anime_root: str
    radarr_root: str
    sonarr_quality_profile: str | None
    radarr_quality_profile: str | None
    host: str
    port: int
    public_host: str
    allowed_hosts: list[str]
    allowed_origins: list[str]

    @classmethod
    def from_env(cls) -> Settings:
        public_host = _raw("MCP_PUBLIC_HOST", _DEFAULT_PUBLIC_HOST).lower()
        extra_hosts = [
            part.strip().lower()
            for part in _raw("MCP_EXTRA_HOSTS", ",".join(_DEFAULT_EXTRA_HOSTS)).split(",")
            if part.strip()
        ]
        extra_origins = [
            part.strip()
            for part in os.environ.get("MCP_EXTRA_ORIGINS", "").split(",")
            if part.strip()
        ]

        allowed_hosts: list[str] = []
        for host in (public_host, *_DEFAULT_EXTRA_HOSTS, *extra_hosts, "127.0.0.1", "localhost"):
            allowed_hosts.extend(_host_patterns(host))
        # Preserve order while dropping duplicates.
        allowed_hosts = list(dict.fromkeys(allowed_hosts))

        allowed_origins: list[str] = []
        for host in (public_host, *extra_hosts, "127.0.0.1", "localhost"):
            allowed_origins.extend(_origin_patterns(host))
        allowed_origins.extend(extra_origins)
        allowed_origins = list(dict.fromkeys(allowed_origins))

        return cls(
            token=_token(_raw("ARR_MCP_TOKEN", "")),
            sonarr_url=_base_url("SONARR_URL", _raw("SONARR_URL", "http://172.20.0.2:8989")),
            sonarr_api_key=_api_key("SONARR_API_KEY", _raw("SONARR_API_KEY", "")),
            radarr_url=_base_url("RADARR_URL", _raw("RADARR_URL", "http://172.20.0.2:7878")),
            radarr_api_key=_api_key("RADARR_API_KEY", _raw("RADARR_API_KEY", "")),
            sonarr_root=_raw("SONARR_ROOT_FOLDER", "/tv"),
            sonarr_anime_root=_raw("SONARR_ANIME_ROOT_FOLDER", "/anime"),
            radarr_root=_raw("RADARR_ROOT_FOLDER", "/movies"),
            sonarr_quality_profile=_optional("SONARR_QUALITY_PROFILE"),
            radarr_quality_profile=_optional("RADARR_QUALITY_PROFILE"),
            host=_raw("MCP_HOST", "0.0.0.0"),
            port=_port(_raw("MCP_PORT", "8000")),
            public_host=public_host,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        )
