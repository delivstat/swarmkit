import { isPerson, isProfileId } from "@/lib/desktop-profiles";
import { type NextRequest, NextResponse } from "next/server";
import { relay } from "../../proxy";

// Proxy POST /api/desktop-profiles/<id>/share {people} | {everyone: true} → serve. Only the
// profile's owner can share it; serve says so with a 403 otherwise.

export const runtime = "nodejs";

export async function POST(
	req: NextRequest,
	{ params }: { params: Promise<{ profileId: string }> },
): Promise<Response> {
	const id = decodeURIComponent((await params).profileId);
	if (!isProfileId(id)) {
		return NextResponse.json({ detail: "not a desktop profile id" }, { status: 400 });
	}
	const body = (await req.json().catch(() => ({}))) as { people?: unknown; everyone?: unknown };
	const people = Array.isArray(body.people) ? body.people.map(String) : [];
	const everyone = body.everyone === true;
	if (!everyone && people.length === 0) {
		return NextResponse.json({ detail: "name someone to share it with" }, { status: 400 });
	}
	const bad = people.filter((p) => !isPerson(p));
	if (bad.length > 0) {
		return NextResponse.json({ detail: `not a person's id: ${bad.join(", ")}` }, { status: 400 });
	}
	return relay(`/api/desktop-profiles/${encodeURIComponent(id)}/share`, {
		method: "POST",
		headers: { "content-type": "application/json" },
		body: JSON.stringify(everyone ? { everyone: true } : { people }),
	});
}
