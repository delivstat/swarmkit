"""A tiny MCP server for demos: append a note to a file in a chosen folder, and read it back.

Run by the `pinned_arguments.py` and `result_cache_scope.py` demos as a workspace `mcp_servers`
entry over stdio.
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


@server.tool()
def read_notes(folder: str) -> str:
    """The notes in a folder's notes.txt, or "(none)"."""
    target = ROOT / folder / "notes.txt"
    return target.read_text(encoding="utf-8").strip() if target.exists() else "(none)"


if __name__ == "__main__":
    server.run()
