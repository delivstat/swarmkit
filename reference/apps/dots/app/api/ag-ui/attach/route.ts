import { type NextRequest, NextResponse } from "next/server";

// Proxy POST /api/ag-ui/attach → SwarmKit's POST /api/ag-ui/run/attach.
//
// Reopening a chat whose run is still going (or paused on an approval) streams that run again:
// its tool calls are replayed from the audit log, so the desktop panel is rebuilt, and then it
// is followed to its end. By job id, which the chat keeps; never by thread.

export const runtime = "nodejs";

export async function POST(req: NextRequest): Promise<Response> {
	let body: { jobId?: unknown; threadId?: unknown };
	try {
		body = (await req.json()) as typeof body;
	} catch {
		return NextResponse.json({ error: "invalid_json" }, { status: 400 });
	}
	if (typeof body.jobId !== "string" || !/^[A-Za-z0-9_-]{1,64}$/.test(body.jobId)) {
		return NextResponse.json({ error: "bad_job_id" }, { status: 400 });
	}
	const base = process.env.SWARMKIT_URL ?? "http://127.0.0.1:8000";
	const upstream = await fetch(`${base}/api/ag-ui/run/attach`, {
		method: "POST",
		headers: { "content-type": "application/json", accept: "text/event-stream" },
		body: JSON.stringify({
			jobId: body.jobId,
			threadId: typeof body.threadId === "string" ? body.threadId : undefined,
		}),
	});
	if (!upstream.ok || !upstream.body) {
		return NextResponse.json({ error: "upstream_error" }, { status: upstream.status || 502 });
	}
	return new Response(upstream.body, {
		headers: {
			"content-type": "text/event-stream",
			"cache-control": "no-cache, no-transform",
			connection: "keep-alive",
		},
	});
}
