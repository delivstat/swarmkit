import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import {
	BASE_EXPIRY_DAYS,
	FilesError,
	chatBaseId,
	filesConfig,
	removeFile,
	safeFileName,
	uploadFile,
} from "@/lib/chat-files";
import { describe, expect, it } from "vitest";

const cfg = { url: "http://skb:8765", token: "t0k", maxFileBytes: 10 * 1024 * 1024 };

interface Call {
	url: string;
	method: string;
	auth: string | null;
	body?: unknown;
}

/** A stand-in simple-kb: records calls, answers like the real HTTP API. */
function fakeSkb(opts: { exists?: boolean; chunkSize?: number; fail?: string } = {}) {
	const calls: Call[] = [];
	const chunks: Uint8Array[] = [];
	const doFetch = (async (input: string | URL | Request, init?: RequestInit) => {
		const url = String(input);
		const method = init?.method ?? "GET";
		const headers = new Headers(init?.headers);
		const call: Call = { url, method, auth: headers.get("authorization") };
		if (typeof init?.body === "string") call.body = JSON.parse(init.body);
		calls.push(call);
		const json = (status: number, body: unknown) =>
			new Response(JSON.stringify(body), {
				status,
				headers: { "content-type": "application/json" },
			});
		if (opts.fail && url.includes(opts.fail)) return json(403, { message: "not yours" });
		if (url.endsWith("/v1/bases") && method === "POST")
			return opts.exists ? json(409, { message: "exists" }) : json(201, { base: {} });
		if (url.includes("/uploads") && method === "POST" && !url.includes("/complete")) {
			const size = (call.body as { size: number }).size;
			const chunkSize = opts.chunkSize ?? 4;
			return json(201, {
				upload_id: "u1",
				chunk_size: chunkSize,
				chunks: Math.max(1, Math.ceil(size / chunkSize)),
			});
		}
		if (url.includes("/chunks/") && method === "PUT") {
			chunks.push(new Uint8Array(init?.body as Buffer));
			return json(200, {});
		}
		if (url.includes("/complete")) return json(200, { file: {}, build: null });
		if (method === "DELETE") return json(200, {});
		return json(404, { message: "no route" });
	}) as typeof fetch;
	return { calls, chunks, doFetch };
}

describe("chatBaseId", () => {
	it("is dots- and 16 hex characters, stable for one chat", () => {
		const id = chatBaseId("files", "files:default");
		expect(id).toMatch(/^dots-[0-9a-f]{16}$/);
		expect(chatBaseId("files", "files:default")).toBe(id);
	});
	it("differs between Dots and between threads", () => {
		const a = chatBaseId("files", "t1");
		expect(chatBaseId("operator", "t1")).not.toBe(a);
		expect(chatBaseId("files", "t2")).not.toBe(a);
	});
	it("matches the workspace's run_context pattern", () => {
		expect(chatBaseId("x", "y")).toMatch(/^dots-[0-9a-f]{16}$/);
	});
});

describe("filesConfig", () => {
	it("is off without both SKB_URL and SKB_TOKEN", () => {
		expect(filesConfig({ SKB_URL: "http://skb" })).toBeUndefined();
		expect(filesConfig({ SKB_TOKEN: "t" })).toBeUndefined();
	});
	it("reads the limit, defaulting to 200 MB", () => {
		const env = { SKB_URL: "http://skb/", SKB_TOKEN: "t" };
		expect(filesConfig(env)).toEqual({
			url: "http://skb",
			token: "t",
			maxFileBytes: 200 * 1024 * 1024,
		});
		expect(filesConfig({ ...env, DOTS_MAX_FILE_MB: "5" })?.maxFileBytes).toBe(5 * 1024 * 1024);
	});
});

describe("filesConfig's token file", () => {
	it("reads SKB_TOKEN_FILE when SKB_TOKEN isn't set", () => {
		const dir = mkdtempSync(path.join(tmpdir(), "dots-"));
		const file = path.join(dir, "token");
		writeFileSync(file, "skb_from_file\n");
		expect(filesConfig({ SKB_URL: "http://skb", SKB_TOKEN_FILE: file })?.token).toBe(
			"skb_from_file",
		);
		expect(
			filesConfig({ SKB_URL: "http://skb", SKB_TOKEN: "env", SKB_TOKEN_FILE: file })?.token,
		).toBe("env");
	});
	it("is off while the file doesn't exist yet", () => {
		expect(
			filesConfig({ SKB_URL: "http://skb", SKB_TOKEN_FILE: "/nonexistent/token" }),
		).toBeUndefined();
	});
});

