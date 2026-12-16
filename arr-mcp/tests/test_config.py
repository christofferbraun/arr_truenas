import pytest

from arr_mcp.config import Settings, SettingsError


def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARR_MCP_TOKEN", "abc123def456abc123def456abc123de")
    monkeypatch.setenv("SONARR_API_KEY", "s" * 32)
    monkeypatch.setenv("RADARR_API_KEY", "r" * 32)


def test_from_env_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    settings = Settings.from_env()
    assert settings.sonarr_url == "http://172.20.0.2:8989"
    assert settings.radarr_url == "http://172.20.0.2:7878"
    assert settings.sonarr_root == "/tv"
    assert settings.sonarr_anime_root == "/anime"
    assert settings.radarr_root == "/movies"
    assert settings.public_host == "plexrequest.christofferbraun.com"
    assert "172.20.0.20:8000" not in settings.allowed_hosts
    assert "172.20.0.20:*" in settings.allowed_hosts
    assert "plexrequest.christofferbraun.com" in settings.allowed_hosts


def test_rejects_placeholder_token(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    monkeypatch.setenv("ARR_MCP_TOKEN", "INSERT_HERE")
    with pytest.raises(SettingsError, match="ARR_MCP_TOKEN"):
        Settings.from_env()


def test_rejects_short_or_low_variety_token(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    monkeypatch.setenv("ARR_MCP_TOKEN", "short")
    with pytest.raises(SettingsError, match="openssl rand -hex 32"):
        Settings.from_env()
    monkeypatch.setenv("ARR_MCP_TOKEN", "a" * 40)
    with pytest.raises(SettingsError, match="variety"):
        Settings.from_env()


def test_rejects_placeholder_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    monkeypatch.setenv("SONARR_API_KEY", "INSERT_HERE")
    with pytest.raises(SettingsError, match="SONARR_API_KEY"):
        Settings.from_env()


def test_rejects_url_with_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    monkeypatch.setenv("SONARR_URL", "http://user:secret@172.20.0.2:8989")
    with pytest.raises(SettingsError, match="SONARR_URL"):
        Settings.from_env()
    monkeypatch.setenv("SONARR_URL", "http://172.20.0.2:8989")
    monkeypatch.setenv("RADARR_URL", "http://172.20.0.2:7878/api?apikey=secret")
    with pytest.raises(SettingsError, match="RADARR_URL"):
        Settings.from_env()
