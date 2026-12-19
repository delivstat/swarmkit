// Connecting an account from the chat (design/details/connect-in-chat.md §2).
//
// A run that needs an account nobody has connected ends with an AG-UI interrupt of
// `reason: "connect"`. The card built from it signs the person in through a popup and resumes the
// same run. Everything the card shows comes from the interrupt's metadata, which serve fills from
// the workspace's declaration, never from the model's words; no token ever reaches the browser.

export interface Interrupt {
	id: string;
	reason?: string;
	message?: string;
	metadata?: Record<string, unknown>;
}

export interface ConnectRequest {
	id: string;
	/** The workspace's credential name, e.g. `gmail`. */
	credential: string;
	/** What a person reads: the credential's label, else its name. */
	label: string;
	/**
	 * `oauth`: sign in in a popup. `stored`: enter a key or app password on the card, which goes
	 * to serve's encrypted store and never into the chat (connect-in-chat.md §5).
	 */
	kind: "oauth" | "stored";
	/** For `oauth`: the server to sign in to, what serve's login takes with the credential. */
	endpoint: string;
	/** For `stored`: where to find the secret, from the workspace's declaration. */
	hint: string;
	message: string;
}

const CREDENTIAL = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$/;

/** The connect request an interrupt carries, or undefined for any other interrupt. */
export function connectRequestOf(i: Interrupt): ConnectRequest | undefined {
	if (i.reason !== "connect") return undefined;
	const m = i.metadata ?? {};
	const credential = typeof m.credential === "string" ? m.credential : "";
	const endpoint = typeof m.endpoint === "string" ? m.endpoint : "";
	const kind = m.kind === "stored" ? "stored" : "oauth";
	if (!CREDENTIAL.test(credential)) return undefined;
	// A sign-in needs somewhere to sign in to; a stored secret goes to serve, never to a URL.
	if (kind === "oauth" && !isHttpUrl(endpoint)) return undefined;
	const label = typeof m.label === "string" && m.label ? m.label : credential;
	return {
		id: i.id,
		credential,
		label,
		kind,
		endpoint: kind === "oauth" ? endpoint : "",
		hint: kind === "stored" && typeof m.hint === "string" ? m.hint : "",
		message: i.message ?? `${label} isn't connected.`,
	};
}

/** The longest secret dots will pass on; serve refuses longer ones too. */
export const MAX_SECRET_LENGTH = 8192;

/** Is this a credential name dots will put in a URL path? */
export function isCredentialName(value: string): boolean {
	return CREDENTIAL.test(value);
}

/** The body dots sends to serve's secret route, or an error naming what's wrong. */
export function secretBody(body: unknown): { secret: string } | { error: string } {
	const secret = (body as { secret?: unknown } | null)?.secret;
	if (typeof secret !== "string" || !secret.trim()) return { error: "empty_secret" };
	if (secret.length > MAX_SECRET_LENGTH) return { error: "secret_too_long" };
	return { secret };
}

export function isHttpUrl(value: string): boolean {
	try {
		const url = new URL(value);
		return url.protocol === "https:" || url.protocol === "http:";
	} catch {
		return false;
	}
}

/** The login body dots sends to serve, or an error naming what's wrong. */
export function loginBody(
	body: unknown,
): { credential_id: string; endpoint: string } | { error: string } {
	const b = (body ?? {}) as { credential?: unknown; endpoint?: unknown };
	const credential = typeof b.credential === "string" ? b.credential : "";
	const endpoint = typeof b.endpoint === "string" ? b.endpoint : "";
	if (!CREDENTIAL.test(credential)) return { error: "bad_credential" };
	if (!isHttpUrl(endpoint)) return { error: "bad_endpoint" };
	return { credential_id: credential, endpoint };
}

/**
 * The headers serve needs to build its redirect URI from dots' public address: the provider
 * sends the browser back to dots' /auth/mcp/callback, which dots passes to serve. serve believes
 * them only from a trusted proxy (`server.trusted_proxies`).
 */
export function forwardedHeaders(headers: Headers, url: URL): Record<string, string> {
	const host = (headers.get("x-forwarded-host") ?? headers.get("host") ?? url.host)
		.split(",")[0]
		?.trim();
	const proto = (headers.get("x-forwarded-proto") ?? url.protocol.replace(/:$/, ""))
		.split(",")[0]
		?.trim();
	const out: Record<string, string> = {};
	if (host) out["x-forwarded-host"] = host;
	if (proto === "http" || proto === "https") out["x-forwarded-proto"] = proto;
	const origin = headers.get("origin");
	// The page that starts the login is the only one the popup tells it finished.
	if (origin) out.origin = origin;
	return out;
}

/** Is this window message the sign-in popup reporting back, from dots' own origin? */
export function oauthResult(
	event: { origin: string; data: unknown },
	ownOrigin: string,
): boolean | undefined {
	if (event.origin !== ownOrigin) return undefined;
	const data = event.data as { swarmkitOAuth?: unknown } | null;
	return typeof data?.swarmkitOAuth === "boolean" ? data.swarmkitOAuth : undefined;
}
