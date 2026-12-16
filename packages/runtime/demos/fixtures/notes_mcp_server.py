"""A tiny MCP server for demos: one write tool that appends a line to a notes file.

Run by the `strict_tier_approval.py` demo as a workspace `mcp_servers` entry over stdio.
"""

from __future__ import annotations

import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP

NOTES = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("notes.txt")
server = FastMCP("notes")


@server.tool()
def append_note(text: str) -> str:
    """Append one line to the notes file."""
    with NOTES.open("a", encoding="utf-8") as f:
        f.write(text + "\n")
    return f"appended {len(text)} characters"


if __name__ == "__main__":
    server.run()
