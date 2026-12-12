"""``code`` MCP server: run short Python calculations in a sandbox (ADR 0020, ASI05).

For arithmetic an agent should not do in its head: totals, percentages, statistics over
data it already fetched through other tools. The code gets ``data`` (JSON) and sets
``result``. It cannot reach the network, files, processes or other modules; see
``interlock_tools.sandbox`` for the layers and their limits.
"""

from __future__ import annotations

from typing import Any

import anyio
from mcp.server.mcpserver import MCPServer

from interlock_tools import sandbox
from interlock_tools.serving import build_app, serve

server = MCPServer(
    "code",
    instructions=(
        "Run a short Python calculation. Pass the numbers in `data`; set `result`. "
        "No network, files or imports beyond: " + ", ".join(sandbox.ALLOWED_MODULES) + "."
    ),
)


@server.tool()
async def run_python(code: str, data: Any = None) -> dict[str, Any]:
    """Run ``code`` in a sandbox with ``data`` bound; it must assign ``result``."""
    return await anyio.to_thread.run_sync(sandbox.run, code, data)


app = build_app(server)


def main() -> None:
    serve(app, default_port=9105)


if __name__ == "__main__":
    main()
