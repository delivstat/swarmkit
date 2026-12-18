import { POST } from "@/app/api/ag-ui/route";
import { chatBaseId } from "@/lib/chat-files";
import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

/** Run the proxy once and return the context it forwarded to serve. */
async function forwardedContext(context: Record<string, unknown>, threadId = "author:default") {
	let sent: { context: Record<string, unknown> } | undefined;
	vi.stubGlobal("fetch", async (_url: string, init: RequestInit) => {
		sent = JSON.parse(String(init.body));
		return new Response("data: {}\n\n", { headers: { "content-type": "text/event-stream" } });
	});
	const req = new NextRequest("http://dots.test/api/ag-ui?dotId=author", {
		method: "POST",
		body: JSON.stringify({ threadId, messages: [], context }),
	});
	const res = await POST(req);
	expect(res.status).toBe(200);
	return sent?.context ?? {};
}

describe("the AG-UI proxy's context.kb", () => {
	afterEach(() => {
		vi.unstubAllGlobals();
		vi.unstubAllEnvs();
	});

	it("sets the chat's own base, overwriting one the browser sent", async () => {
		vi.stubEnv("SKB_URL", "http://skb:8765");
		vi.stubEnv("SKB_TOKEN", "t");
		const ctx = await forwardedContext({ kb: "dots-ffffffffffffffff", note: "kept" });
		expect(ctx.kb).toBe(chatBaseId("author", "author:default"));
		expect(ctx.note).toBe("kept");
		expect(ctx.topology).toBe("author");
	});

	it("drops a browser's kb when files are off", async () => {
		vi.stubEnv("SKB_URL", "");
		vi.stubEnv("SKB_TOKEN", "");
		const ctx = await forwardedContext({ kb: "dots-ffffffffffffffff" });
		expect(ctx).not.toHaveProperty("kb");
	});
});
