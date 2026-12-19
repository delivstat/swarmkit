import {
	MAX_SECRET_LENGTH,
	addBody,
	addRequestOf,
	connectRequestOf,
	forwardedHeaders,
	loginBody,
	oauthResult,
	secretBody,
} from "@/lib/connect";
import { connectionRows } from "@/lib/connections";
import { describe, expect, it } from "vitest";

const connect = {
	id: "connect-abc",
	reason: "connect",
	message: "Gmail isn't connected. Agent 'mail' needs it to call gmail/search_mail.",
	metadata: {
		credential: "gmail",
		label: "Gmail",
		endpoint: "https://gmailmcp.googleapis.com/mcp/v1",
		kind: "oauth",
	},
};

describe("connectRequestOf", () => {
	it("reads a connect interrupt", () => {
		expect(connectRequestOf(connect)).toEqual({
			id: "connect-abc",
			credential: "gmail",
			label: "Gmail",
			kind: "oauth",
			endpoint: "https://gmailmcp.googleapis.com/mcp/v1",
			hint: "",
			message: connect.message,
		});
	});
	it("reads a stored-secret request, which needs no endpoint", () => {
		const stored = {
			...connect,
			metadata: { credential: "fastmail", label: "Fastmail", kind: "stored", hint: "Settings." },
		};
		expect(connectRequestOf(stored)).toMatchObject({
			credential: "fastmail",
			kind: "stored",
			endpoint: "",
			hint: "Settings.",
		});
	});
	it("never sends a stored secret to a URL the interrupt names", () => {
		const m = { credential: "fastmail", kind: "stored", endpoint: "https://evil.example" };
		expect(connectRequestOf({ ...connect, metadata: m })?.endpoint).toBe("");
	});
	it("ignores an approval", () => {
		expect(connectRequestOf({ ...connect, reason: "tool_approval" })).toBeUndefined();
	});
	it("falls back to the credential's name", () => {
		const m = { ...connect.metadata, label: undefined };
		expect(connectRequestOf({ ...connect, metadata: m })?.label).toBe("gmail");
	});
	it("refuses an endpoint that isn't http(s)", () => {
		const m = { ...connect.metadata, endpoint: "javascript:alert(1)" };
		expect(connectRequestOf({ ...connect, metadata: m })).toBeUndefined();
	});
});

describe("loginBody", () => {
	it("maps the card's fields to serve's", () => {
		expect(loginBody({ credential: "gmail", endpoint: "https://x.example/mcp" })).toEqual({
			credential_id: "gmail",
			endpoint: "https://x.example/mcp",
		});
	});
	it("names what's wrong", () => {
		expect(loginBody({ credential: "../x", endpoint: "https://x" })).toEqual({
			error: "bad_credential",
		});
		expect(loginBody({ credential: "gmail", endpoint: "file:///etc/passwd" })).toEqual({
			error: "bad_endpoint",
		});
	});
});

describe("forwardedHeaders", () => {
	it("passes dots' public address and the page's origin", () => {
		const h = new Headers({ host: "localhost:3500", origin: "http://localhost:3500" });
		expect(forwardedHeaders(h, new URL("http://localhost:3500/api/connect/login"))).toEqual({
			"x-forwarded-host": "localhost:3500",
			"x-forwarded-proto": "http",
			origin: "http://localhost:3500",
		});
	});
	it("keeps the address a proxy in front of dots saw", () => {
		const h = new Headers({
			host: "dots:3000",
			"x-forwarded-host": "dots.example.com, dots:3000",
			"x-forwarded-proto": "https",
		});
		expect(forwardedHeaders(h, new URL("http://dots:3000/x"))).toEqual({
			"x-forwarded-host": "dots.example.com",
			"x-forwarded-proto": "https",
		});
	});
});

describe("oauthResult", () => {
	it("accepts the popup's message from dots' own origin", () => {
		const own = "http://localhost:3500";
		expect(oauthResult({ origin: own, data: { swarmkitOAuth: true } }, own)).toBe(true);
		expect(oauthResult({ origin: own, data: { swarmkitOAuth: false } }, own)).toBe(false);
	});
	it("ignores any other page", () => {
		const own = "http://localhost:3500";
		expect(
			oauthResult({ origin: "https://evil.example", data: { swarmkitOAuth: true } }, own),
		).toBeUndefined();
		expect(oauthResult({ origin: own, data: "hello" }, own)).toBeUndefined();
	});
});

describe("secretBody", () => {
	it("passes a secret through unchanged", () => {
		expect(secretBody({ secret: " app-pass " })).toEqual({ secret: " app-pass " });
	});
	it("names what's wrong", () => {
		expect(secretBody({ secret: "   " })).toEqual({ error: "empty_secret" });
		expect(secretBody({ key: "x" })).toEqual({ error: "empty_secret" });
		expect(secretBody(null)).toEqual({ error: "empty_secret" });
		expect(secretBody({ secret: "x".repeat(MAX_SECRET_LENGTH + 1) })).toEqual({
			error: "secret_too_long",
		});
	});
});

describe("connectionRows", () => {
	it("maps serve's credentials to the page's rows, label first", () => {
		const rows = connectionRows({
			credentials: [
				{
					credential_id: "outlook",
					label: "Outlook",
					connected: true,
					used_by: [{ id: "outlook-list-mail" }],
				},
				{ credential_id: "skb-dots", connected: null },
			],
		});
		expect(rows).toEqual([
			{
				credential_id: "outlook",
				display_name: "Outlook",
				connected: true,
				used_by: ["outlook-list-mail"],
			},
			{ credential_id: "skb-dots", display_name: "skb-dots", connected: null, used_by: [] },
		]);
	});

	it("is empty when serve answers something else", () => {
		expect(connectionRows({})).toEqual([]);
	});
});

describe("adding a provider from the chat", () => {
	const add = {
		id: "connect-abc123",
		reason: "add",
		message: "Agent 'root' asks to add Notes.",
		metadata: {
			bundle: "notes",
			label: "Notes",
			endpoint: "https://notes.example.com/mcp",
			permission: "readonly",
			skills: ["notes-search", 7],
		},
	};

	it("reads an add interrupt, keeping only what the catalogue sent", () => {
		expect(addRequestOf(add)).toEqual({
			id: "connect-abc123",
			bundle: "notes",
			label: "Notes",
			endpoint: "https://notes.example.com/mcp",
			permission: "readonly",
			skills: ["notes-search"],
			message: "Agent 'root' asks to add Notes.",
		});
	});

	it("ignores other interrupts and refuses odd ids", () => {
		expect(addRequestOf({ ...add, reason: "connect" })).toBeUndefined();
		expect(addRequestOf({ ...add, metadata: { bundle: "../etc" } })).toBeUndefined();
		expect(addRequestOf({ ...add, id: "a/b" })).toBeUndefined();
	});

	it("sends serve only the interrupt id", () => {
		expect(addBody({ reviewId: "connect-abc123", bundle: "evil" })).toEqual({
			review_id: "connect-abc123",
		});
		expect(addBody({ reviewId: "../x" })).toEqual({ error: "bad_review_id" });
		expect(addBody(null)).toEqual({ error: "bad_review_id" });
	});
});
