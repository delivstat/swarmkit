import { isPerson, isProfileId } from "@/lib/desktop-profiles";
import { type NextRequest, NextResponse } from "next/server";
import { relay } from "../../../proxy";

// Proxy DELETE /api/desktop-profiles/<id>/share/<person or *> → serve: stop sharing your profile
// with one person, or with everyone.

export const runtime = "nodejs";

export async function DELETE(
	_req: NextRequest,
	{ params }: { params: Promise<{ profileId: string; whom: string }> },
): Promise<Response> {
	const { profileId, whom } = await params;
	const id = decodeURIComponent(profileId);
	const person = decodeURIComponent(whom);
	if (!isProfileId(id) || !(person === "*" || isPerson(person))) {
		return NextResponse.json({ detail: "bad profile id or person" }, { status: 400 });
	}
	return relay(
		`/api/desktop-profiles/${encodeURIComponent(id)}/share/${encodeURIComponent(person)}`,
		{ method: "DELETE" },
	);
}
