"""Run the MCP server."""

from __future__ import annotations

import logging
import sys

import uvicorn

from arr_mcp.auth import install_log_redaction
from arr_mcp.config import Settings, SettingsError
from arr_mcp.server import create_app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    try:
        settings = Settings.from_env()
    except SettingsError as exc:
        print(f"arr-mcp: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    install_log_redaction(settings.token)
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_level="info",
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
