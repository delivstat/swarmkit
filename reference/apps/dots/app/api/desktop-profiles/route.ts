import { type NextRequest, NextResponse } from "next/server";
import { relay } from "./proxy";

// Proxy GET /api/desktop-profiles?scope=mine|shared|all → serve, as the signed-in person.

export const runtime = "nodejs";

export async function GET(req: NextRequest): Promise<Response> {
	const scope = req.nextUrl.searchParams.get("scope") ?? "all";
	if (!["all", "mine", "shared"].includes(scope)) {
		return NextResponse.json({ detail: "scope is one of all, mine, shared" }, { status: 400 });
	}
	try {
		return await relay(`/api/desktop-profiles?scope=${scope}`);
	} catch {
		return NextResponse.json({ person: "", profiles: [] });
	}
}
