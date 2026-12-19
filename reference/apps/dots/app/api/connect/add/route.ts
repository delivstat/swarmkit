import { addBody } from "@/lib/connect";
import { serveFetch } from "@/lib/serve";
import { type NextRequest, NextResponse } from "next/server";

// Proxy POST /api/connect/add → SwarmKit's POST /api/connect/add (connect-in-chat.md §4).
//
// The chat's "add a provider" card calls this with its interrupt id; serve takes the bundle from
// that pending request, never from the browser, writes it, grants it to the Dot that asked and
// reloads. It needs serve:admin, so in a multi-person dots only the owner can add one.

export const runtime = "nodejs";

export async function POST(req: NextRequest): Promise<Response> {
	const body = addBody(await req.json().catch(() => null));
	if ("error" in body) return NextResponse.json(body, { status: 400 });
	const upstream = await serveFetch("/api/connect/add", {
		method: "POST",
		headers: { "content-type": "application/json" },
		body: JSON.stringify(body),
	});
	const answer = (await upstream.json().catch(() => ({}))) as { detail?: string };
	if (upstream.status === 403) {
		return NextResponse.json(
			{ error: "Only an administrator can add a provider. Ask the owner of this dots." },
			{ status: 403 },
		);
	}
	if (!upstream.ok) {
		return NextResponse.json(
			{ error: answer.detail ?? `the provider couldn't be added (HTTP ${upstream.status})` },
			{ status: upstream.status },
		);
	}
	return NextResponse.json({ added: true });
}
