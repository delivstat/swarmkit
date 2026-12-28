import { isProfileId } from "@/lib/desktop-profiles";
import { type NextRequest, NextResponse } from "next/server";
import { relay } from "../proxy";

// Proxy GET and DELETE /api/desktop-profiles/<id> → serve, as the signed-in person. DELETE deletes
// your own profile, or takes one shared with you off your list.

export const runtime = "nodejs";

type Params = { params: Promise<{ profileId: string }> };

async function checked(params: Params["params"]): Promise<string | null> {
	const { profileId } = await params;
	const id = decodeURIComponent(profileId);
	return isProfileId(id) ? id : null;
}

export async function GET(_req: NextRequest, { params }: Params): Promise<Response> {
	const id = await checked(params);
	if (!id) return NextResponse.json({ detail: "not a desktop profile id" }, { status: 400 });
	return relay(`/api/desktop-profiles/${encodeURIComponent(id)}`);
}

export async function DELETE(_req: NextRequest, { params }: Params): Promise<Response> {
	const id = await checked(params);
	if (!id) return NextResponse.json({ detail: "not a desktop profile id" }, { status: 400 });
	return relay(`/api/desktop-profiles/${encodeURIComponent(id)}`, { method: "DELETE" });
}
