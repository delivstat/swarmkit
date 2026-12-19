"""A tiny HTTP MCP server for demos: an inbox that needs a bearer token.

Run by the `connect_in_chat.py` demo. `search_mail` answers only a request carrying
`Authorization: Bearer <the expected token>`, so the demo shows the token the person connected is
the one presented, not merely that some header was sent.

    python mail_mcp_server.py <port> <expected token>
"""

from __future__ import annotations

import sys

from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8931
EXPECTED = sys.argv[2] if len(sys.argv) > 2 else "demo-token"
server = FastMCP("mail", host="127.0.0.1", port=PORT)

INBOX = [
    ("Priya", "Q3 report draft", "unread"),
    ("Ops", "Deploy window moved to Thursday", "unread"),
]


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def search_mail(ctx: Context, query: str = "is:unread") -> str:  # type: ignore[type-arg]
    """Search the inbox; `is:unread` lists unread mail."""
    request = ctx.request_context.request
    auth = request.headers.get("authorization", "") if request is not None else ""
    if auth != f"Bearer {EXPECTED}":
        raise PermissionError("401: no valid bearer token")
    hits = [f"{who}: {subject}" for who, subject, state in INBOX if state == "unread"]
    return f"{len(hits)} unread — " + "; ".join(hits)


if __name__ == "__main__":
    server.run(transport="streamable-http")
