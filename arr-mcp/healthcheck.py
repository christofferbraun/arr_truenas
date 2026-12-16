#!/usr/bin/env python3
"""Process healthcheck. The token is read from the environment, not from argv."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request


def main() -> int:
    token = os.environ.get("ARR_MCP_TOKEN", "")
    port = os.environ.get("MCP_PORT", "8000")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/mcp",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=4) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError:
        return 1
    except Exception:
        return 1
    if status != 200 or b"search_movies" not in raw:
        return 1
    if token.encode() and token.encode() in raw:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
