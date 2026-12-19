import {
	GuardedHttpAgent,
	type HeldMessage,
	type SecretGuard,
	looksLikeSecret,
	newestUserMessage,
} from "@/lib/secret-guard";
import { HttpAgent, type Message } from "@ag-ui/client";
import { afterEach, describe, expect, it, vi } from "vitest";

describe("looksLikeSecret", () => {
	it.each([
		"sk-proj-abcdefghijklmnopqrstuvwx",
		"here's my key sk-ant-api03-AbCdEfGhIjKlMnOpQrSt",
		"ghp_abcdefghijklmnopqrstuvwxyz0123456789",
		"github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuvwxyzABCDEFGH",
		"xoxb-1234567890-abcdefghij",
		"AKIAIOSFODNN7EXAMPLE",
		"AIzaSyA-abcdefghijklmnopqrstuvwxyz12345",
		"eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
		"-----BEGIN OPENSSH PRIVATE KEY-----",
		"fmApp7Qx2Lm9Rt4Vw8Ky3Zp6", // a bare app password: one mixed token
	])("holds %s", (text) => {
		expect(looksLikeSecret(text)).toBe(true);
	});

	it.each([
		"check my mail",
		"Outlook",
		"what's on my calendar for 2026-12-20?",
		"https://example.com/a/very/long/path/with/123/segments",
		"someone@example.com",
		"supercalifragilisticexpialidocious", // long, but a word
		"order 7193 shipped with tracking 1Z999AA10123456784",
		"1Z999AA10123456784", // a tracking number: digits and capitals only
	])("lets %s through", (text) => {
		expect(looksLikeSecret(text)).toBe(false);
	});
});

afterEach(() => {
	vi.restoreAllMocks();
});

function agentWith(text: string | Message["content"]): {
	agent: GuardedHttpAgent;
	held: HeldMessage[];
	guard: SecretGuard;
	sent: ReturnType<typeof vi.fn>;
} {
	const held: HeldMessage[] = [];
	const guard: SecretGuard = { onHold: (m) => held.push(m) };
	const sent = vi.fn().mockResolvedValue({ result: undefined, newMessages: [] });
	vi.spyOn(HttpAgent.prototype, "runAgent").mockImplementation(sent);
	const agent = new GuardedHttpAgent({ url: "/api/ag-ui", threadId: "mail:default" }, guard);
	agent.setMessages([
		{ id: "m0", role: "assistant", content: "Which mail do you use?" },
		{ id: "m1", role: "user", content: text } as Message,
	]);
	return { agent, held, guard, sent };
}

describe("GuardedHttpAgent", () => {
	it("holds a key: nothing is sent, and it leaves the conversation", async () => {
		const { agent, held, sent } = agentWith("ghp_abcdefghijklmnopqrstuvwxyz0123456789");

		await agent.runAgent();

		expect(sent).not.toHaveBeenCalled();
		expect(held).toEqual([{ id: "m1", text: "ghp_abcdefghijklmnopqrstuvwxyz0123456789" }]);
		expect(agent.messages.map((m) => m.id)).toEqual(["m0"]);
	});

	it("sends an ordinary message", async () => {
		const { agent, held, sent } = agentWith("check my mail");
		await agent.runAgent();
		expect(sent).toHaveBeenCalledOnce();
		expect(held).toEqual([]);
	});

	it("lets a resume through, whatever the last message said", async () => {
		const { agent, sent } = agentWith("sk-proj-abcdefghijklmnopqrstuvwx");
		const resume = { resume: [{ interruptId: "connect-1", status: "resolved" }] };
		await agent.runAgent(resume as never);
		expect(sent).toHaveBeenCalledOnce();
	});

	it("sends a held message once the person insists, and only that once", async () => {
		const key = "xoxb-1234567890-abcdefghij";
		const { agent, guard, held, sent } = agentWith(key);
		guard.allowed = key;

		await agent.runAgent();
		agent.addMessage({ id: "m2", role: "user", content: key });
		await agent.runAgent();

		expect(sent).toHaveBeenCalledOnce();
		expect(held.map((h) => h.id)).toEqual(["m2"]);
	});

	it("reads text parts of a multipart message", async () => {
		const parts = [
			{ type: "text", text: "the key is" },
			{ type: "text", text: "AKIAIOSFODNN7EXAMPLE" },
		];
		const { agent, held, sent } = agentWith(parts as Message["content"]);
		await agent.runAgent();
		expect(sent).not.toHaveBeenCalled();
		expect(held[0]?.text).toContain("AKIAIOSFODNN7EXAMPLE");
	});

	it("keeps the check in a copy, which CopilotKit may run instead", async () => {
		const { agent, held, sent } = agentWith("AKIAIOSFODNN7EXAMPLE");
		const copy = agent.clone();
		expect(copy).toBeInstanceOf(GuardedHttpAgent);
		await copy.runAgent();
		expect(sent).not.toHaveBeenCalled();
		expect(held).toHaveLength(1);
	});
});

describe("newestUserMessage", () => {
	it("is only the person's own last message", () => {
		const said = [{ id: "a", role: "assistant", content: "sk-proj-abcdefghijklmnopqrstuvwx" }];
		expect(newestUserMessage(said as Message[])).toBeUndefined();
		expect(newestUserMessage([])).toBeUndefined();
	});
});
