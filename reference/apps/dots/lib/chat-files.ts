// Files a person attaches in a chat: one simple-kb base per chat (design/details/dots-files.md §3).
//
// dots' server talks to simple-kb's HTTP API with a token that may only create and manage bases
// whose id starts with `dots-` (`skb token create --create-prefix dots-`). A chat's base id is
// derived from the Dot and the thread, never sent by the browser, so a request can't name some
// other base. The Dot's agent reads the same base through simple-kb's MCP server scoped to it
// (`/mcp/<base>`), which the proxy arranges by setting `context.kb`.
//
// Server-only: it reads SKB_URL and SKB_TOKEN, and node:crypto.

import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";

/** The folder a chat's files go to inside its base. */
export const CHAT_FOLDER = "chat";
/** A chat's base is deleted this long after its last change (simple-kb's `expires_days`). */
export const BASE_EXPIRY_DAYS = 30;
const DEFAULT_MAX_FILE_MB = 200;

export interface FilesConfig {
	url: string;
	token: string;
	maxFileBytes: number;
}

/** The token from SKB_TOKEN, or from the file SKB_TOKEN_FILE names (compose shares it that way). */
function tokenOf(env: Record<string, string | undefined>): string | undefined {
	const given = env.SKB_TOKEN?.trim();
	if (given) return given;
	const file = env.SKB_TOKEN_FILE?.trim();
	if (!file) return undefined;
	try {
		return readFileSync(file, "utf8").trim() || undefined;
	} catch {
		return undefined; // not written yet: simple-kb makes it on its first start
	}
}

/** simple-kb's address and token, or undefined when files aren't set up. */
export function filesConfig(
	env: Record<string, string | undefined> = process.env,
): FilesConfig | undefined {
	const url = env.SKB_URL?.trim().replace(/\/+$/, "");
	const token = tokenOf(env);
	if (!url || !token) return undefined;
	const mb = Number(env.DOTS_MAX_FILE_MB ?? DEFAULT_MAX_FILE_MB);
	const maxFileBytes = (Number.isFinite(mb) && mb > 0 ? mb : DEFAULT_MAX_FILE_MB) * 1024 * 1024;
	return { url, token, maxFileBytes };
}

/**
 * The base that holds one chat's files: `dots-` and 16 hex characters of the chat's hash.
 *
 * The thread id comes from the browser, so with more than one person the hash includes who is
 * signed in, from the session: someone sending another person's thread id still gets a base of
 * their own. The owner's hash leaves the user out, so chats from before there were other people
 * keep their files.
 */
export function chatBaseId(dotId: string, threadId: string, user?: string | null): string {
	const owner = process.env.DOTS_OWNER_USERNAME;
	const key =
		!user || user === owner ? `${dotId}:${threadId}` : `${user}\u0000${dotId}:${threadId}`;
	return `dots-${createHash("sha256").update(key).digest("hex").slice(0, 16)}`;
}

/** A file's name as simple-kb will keep it: the last path segment, without control characters. */
export function safeFileName(name: string): string | undefined {
	const last = name.split(/[\\/]/).pop() ?? "";
	// biome-ignore lint/suspicious/noControlCharactersInRegex: stripping them is the point
	const clean = last.replace(/[\u0000-\u001f\u007f]/g, "").trim();
	if (!clean || clean === "." || clean === ".." || clean.length > 200) return undefined;
	return clean;
}

export class FilesError extends Error {
	constructor(
		message: string,
		readonly status: number,
	) {
		super(message);
	}
}

type Fetch = typeof fetch;

async function call(
	cfg: FilesConfig,
	path: string,
	init: RequestInit,
	doFetch: Fetch,
): Promise<Response> {
	const res = await doFetch(`${cfg.url}${path}`, {
		...init,
		headers: { authorization: `Bearer ${cfg.token}`, ...(init.headers ?? {}) },
	});
	return res;
}

async function reason(res: Response): Promise<string> {
	const body = (await res.json().catch(() => ({}))) as { message?: string; detail?: unknown };
	if (typeof body.message === "string") return body.message;
	if (typeof body.detail === "string") return body.detail;
	return `simple-kb answered HTTP ${res.status}`;
}

/** Make the chat's base if it doesn't exist yet. */
export async function ensureBase(
	cfg: FilesConfig,
	baseId: string,
	doFetch: Fetch = fetch,
): Promise<void> {
	const res = await call(
		cfg,
		"/v1/bases",
		{
			method: "POST",
			headers: { "content-type": "application/json" },
			body: JSON.stringify({
				id: baseId,
				description: "Files attached in a dots chat",
				build: false,
				expires_days: BASE_EXPIRY_DAYS,
			}),
		},
		doFetch,
	);
	if (res.ok || res.status === 409) return; // 409: made by an earlier upload in this chat
	throw new FilesError(await reason(res), res.status);
}

export interface UploadedFile {
	kb: string;
	path: string;
	name: string;
	size: number;
}

interface UploadStatus {
	upload_id: string;
	chunk_size: number;
	chunks: number;
}

/**
 * Upload a file into the chat's base with simple-kb's resumable upload, and start its build. A
 * file with the same name replaces the earlier one, as in simple-kb.
 */
export async function uploadFile(
	cfg: FilesConfig,
	baseId: string,
	name: string,
	data: Uint8Array,
	doFetch: Fetch = fetch,
): Promise<UploadedFile> {
	if (data.byteLength > cfg.maxFileBytes) {
		throw new FilesError(
			`${name} is over the ${Math.round(cfg.maxFileBytes / 1024 / 1024)} MB limit`,
			413,
		);
	}
	await ensureBase(cfg, baseId, doFetch);
	const sha256 = createHash("sha256").update(data).digest("hex");
	const started = await call(
		cfg,
		`/v1/bases/${encodeURIComponent(baseId)}/uploads`,
		{
			method: "POST",
			headers: { "content-type": "application/json" },
			body: JSON.stringify({ name, size: data.byteLength, sha256, folder: CHAT_FOLDER }),
		},
		doFetch,
	);
	if (!started.ok) throw new FilesError(await reason(started), started.status);
	const upload = (await started.json()) as UploadStatus;
	for (let index = 0; index < upload.chunks; index++) {
		const piece = data.subarray(index * upload.chunk_size, (index + 1) * upload.chunk_size);
		const put = await call(
			cfg,
			`/v1/uploads/${encodeURIComponent(upload.upload_id)}/chunks/${index}`,
			{
				method: "PUT",
				headers: { "content-type": "application/octet-stream" },
				body: Buffer.from(piece),
			},
			doFetch,
		);
		if (!put.ok) throw new FilesError(await reason(put), put.status);
	}
	const done = await call(
		cfg,
		`/v1/uploads/${encodeURIComponent(upload.upload_id)}/complete?build=true`,
		{ method: "POST" },
		doFetch,
	);
	if (!done.ok) throw new FilesError(await reason(done), done.status);
	return { kb: baseId, path: `${CHAT_FOLDER}/${name}`, name, size: data.byteLength };
}

/** Remove a file from the chat's base; the build it starts drops its pages. */
export async function removeFile(
	cfg: FilesConfig,
	baseId: string,
	name: string,
	doFetch: Fetch = fetch,
): Promise<void> {
	const res = await call(
		cfg,
		`/v1/bases/${encodeURIComponent(baseId)}/files/${CHAT_FOLDER}/${encodeURIComponent(name)}`,
		{ method: "DELETE" },
		doFetch,
	);
	if (!res.ok && res.status !== 404) throw new FilesError(await reason(res), res.status);
}
