// Who may sign in to dots. Kept in one place so the login route and the tests exercise identical
// resolution.
//
// The owner (DOTS_OWNER_USERNAME + DOTS_OWNER_PASSWORD_HASH) is always there. DOTS_USERS adds
// more people: `alice=<scrypt hash>;bob=<scrypt hash>`, each hash from scripts/hash-password.mjs.
// More than one person only means anything when serve tells them apart, which needs
// DOTS_SERVE_AUTH=jwt (lib/serve-auth.ts): without it every request reaches serve as the same
// caller, and so shares one set of accounts.

export interface OwnerConfig {
	username: string;
	passwordHash: string;
}

export interface DotsUser {
	username: string;
	passwordHash: string;
	/** The owner administers serve (adds topologies, sets shared accounts); others run. */
	isOwner: boolean;
}

const USERNAME = /^[a-z0-9][a-z0-9._-]{0,63}$/;

export function ownerConfig(): OwnerConfig | null {
	const username = process.env.DOTS_OWNER_USERNAME;
	const passwordHash = process.env.DOTS_OWNER_PASSWORD_HASH;
	if (!username || !passwordHash) return null;
	return { username, passwordHash };
}

/** Everyone who may sign in: the owner first, then DOTS_USERS. Malformed entries are skipped. */
export function dotsUsers(env: Record<string, string | undefined> = process.env): DotsUser[] {
	const users: DotsUser[] = [];
	const owner = env.DOTS_OWNER_USERNAME;
	const ownerHash = env.DOTS_OWNER_PASSWORD_HASH;
	if (owner && ownerHash) users.push({ username: owner, passwordHash: ownerHash, isOwner: true });
	for (const entry of (env.DOTS_USERS ?? "").split(";")) {
		const at = entry.indexOf("=");
		if (at < 1) continue;
		const username = entry.slice(0, at).trim();
		const passwordHash = entry.slice(at + 1).trim();
		if (!USERNAME.test(username) || !passwordHash) continue;
		if (users.some((u) => u.username === username)) continue;
		users.push({ username, passwordHash, isOwner: false });
	}
	return users;
}

export function findUser(
	username: string,
	env?: Record<string, string | undefined>,
): DotsUser | null {
	return dotsUsers(env).find((u) => u.username === username) ?? null;
}
