"""
Run the TraceLens MCP server.

    cd backend
    python -m mcp_server                              # stdio (Claude Desktop / Claude Code)
    python -m mcp_server --transport streamable-http  # HTTP on http://127.0.0.1:8001/mcp
"""

import argparse

from mcp_server.server import build_server


def main() -> None:
    parser = argparse.ArgumentParser(description="TraceLens MCP server")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()

    server = build_server()
    if args.transport == "stdio":
        server.run("stdio")
    else:
        server.run("streamable-http", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
