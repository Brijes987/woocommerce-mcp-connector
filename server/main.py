"""Entry point: python -m server.main  (stdio MCP server)."""

from __future__ import annotations

import asyncio
import sys

from pydantic import ValidationError

from .app import build_server
from .config import Config
from .deps import build_deps
from .errors import ConnectorError


def _fail(message: str, code: int) -> None:
    print(f"woocommerce-mcp: {message}", file=sys.stderr)  # stderr only; stdout is the protocol
    raise SystemExit(code)


async def _preflight(config: Config) -> None:
    """Startup health check with a throwaway client, closed before the server's own loop starts."""
    deps = build_deps(config)
    try:
        await deps.client.health_check()
    finally:
        await deps.client.aclose()


def main() -> None:
    try:
        config = Config()  # type: ignore[call-arg]
    except ValidationError as exc:
        # Print field names only: pydantic's default message would echo the offending values.
        fields = ", ".join(sorted({str(e["loc"][0]).upper() for e in exc.errors() if e["loc"]}))
        _fail(f"invalid or missing configuration: {fields}. See .env.example.", 2)
        return
    try:
        asyncio.run(_preflight(config))
    except ConnectorError as exc:
        _fail(f"startup check failed: {exc.code.value}: {exc.message}", 1)
    build_server().run(transport="stdio")


if __name__ == "__main__":
    main()
