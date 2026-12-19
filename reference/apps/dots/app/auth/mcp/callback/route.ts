import { forwardedHeaders } from "@/lib/connect";
import type { NextRequest } from "next/server";

// Proxy GET /auth/mcp/callback → SwarmKit's GET /auth/mcp/callback (connect-in-chat.md §2).
//
// The provider sends the sign-in popup here, to dots' public address. serve exchanges the code,
// stores the token (it never comes through dots), and answers with a small page that tells the
// chat, and only the chat's origin, whether it worked, then closes.

export const runtime = "nodejs";

export async function GET(req: NextRequest): Promise<Response> {
	const base = process.env.SWARMKIT_URL ?? "http://127.0.0.1:8000";
	const upstream = await fetch(`${base}/auth/mcp/callback${req.nextUrl.search}`, {
		headers: forwardedHeaders(req.headers, req.nextUrl),
		redirect: "manual",
	});
	return new Response(await upstream.text(), {
		status: upstream.status,
		headers: {
			"content-type": upstream.headers.get("content-type") ?? "text/html; charset=utf-8",
			"cache-control": "no-store",
		},
	});
}
