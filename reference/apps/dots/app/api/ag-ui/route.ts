import { chatBaseId, filesConfig } from "@/lib/chat-files";
import { findDot } from "@/lib/dots.config";
import { currentUser, serveFetch } from "@/lib/serve";
import { type NextRequest, NextResponse } from "next/server";

// Proxy POST /api/ag-ui?dotId=<id> → SwarmKit's POST /api/ag-ui/run.
//
// The body is an AG-UI `RunAgentInput` (threadId, runId, messages, tools, context, state) sent
// by @ag-ui/client's HttpAgent. We rewrite `context.topology` from the Dot config before
// forwarding; everything else is passed through verbatim so the SSE stream SwarmKit emits
// reaches the browser untouched.
//
// Why query param, not body: `HttpAgent` composes the body itself; the Dot id has to ride on
// the URL. The server adds the topology server-side so the browser never names a topology that
// has not been declared in dots.config.ts.
//
// SWARMKIT_URL defaults to http://127.0.0.1:8000 (uvicorn default). The standalone demo points
// it at the mock runtime instead.

export const runtime = "nodejs";

interface AgUiRunInput {
	threadId?: string;
	runId?: string;
	messages?: unknown[];
	tools?: unknown[];
	context?: Record<string, unknown> | unknown[];
	resume?: unknown[];
	state?: Record<string, unknown>;
	forwardedProps?: Record<string, unknown>;
}

export async function POST(req: NextRequest): Promise<Response> {
	const dotId = req.nextUrl.searchParams.get("dotId");
	const dot = dotId ? await findDot(dotId) : undefined;
	if (!dot) return NextResponse.json({ error: "dot_not_found" }, { status: 404 });

	let body: AgUiRunInput;
	try {
		body = (await req.json()) as AgUiRunInput;
	} catch {
		return NextResponse.json({ error: "invalid_json" }, { status: 400 });
	}

	// Space scoping: when the chat happens inside a Space, the client sends ?spaceId=<id>
	// and the proxy threads it into context.correlation_id so every run under this chat
	// groups under one Space-level id in /jobs/history and /audit. See
	// design/details/spaces-pattern.md.
	const spaceId = req.nextUrl.searchParams.get("spaceId");
	const extraContext: Record<string, unknown> = { topology: dot.topology };
	if (spaceId?.trim()) {
		extraContext.correlation_id = `space:${spaceId.trim()}`;
	}

	// AG-UI defines `context` as a list of {description, value}; serve reads a dict (#1200). Keep
	// a dict's keys, and drop list entries until serve reads them.
	// The chat's files: the base is derived here, and overwrites anything the browser sent, so a
	// run's MCP server scoped to `{run.context.kb}` can only ever reach this chat's base.
	if (filesConfig() && dot.files !== false) {
		extraContext.kb = chatBaseId(dot.id, body.threadId ?? `${dot.id}:default`, await currentUser());
	}
	// `kb` is only ever the proxy's: dropped from what the browser sent, files on or off.
	const { kb: _ignored, ...given } =
		body.context && !Array.isArray(body.context) ? body.context : ({} as Record<string, unknown>);
	const forwarded = {
		...body,
		context: { ...given, ...extraContext },
	};

	const upstream = await serveFetch("/api/ag-ui/run", {
		method: "POST",
		headers: { "content-type": "application/json", accept: "text/event-stream" },
		body: JSON.stringify(forwarded),
	});
	if (!upstream.ok || !upstream.body) {
		// Pass serve's reason through: a refused resume says why (already answered, wrong run…).
		const detail = await upstream.text().catch(() => "");
		return NextResponse.json(
			{ error: "upstream_error", status: upstream.status, detail: detail.slice(0, 2000) },
			{ status: upstream.status >= 400 && upstream.status < 500 ? upstream.status : 502 },
		);
	}
	return new Response(upstream.body, {
		headers: {
			"content-type": "text/event-stream",
			"cache-control": "no-cache, no-transform",
			connection: "keep-alive",
		},
	});
}
