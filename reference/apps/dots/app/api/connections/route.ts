import { type MyCredentials, connectionRows } from "@/lib/connections";
import { serveFetch } from "@/lib/serve";
import { type NextRequest, NextResponse } from "next/server";

// Proxy GET /api/connections → SwarmKit's GET /api/oauth/my-credentials, as the signed-in person:
// with DOTS_SERVE_AUTH=jwt each person sees their own accounts. On any failure, an empty list
// rather than a 5xx, so the page renders its empty state.

export const runtime = "nodejs";

export async function GET(_req: NextRequest): Promise<Response> {
	try {
		const res = await serveFetch("/api/oauth/my-credentials", {
			headers: { accept: "application/json" },
		});
		if (!res.ok) return NextResponse.json({ rows: [] });
		return NextResponse.json({ rows: connectionRows((await res.json()) as MyCredentials) });
	} catch {
		return NextResponse.json({ rows: [] });
	}
}
