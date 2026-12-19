import { isCredentialName, secretBody } from "@/lib/connect";
import { type NextRequest, NextResponse } from "next/server";

// Proxy PUT /api/connect/<credential>/secret → SwarmKit's PUT /api/connect/<credential>/secret
// (connect-in-chat.md §5).
//
// The connect card's password field posts here, never to the AG-UI run, so a key or app password
// reaches serve's encrypted store without passing through a message, the model or the run's input.
// Nothing here logs or returns it.

export const runtime = "nodejs";

export async function PUT(
	req: NextRequest,
	{ params }: { params: Promise<{ credential: string }> },
): Promise<Response> {
	const { credential } = await params;
	if (!isCredentialName(credential)) {
		return NextResponse.json({ error: "bad_credential" }, { status: 400 });
	}
	const body = secretBody(await req.json().catch(() => null));
	if ("error" in body) return NextResponse.json(body, { status: 400 });
	const base = process.env.SWARMKIT_URL ?? "http://127.0.0.1:8000";
	const upstream = await fetch(`${base}/api/connect/${encodeURIComponent(credential)}/secret`, {
		method: "PUT",
		headers: { "content-type": "application/json" },
		body: JSON.stringify(body),
	});
	if (!upstream.ok) {
		const answer = (await upstream.json().catch(() => ({}))) as { detail?: string };
		return NextResponse.json(
			{ error: answer.detail ?? `the key couldn't be saved (HTTP ${upstream.status})` },
			{ status: upstream.status },
		);
	}
	return NextResponse.json({ connected: true });
}
