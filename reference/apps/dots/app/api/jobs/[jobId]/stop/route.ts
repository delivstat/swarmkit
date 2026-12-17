import { type NextRequest, NextResponse } from "next/server";

// Proxy POST /api/jobs/<jobId>/stop → SwarmKit's POST /jobs/<jobId>/stop.
//
// The desktop panel's Stop button. The run ends, SwarmKit destroys its desktops, and the open
// AG-UI stream ends RUN_FINISHED{outcome: cancelled}. The job id comes from RUN_STARTED's
// metadata.jobId, since the AG-UI runId may be the client's own.

export const runtime = "nodejs";

export async function POST(
	_req: NextRequest,
	{ params }: { params: Promise<{ jobId: string }> },
): Promise<Response> {
	const { jobId } = await params;
	if (!/^[A-Za-z0-9_-]{1,64}$/.test(jobId)) {
		return NextResponse.json({ error: "bad_job_id" }, { status: 400 });
	}
	const base = process.env.SWARMKIT_URL ?? "http://127.0.0.1:8000";
	const upstream = await fetch(`${base}/jobs/${jobId}/stop`, { method: "POST" });
	const body = await upstream.text();
	return new Response(body, {
		status: upstream.status,
		headers: { "content-type": upstream.headers.get("content-type") ?? "application/json" },
	});
}
