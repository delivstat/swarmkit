import { INLINE_IMAGE_BYTES, uploadToChat } from "@/lib/upload-to-chat";
import { describe, expect, it } from "vitest";

function server(
	answer:
		| { kb: string; path: string; name: string; size: number }
		| { status: number; detail: string },
) {
	const seen: { url: string; headers: Headers }[] = [];
	const doFetch = (async (input: string | URL | Request, init?: RequestInit) => {
		seen.push({ url: String(input), headers: new Headers(init?.headers) });
		if ("status" in answer)
			return new Response(JSON.stringify({ detail: answer.detail }), { status: answer.status });
		return new Response(JSON.stringify(answer), { status: 201 });
	}) as typeof fetch;
	return { seen, doFetch };
}

const saved = (name: string, size: number) => ({
	kb: "dots-0123456789abcdef",
	path: `chat/${name}`,
	name,
	size,
});

describe("uploadToChat", () => {
	it("sends the file to dots' server for this chat, with its name", async () => {
		const s = server(saved("q3 report.pdf", 3));
		await uploadToChat(
			"files",
			"files:default",
			new File(["abc"], "q3 report.pdf", { type: "application/pdf" }),
			s.doFetch,
		);
		expect(s.seen[0]?.url).toBe("/api/files?dotId=files&threadId=files%3Adefault");
		expect(s.seen[0]?.headers.get("x-file-name")).toBe("q3%20report.pdf");
	});
	it("returns a document as a reference to the chat's base, never a fetchable address", async () => {
		const s = server(saved("budget.xlsx", 3));
		const out = await uploadToChat(
			"files",
			"files:default",
			new File(["abc"], "budget.xlsx", {
				type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
			}),
			s.doFetch,
		);
		expect(out.type).toBe("url");
		expect(out.value).toBe("skb:dots-0123456789abcdef/chat/budget.xlsx");
		expect(out.metadata).toEqual({
			kb: "dots-0123456789abcdef",
			path: "chat/budget.xlsx",
			size: 3,
		});
	});
	it("sends a small image inline too, so the model sees it", async () => {
		const s = server(saved("shot.png", 4));
		const out = await uploadToChat(
			"files",
			"t",
			new File([new Uint8Array([137, 80, 78, 71])], "shot.png", { type: "image/png" }),
			s.doFetch,
		);
		expect(out).toMatchObject({ type: "data", value: "iVBORw==", mimeType: "image/png" });
		expect(out.metadata.kb).toBe("dots-0123456789abcdef");
	});
	it("keeps a large image as a reference", async () => {
		const big = new File([new Uint8Array(INLINE_IMAGE_BYTES + 1)], "big.png", {
			type: "image/png",
		});
		const s = server(saved("big.png", big.size));
		expect((await uploadToChat("files", "t", big, s.doFetch)).type).toBe("url");
	});
	it("throws the server's reason", async () => {
		const s = server({ status: 413, detail: "big.mov is over the 200 MB limit" });
		await expect(uploadToChat("files", "t", new File(["x"], "big.mov"), s.doFetch)).rejects.toThrow(
			"big.mov is over the 200 MB limit",
		);
	});
});
