// The pasted-key check (design/details/connect-in-chat.md §5).
//
// A key or app password belongs on a connect card, which sends it to serve's encrypted store. Typed
// into the chat box instead, it would reach the run's input, the model's context and the chat's
// history. So before a message leaves the browser, dots checks it for the shapes it can recognise
// and, on a match, holds it: the run isn't sent, and the person chooses to store it properly, send
// it anyway, or discard it. This catches mistakes; it isn't a guarantee (a plain password has no
// shape to recognise).

import {
	type AgentSubscriber,
	HttpAgent,
	type HttpAgentConfig,
	type Message,
	type RunAgentParameters,
	type RunAgentResult,
} from "@ag-ui/client";

const KNOWN_PREFIXES: RegExp[] = [
	/\bsk-(?:ant-|proj-|live_|test_)?[A-Za-z0-9_-]{16,}/, // OpenAI, Anthropic, Stripe
	/\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}/, // GitHub tokens
	/\bgithub_pat_[A-Za-z0-9_]{40,}/,
	/\bglpat-[A-Za-z0-9_-]{20,}/, // GitLab
	/\bxox[abposr]-[A-Za-z0-9-]{10,}/, // Slack
	/\bAKIA[0-9A-Z]{16}\b/, // AWS access key id
	/\bAIza[0-9A-Za-z_-]{35}\b/, // Google API key
	/\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}/, // a JWT
	/-----BEGIN [A-Z ]*PRIVATE KEY-----/,
];

/**
 * Does this message look like a key, token or app password rather than something to say?
 * Known prefixes anywhere in it; otherwise, a whole message that is one long token of mixed
 * letters and digits, where a sentence was expected (not a link, an address or a plain word).
 */
export function looksLikeSecret(text: string): boolean {
	if (KNOWN_PREFIXES.some((p) => p.test(text))) return true;
	const t = text.trim();
	if (t.length < 24 || t.length > 512 || /\s/.test(t)) return false;
	if (/^[a-z][a-z0-9+.-]*:\/\//i.test(t) || t.includes("@")) return false;
	const letters = /[A-Za-z]/.test(t);
	const digits = /[0-9]/.test(t);
	const mixedCase = /[a-z]/.test(t) && /[A-Z]/.test(t);
	return letters && digits && (mixedCase || /[_\-+/=]/.test(t));
}

export interface HeldMessage {
	id: string;
	text: string;
}

/** The newest message's text, when it's one the person just typed. */
export function newestUserMessage(messages: readonly Message[]): HeldMessage | undefined {
	const last = messages.at(-1) as { id: string; role: string; content?: unknown } | undefined;
	if (!last || last.role !== "user") return undefined;
	const content = last.content;
	if (typeof content === "string") return { id: last.id, text: content };
	if (Array.isArray(content)) {
		const text = content
			.map((p: { type?: string; text?: string }) => (p.type === "text" ? (p.text ?? "") : ""))
			.join("\n");
		return { id: last.id, text };
	}
	return undefined;
}

/** What the guard does with a held message, and the one message the person chose to send. */
export interface SecretGuard {
	onHold: (held: HeldMessage) => void;
	allowed?: string;
}

/**
 * dots' AG-UI agent, with the pasted-key check in front of every run. It runs before anything
 * else in `runAgent`, so a held message is never sent, even while a card is open (the client
 * refuses any run then, and the message would otherwise just sit on the page). A resume (an
 * answer to a card) carries no new message and always goes through.
 */
export class GuardedHttpAgent extends HttpAgent {
	guard: SecretGuard;

	constructor(config: HttpAgentConfig, guard: SecretGuard) {
		super(config);
		this.guard = guard;
	}

	override async runAgent(
		parameters?: RunAgentParameters,
		subscriber?: AgentSubscriber,
	): Promise<RunAgentResult> {
		const resuming = Boolean((parameters as { resume?: unknown[] } | undefined)?.resume?.length);
		const newest = resuming ? undefined : newestUserMessage(this.messages);
		if (newest && looksLikeSecret(newest.text)) {
			if (this.guard.allowed === newest.text) {
				this.guard.allowed = undefined;
			} else {
				// Out of the conversation: it was never sent, and shouldn't sit in the history.
				this.setMessages(this.messages.filter((m) => m.id !== newest.id));
				this.guard.onHold(newest);
				return { result: undefined, newMessages: [] };
			}
		}
		return super.runAgent(parameters, subscriber);
	}

	override clone(): GuardedHttpAgent {
		const copy = super.clone() as GuardedHttpAgent;
		copy.guard = this.guard;
		return copy;
	}
}
