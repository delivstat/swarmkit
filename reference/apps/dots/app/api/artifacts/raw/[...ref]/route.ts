import { serveFetch } from "@/lib/serve";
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
	let upstream: Response;
	try {
		upstream = await serveFetch(`/api/artifacts/raw/${path}`);
	} catch {
		// Node's fetch can reuse a kept-alive connection serve has already closed ("other side
		// closed"). A screenshot the panel fails to load stays blank, so try once more on a fresh one.
		try {
			upstream = await serveFetch(`/api/artifacts/raw/${path}`);
		} catch {
			return NextResponse.json({ error: "serve_unreachable" }, { status: 502 });
		}
	}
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
