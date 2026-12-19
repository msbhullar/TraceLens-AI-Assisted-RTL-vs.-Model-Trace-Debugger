"""TraceLens MCP server: the deterministic engine exposed as read-only MCP tools."""

from .server import build_server

__all__ = ["build_server"]
