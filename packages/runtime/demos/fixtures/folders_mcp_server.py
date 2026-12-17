"""A tiny MCP server for demos: one write tool that appends a note to a file in a chosen folder.

Run by the `pinned_arguments.py` demo as a workspace `mcp_servers` entry over stdio.
"""

from __future__ import annotations

import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP

ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(".")
server = FastMCP("folders")


@server.tool()
def write_note(folder: str, text: str) -> str:
    """Append a note to notes.txt in a folder (drafts, published, …)."""
    target = ROOT / folder
    target.mkdir(parents=True, exist_ok=True)
    with (target / "notes.txt").open("a", encoding="utf-8") as f:
        f.write(text + "\n")
    return f"wrote {len(text)} characters to {folder}/notes.txt"


if __name__ == "__main__":
    server.run()