describe("safeFileName", () => {
	it("keeps the last path segment and refuses dot names", () => {
		expect(safeFileName("../../etc/passwd")).toBe("passwd");
		expect(safeFileName("C:\\x\\report.pdf")).toBe("report.pdf");
		expect(safeFileName("..")).toBeUndefined();
		expect(safeFileName("  ")).toBeUndefined();
		expect(safeFileName("a\u0000b.txt")).toBe("ab.txt");
	});
});

describe("uploadFile", () => {
	it("creates the base, uploads every chunk with the token, and starts the build", async () => {
		const skb = fakeSkb({ chunkSize: 4 });
		const data = new TextEncoder().encode("0123456789");
		const out = await uploadFile(cfg, "dots-0123456789abcdef", "notes.txt", data, skb.doFetch);
		expect(out).toEqual({
			kb: "dots-0123456789abcdef",
			path: "chat/notes.txt",
			name: "notes.txt",
			size: 10,
		});
		expect(skb.calls.every((c) => c.auth === "Bearer t0k")).toBe(true);
		const create = skb.calls[0];
		expect(create?.body).toMatchObject({
			id: "dots-0123456789abcdef",
			build: false,
			expires_days: BASE_EXPIRY_DAYS,
		});
		const start = skb.calls[1];
		expect(start?.body).toMatchObject({ name: "notes.txt", size: 10, folder: "chat" });
		expect(skb.chunks.map((c) => new TextDecoder().decode(c))).toEqual(["0123", "4567", "89"]);
		expect(skb.calls.at(-1)?.url).toContain("/v1/uploads/u1/complete?build=true");
	});
	it("treats an existing base as fine", async () => {
		const skb = fakeSkb({ exists: true });
		await expect(
			uploadFile(cfg, "dots-0123456789abcdef", "a.txt", new Uint8Array([1]), skb.doFetch),
		).resolves.toBeTruthy();
	});
	it("refuses a file over the limit before calling simple-kb", async () => {
		const skb = fakeSkb();
		const small = { ...cfg, maxFileBytes: 4 };
		await expect(
			uploadFile(small, "dots-0123456789abcdef", "a.bin", new Uint8Array(5), skb.doFetch),
		).rejects.toMatchObject({ status: 413 });
		expect(skb.calls).toHaveLength(0);
	});
	it("passes simple-kb's reason on", async () => {
		const skb = fakeSkb({ fail: "/uploads" });
		const err = await uploadFile(
			cfg,
			"dots-0123456789abcdef",
			"a.txt",
			new Uint8Array([1]),
			skb.doFetch,
		).catch((e) => e);
		expect(err).toBeInstanceOf(FilesError);
		expect(err.message).toBe("not yours");
		expect(err.status).toBe(403);
	});
});

describe("removeFile", () => {
	it("deletes the file from the chat folder", async () => {
		const skb = fakeSkb();
		await removeFile(cfg, "dots-0123456789abcdef", "q3 report.pdf", skb.doFetch);
		expect(skb.calls[0]).toMatchObject({
			method: "DELETE",
			url: "http://skb:8765/v1/bases/dots-0123456789abcdef/files/chat/q3%20report.pdf",
		});
	});
});

describe("chatBaseId per person", () => {
	it("gives another person a different base for the same chat", () => {
		process.env.DOTS_OWNER_USERNAME = "owner";
		const owners = chatBaseId("files", "files:default", "owner");
		expect(chatBaseId("files", "files:default", "bob")).not.toBe(owners);
		expect(chatBaseId("files", "files:default", "alice")).not.toBe(
			chatBaseId("files", "files:default", "bob"),
		);
	});

	it("keeps the owner's existing bases", () => {
		process.env.DOTS_OWNER_USERNAME = "owner";
		expect(chatBaseId("files", "files:default", "owner")).toBe(
			chatBaseId("files", "files:default"),
		);
	});
});
