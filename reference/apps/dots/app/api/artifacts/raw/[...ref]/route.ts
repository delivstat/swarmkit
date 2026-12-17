import { type NextRequest, NextResponse } from "next/server";

// Proxy GET /api/artifacts/raw/<ref> → SwarmKit's GET /api/artifacts/raw/<ref>.
//
// A desktop action's screenshot reaches the chat as an AG-UI `image` part whose URL is this path
// on serve (runtime 1.281.0). The browser loads it from this app, under the session, and this
// route fetches it server-side, so serve is never exposed to the browser. Same path on both
// sides, so the URL in the event works unchanged.

export const runtime = "nodejs";

export async function GET(
	_req: NextRequest,
	{ params }: { params: Promise<{ ref: string[] }> },
): Promise<Response> {
	const { ref } = await params;
	const path = ref.map(encodeURIComponent).join("/");
	const base = process.env.SWARMKIT_URL ?? "http://127.0.0.1:8000";
	const upstream = await fetch(`${base}/api/artifacts/raw/${path}`);
	if (!upstream.ok || !upstream.body) {
		return NextResponse.json({ error: "not_found" }, { status: upstream.status || 502 });
	}
	return new Response(upstream.body, {
		headers: {
			"content-type": upstream.headers.get("content-type") ?? "application/octet-stream",
			// A screenshot never changes: its name is its hash.
			"cache-control": "private, max-age=3600",
		},
	});
}
