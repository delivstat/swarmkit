import { forwardedHeaders, loginBody } from "@/lib/connect";
import { type NextRequest, NextResponse } from "next/server";

// Proxy POST /api/connect/login → SwarmKit's POST /api/oauth/login (connect-in-chat.md §2).
//
// The chat's connect card starts a sign-in here. serve builds the redirect URI from dots' public
// address (the forwarded headers; serve believes them only from a `server.trusted_proxies` peer),
// so the provider sends the browser back to dots' /auth/mcp/callback, never to serve's internal
// address. The page's Origin goes along, and is the only page the popup tells it finished.

export const runtime = "nodejs";

export async function POST(req: NextRequest): Promise<Response> {
	const body = loginBody(await req.json().catch(() => null));
	if ("error" in body) return NextResponse.json(body, { status: 400 });
	const base = process.env.SWARMKIT_URL ?? "http://127.0.0.1:8000";
	const upstream = await fetch(`${base}/api/oauth/login`, {
		method: "POST",
		headers: { "content-type": "application/json", ...forwardedHeaders(req.headers, req.nextUrl) },
		body: JSON.stringify(body),
	});
	const answer = (await upstream.json().catch(() => ({}))) as {
		authorization_url?: string;
		detail?: string;
	};
	if (!upstream.ok || !answer.authorization_url) {
		return NextResponse.json(
			{ error: answer.detail ?? `the sign-in couldn't start (HTTP ${upstream.status})` },
			{ status: upstream.ok ? 502 : upstream.status },
		);
	}
	// The state stays with serve: the browser only needs where to go.
	return NextResponse.json({ authorizationUrl: answer.authorization_url });
}
