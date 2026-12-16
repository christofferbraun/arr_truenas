"""Bearer-token gate, with a URL-path fallback for clients that cannot set headers.

The path form is checked with the same constant-time compare as the header. A
request that sends a wrong Authorization header is rejected even when the path
also carries the token, so a leaked URL cannot be mixed with a bad header.
"""

from __future__ import annotations

import logging
import secrets
from urllib.parse import unquote

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger("arr_mcp.auth")

_MCP_PATH = "/mcp"


def _equals(provided: str, expected: str) -> bool:
    if len(provided) != len(expected):
        secrets.compare_digest(expected, expected)
        return False
    return secrets.compare_digest(provided, expected)


def parse_bearer(header: str | None) -> str | None:
    """Return the bearer token, or None when the header is absent or not Bearer."""
    if header is None:
        return None
    scheme, separator, rest = header.strip().partition(" ")
    if not separator or scheme.lower() != "bearer":
        return None
    token = rest.strip()
    if not token or any(char.isspace() for char in token):
        return None
    return token


def _strip_token_prefix(path: str, token: str) -> tuple[bool, str]:
    parts = path.split("/")
    if len(parts) < 2 or parts[0] != "" or not parts[1]:
        return False, path
    segment = unquote(parts[1])
    if not _equals(segment, token):
        return False, path
    rest = "/".join(parts[2:])
    return True, "/" + rest if rest else "/"


def _normalize(path: str) -> str:
    if path == "/mcp/":
        return _MCP_PATH
    return path


def authorize(path: str, authorization: str | None, token: str) -> tuple[bool, str]:
    """Return whether the request is authenticated and the path the app should see.

    Header and path token are the same secret. When the first path segment matches,
    it is removed so the MCP route stays `/mcp`.
    """
    header_present = bool(authorization and authorization.strip())
    bearer = parse_bearer(authorization)
    bearer_ok = bearer is not None and _equals(bearer, token)
    if bearer is None:
        _equals(token, token)
    prefixed, rewritten = _strip_token_prefix(path, token)
    if header_present and not bearer_ok:
        return False, path
    if not bearer_ok and not prefixed:
        return False, path
    return True, _normalize(rewritten if prefixed else path)


class RedactToken(logging.Filter):
    """Remove the bearer token from log records. Uvicorn logs the request path."""

    def __init__(self, token: str) -> None:
        super().__init__()
        self._token = token

    def filter(self, record: logging.LogRecord) -> bool:
        token = self._token
        if not token:
            return True
        if isinstance(record.msg, str) and token in record.msg:
            record.msg = record.msg.replace(token, "[redacted]")
        record.args = _redact_args(record.args, token)
        return True


def _redact_args(args: object, token: str) -> object:
    if isinstance(args, tuple):
        return tuple(_redact_value(item, token) for item in args)
    if isinstance(args, dict):
        return {key: _redact_value(value, token) for key, value in args.items()}
    return args


def _redact_value(value: object, token: str) -> object:
    if isinstance(value, str) and token in value:
        return value.replace(token, "[redacted]")
    return value


def install_log_redaction(token: str) -> None:
    redactor = RedactToken(token)
    for name in ("", "uvicorn", "uvicorn.access", "uvicorn.error", "arr_mcp", "arr_mcp.auth"):
        logging.getLogger(name).addFilter(redactor)


class BearerOrPathTokenMiddleware:
    """Require the shared token on every HTTP request. Forwards lifespan and other scopes."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        ok, new_path = authorize(scope.get("path", ""), headers.get("authorization"), self.token)
        if not ok:
            logger.info("rejected unauthenticated %s", scope.get("method", ""))
            response = JSONResponse(
                {"error": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="arr-mcp", charset="UTF-8"'},
            )
            await response(scope, receive, send)
            return

        if new_path != scope.get("path"):
            scope = dict(scope)
            scope["path"] = new_path
            scope["raw_path"] = new_path.encode("ascii", "ignore")
        await self.app(scope, receive, send)
