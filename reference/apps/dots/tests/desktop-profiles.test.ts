import {
	DELETE as deleteProfile,
	GET as getProfile,
} from "@/app/api/desktop-profiles/[profileId]/route";
import { DELETE as unshare } from "@/app/api/desktop-profiles/[profileId]/share/[whom]/route";
import { POST as share } from "@/app/api/desktop-profiles/[profileId]/share/route";
import { GET as list } from "@/app/api/desktop-profiles/route";
import { designedDesktop } from "@/components/chat/desktop-panel";
import { isPerson, isProfileId, limitsWords, networkWords } from "@/lib/desktop-profiles";
import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

const ID = "agent:web-research@0123456789abcdef";
const ENCODED = encodeURIComponent(ID);

/** Stub serve: record each call, answer with `status` and `body`. */
function serve(status = 200, body: unknown = { ok: true }) {
	const calls: Array<{ url: string; method: string; body?: string }> = [];
	vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
		calls.push({
			url,
			method: init.method ?? "GET",
			body: init.body ? String(init.body) : undefined,
		});
		return new Response(JSON.stringify(body), {
			status,
			headers: { "content-type": "application/json" },
		});
	});
	return calls;
}

const params = <T extends object>(p: T) => ({ params: Promise.resolve(p) });

describe("desktop profile helpers", () => {
	it("accepts only agent profile ids and plain identities", () => {
		expect(isProfileId(ID)).toBe(true);
		expect(isProfileId("web-research")).toBe(false);
		expect(isProfileId("agent:x@0123")).toBe(false);
		expect(isPerson("bob")).toBe(true);
		expect(isPerson("bob@example.com")).toBe(true);
		expect(isPerson("../admin")).toBe(false);
		expect(isPerson("a b")).toBe(false);
	});

	it("words the network and limits as the page shows them", () => {
		expect(networkWords({ network: "internet", allow: [] })).toMatch(/nothing on your local/);
		expect(networkWords({ network: "allowlist", allow: ["a.com", "b.org"] })).toBe(
			"Only a.com, b.org",
		);
		expect(networkWords({ network: "deny", allow: [] })).toBe("No network");
		expect(limitsWords({ memory_mb: 3072, ttl_seconds: 3600 })).toBe("2 CPUs · 3072 MB · 60 min");
		expect(limitsWords({ cpus: 1 })).toBe("1 CPU · 2048 MB · 30 min");
	});

	it("labels a create from a designed desktop", () => {
		expect(designedDesktop({ profile: ID })).toBe(true);
		expect(designedDesktop({ profile: "order-desk" })).toBe(false);
		expect(designedDesktop({})).toBe(false);
	});
});

describe("the desktop profile proxy", () => {
	afterEach(() => vi.unstubAllGlobals());

	it("lists with a known scope only", async () => {
		const calls = serve(200, { person: "anonymous", profiles: [] });
		const ok = await list(new NextRequest("http://dots.test/api/desktop-profiles?scope=shared"));
		expect(ok.status).toBe(200);
		expect(calls[0]?.url).toMatch(/\/api\/desktop-profiles\?scope=shared$/);
		const bad = await list(new NextRequest("http://dots.test/api/desktop-profiles?scope=x"));
		expect(bad.status).toBe(400);
		expect(calls).toHaveLength(1);
	});

	it("passes serve's refusal through, status and reason", async () => {
		serve(404, { detail: "no desktop profile of yours" });
		const res = await getProfile(
			new NextRequest("http://dots.test/x"),
			params({ profileId: ENCODED }),
		);
		expect(res.status).toBe(404);
		expect(await res.json()).toEqual({ detail: "no desktop profile of yours" });
	});

	it("refuses a malformed id before reaching serve", async () => {
		const calls = serve();
		const res = await deleteProfile(
			new NextRequest("http://dots.test/x", { method: "DELETE" }),
			params({ profileId: encodeURIComponent("../../admin") }),
		);
		expect(res.status).toBe(400);
		expect(calls).toHaveLength(0);
	});

	it("shares with named people or everyone, and nothing else", async () => {
		const calls = serve();
		const post = (body: unknown) =>
			share(
				new NextRequest("http://dots.test/x", { method: "POST", body: JSON.stringify(body) }),
				params({ profileId: ENCODED }),
			);
		expect((await post({ people: ["bob"] })).status).toBe(200);
		expect(calls[0]?.url).toMatch(
			new RegExp(`/api/desktop-profiles/${ENCODED.replace(/%/g, "%")}/share$`),
		);
		expect(JSON.parse(calls[0]?.body ?? "{}")).toEqual({ people: ["bob"] });
		expect((await post({ everyone: true, people: ["ignored"] })).status).toBe(200);
		expect(JSON.parse(calls[1]?.body ?? "{}")).toEqual({ everyone: true });
		expect((await post({})).status).toBe(400);
		expect((await post({ people: ["a/b"] })).status).toBe(400);
		expect(calls).toHaveLength(2);
	});

	it("unshares one person or everyone", async () => {
		const calls = serve();
		const del = (whom: string) =>
			unshare(
				new NextRequest("http://dots.test/x", { method: "DELETE" }),
				params({ profileId: ENCODED, whom: encodeURIComponent(whom) }),
			);
		expect((await del("bob")).status).toBe(200);
		expect((await del("*")).status).toBe(200);
		expect(calls.map((c) => c.url.split("/share/")[1])).toEqual(
			["bob", "*"].map(encodeURIComponent),
		);
		expect((await del("a b")).status).toBe(400);
	});
});

describe("the screenshot proxy", () => {
	afterEach(() => vi.unstubAllGlobals());

	it("retries once when the connection drops", async () => {
		const { GET } = await import("@/app/api/artifacts/raw/[...ref]/route");
		let calls = 0;
		vi.stubGlobal("fetch", async () => {
			calls += 1;
			if (calls === 1) throw new TypeError("fetch failed: other side closed");
			return new Response(new Uint8Array([137, 80, 78, 71]), {
				headers: { "content-type": "image/png" },
			});
		});
		const res = await GET(new NextRequest("http://dots.test/x"), {
			params: Promise.resolve({ ref: ["run1", "desktop-screenshots", "a.png"] }),
		});
		expect(res.status).toBe(200);
		expect(res.headers.get("content-type")).toBe("image/png");
		expect(calls).toBe(2);
	});

	it("answers 502 when serve stays unreachable", async () => {
		const { GET } = await import("@/app/api/artifacts/raw/[...ref]/route");
		vi.stubGlobal("fetch", async () => {
			throw new TypeError("fetch failed");
		});
		const res = await GET(new NextRequest("http://dots.test/x"), {
			params: Promise.resolve({ ref: ["a.png"] }),
		});
		expect(res.status).toBe(502);
	});
});
