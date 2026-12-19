import {
	type FilesConfig,
	FilesError,
	chatBaseId,
	filesConfig,
	removeFile,
	safeFileName,
	uploadFile,
} from "@/lib/chat-files";
import { findDot } from "@/lib/dots.config";
import { currentUser } from "@/lib/serve";
import { type NextRequest, NextResponse } from "next/server";

// Files attached in a chat (design/details/dots-files.md §3). The session is checked by the
// middleware, like every /api route.
//
//   GET    /api/files?dotId=                        → {enabled, maxFileBytes}
//   POST   /api/files?dotId=&threadId=   body: the file, x-file-name: its name
//                                                    → {kb, path, name, size}
//   DELETE /api/files?dotId=&threadId=&name=        → 204
//
// The base is derived from the Dot and the thread; the browser never names it.

export const runtime = "nodejs";

type Chat = { ok: true; cfg: FilesConfig; kb: string } | { ok: false; error: NextResponse };

async function chat(req: NextRequest): Promise<Chat> {
	const dotId = req.nextUrl.searchParams.get("dotId");
	const dot = dotId ? await findDot(dotId) : undefined;
	if (!dot)
		return { ok: false, error: NextResponse.json({ error: "dot_not_found" }, { status: 404 }) };
	const cfg = filesConfig();
	if (!cfg || dot.files === false) {
		return {
			ok: false,
			error: NextResponse.json(
				{ error: "files_off", detail: "Files aren't set up for this Dot." },
				{ status: 404 },
			),
		};
	}
	const threadId = req.nextUrl.searchParams.get("threadId") ?? `${dot.id}:default`;
	if (!threadId || threadId.length > 200) {
		return { ok: false, error: NextResponse.json({ error: "bad_thread" }, { status: 400 }) };
	}
	return { ok: true, cfg, kb: chatBaseId(dot.id, threadId, await currentUser()) };
}

function failed(e: unknown): NextResponse {
	if (e instanceof FilesError) {
		const status = e.status >= 400 && e.status < 500 ? e.status : 502;
		return NextResponse.json({ error: "files_error", detail: e.message }, { status });
	}
	return NextResponse.json(
		{ error: "files_error", detail: "simple-kb could not be reached" },
		{ status: 502 },
	);
}

export async function GET(req: NextRequest): Promise<Response> {
	const dotId = req.nextUrl.searchParams.get("dotId");
	const dot = dotId ? await findDot(dotId) : undefined;
	if (!dot) return NextResponse.json({ error: "dot_not_found" }, { status: 404 });
	const cfg = filesConfig();
	const enabled = Boolean(cfg) && dot.files !== false;
	return NextResponse.json({ enabled, maxFileBytes: enabled ? cfg?.maxFileBytes : 0 });
}

export async function POST(req: NextRequest): Promise<Response> {
	const c = await chat(req);
	if (!c.ok) return c.error;
	const raw = req.headers.get("x-file-name");
	const name = raw ? safeFileName(decodeURIComponent(raw)) : undefined;
	if (!name) return NextResponse.json({ error: "bad_name" }, { status: 400 });
	const declared = Number(req.headers.get("content-length") ?? 0);
	if (declared > c.cfg.maxFileBytes) {
		return NextResponse.json(
			{
				error: "too_large",
				detail: `${name} is over the ${Math.round(c.cfg.maxFileBytes / 1024 / 1024)} MB limit`,
			},
			{ status: 413 },
		);
	}
	const data = new Uint8Array(await req.arrayBuffer());
	try {
		return NextResponse.json(await uploadFile(c.cfg, c.kb, name, data), { status: 201 });
	} catch (e) {
		return failed(e);
	}
}

export async function DELETE(req: NextRequest): Promise<Response> {
	const c = await chat(req);
	if (!c.ok) return c.error;
	const name = safeFileName(req.nextUrl.searchParams.get("name") ?? "");
	if (!name) return NextResponse.json({ error: "bad_name" }, { status: 400 });
	try {
		await removeFile(c.cfg, c.kb, name);
		return new Response(null, { status: 204 });
	} catch (e) {
		return failed(e);
	}
}
