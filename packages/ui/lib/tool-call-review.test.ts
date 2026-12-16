import { prettyArguments } from "@/app/gates/page";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";

// #1168: a `strict` tool call is answered in the portal, with the same three answers as
// `swarmkit review approve|reject|request-changes` (design/details/resumable-approvals.md §3).

function stubFetch() {
	const fetchMock = vi
		.fn()
		.mockResolvedValue(
			new Response(JSON.stringify({ ok: true }), { status: 200 }),
		);
	vi.stubGlobal("fetch", fetchMock);
	return fetchMock;
}

describe("reviewRequestChanges", () => {
	afterEach(() => vi.restoreAllMocks());

	it("posts the comment to request-changes", async () => {
		const fetchMock = stubFetch();
		await api.reviewRequestChanges("mcp-abc", "write to drafts/");
		expect(String(fetchMock.mock.calls[0]?.[0])).toBe(
			"/review/mcp-abc/request-changes",
		);
		const init = fetchMock.mock.calls[0]?.[1] as RequestInit;
		expect(init.method).toBe("POST");
		expect(JSON.parse(String(init.body))).toEqual({
			comment: "write to drafts/",
		});
	});
});

describe("prettyArguments", () => {
	it("lays JSON out for reading", () => {
		expect(prettyArguments('{"text":"hi","n":2}')).toBe(
			'{\n  "text": "hi",\n  "n": 2\n}',
		);
	});

	it("shows arguments the inbox cut short exactly as stored", () => {
		const cut = '{"text": "a very long note… (1200 more characters)';
		expect(prettyArguments(cut)).toBe(cut);
	});

	it("shows an empty object for no arguments", () => {
		expect(prettyArguments("")).toBe("{}");
	});
});
