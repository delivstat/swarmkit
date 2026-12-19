// Who is calling serve (design/details/connect-in-chat.md §6).
//
// With DOTS_SERVE_AUTH=jwt, every request dots makes to serve carries a short-lived ES256 JWT
// whose `sub` is the signed-in dots user, so serve (`server.auth.provider: jwt`) knows which
// person's accounts a run uses: `identity: per-user` credentials resolve to that person's own
// token. dots publishes the public key at /api/auth/jwks for serve to verify against.
//
// Without it (the default) dots sends no Authorization header and serve sees one caller, as
// before. Node only: route handlers and server components, never the browser or middleware.

import {
	createHash,
	createPrivateKey,
	createPublicKey,
	generateKeyPairSync,
	sign,
} from "node:crypto";
import type { KeyObject } from "node:crypto";
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { findUser } from "./auth-env";

/** Five minutes: long enough for one request, short enough that a leaked one soon expires. */
export const TOKEN_SECONDS = 300;
export const AUDIENCE = "swarmkit";

export function serveAuthMode(
	env: Record<string, string | undefined> = process.env,
): "jwt" | "none" {
	return env.DOTS_SERVE_AUTH === "jwt" ? "jwt" : "none";
}

export function issuer(env: Record<string, string | undefined> = process.env): string {
	return env.DOTS_JWT_ISSUER || "dots";
}

let cached: { source: string; key: KeyObject } | null = null;

/**
 * The signing key: DOTS_JWT_PRIVATE_KEY (PKCS#8 PEM), else the file at DOTS_JWT_KEY_FILE
 * (default `.dots/serve-jwt.pem`), created on first use with mode 600. A restart keeps the file,
 * so serve's cached key stays valid.
 */
export function signingKey(env: Record<string, string | undefined> = process.env): KeyObject {
	const inline = env.DOTS_JWT_PRIVATE_KEY;
	const file = resolve(env.DOTS_JWT_KEY_FILE || ".dots/serve-jwt.pem");
	const source = inline ? "env" : file;
	if (cached?.source === source) return cached.key;
	let pem: string;
	if (inline) {
		pem = inline.replaceAll("\\n", "\n");
	} else if (existsSync(file)) {
		pem = readFileSync(file, "utf8");
	} else {
		const { privateKey } = generateKeyPairSync("ec", { namedCurve: "P-256" });
		pem = privateKey.export({ type: "pkcs8", format: "pem" }).toString();
		mkdirSync(dirname(file), { recursive: true, mode: 0o700 });
		writeFileSync(file, pem, { mode: 0o600 });
		chmodSync(file, 0o600);
	}
	const key = createPrivateKey(pem);
	if (key.asymmetricKeyType !== "ec" || key.asymmetricKeyDetails?.namedCurve !== "prime256v1") {
		throw new Error("the dots JWT key must be an EC P-256 private key (ES256)");
	}
	cached = { source, key };
	return key;
}

function b64url(data: Buffer | string): string {
	return Buffer.from(data).toString("base64url");
}

interface PublicJwk {
	kty: "EC";
	crv: "P-256";
	x: string;
	y: string;
}

function publicJwk(key: KeyObject): PublicJwk {
	const jwk = createPublicKey(key).export({ format: "jwk" }) as { x: string; y: string };
	return { kty: "EC", crv: "P-256", x: jwk.x, y: jwk.y };
}

/** RFC 7638 thumbprint: the key's id, the same on every restart for the same key. */
export function keyId(key: KeyObject): string {
	const { crv, kty, x, y } = publicJwk(key);
	return b64url(createHash("sha256").update(JSON.stringify({ crv, kty, x, y })).digest());
}

export function jwks(key: KeyObject = signingKey()): { keys: Array<Record<string, string>> } {
	return { keys: [{ ...publicJwk(key), kid: keyId(key), alg: "ES256", use: "sig" }] };
}

/** serve's tiers: the owner administers, everyone else reads and runs. */
export function scopesFor(isOwner: boolean): string {
	return isOwner ? "serve:read serve:run serve:admin" : "serve:read serve:run";
}

export function signToken(
	username: string,
	isOwner: boolean,
	now = Math.floor(Date.now() / 1000),
	key: KeyObject = signingKey(),
	env: Record<string, string | undefined> = process.env,
): string {
	const header = { alg: "ES256", typ: "JWT", kid: keyId(key) };
	const payload = {
		iss: issuer(env),
		aud: AUDIENCE,
		sub: username,
		name: username,
		scope: scopesFor(isOwner),
		iat: now,
		exp: now + TOKEN_SECONDS,
	};
	const input = `${b64url(JSON.stringify(header))}.${b64url(JSON.stringify(payload))}`;
	const signature = sign("sha256", Buffer.from(input), { key, dsaEncoding: "ieee-p1363" });
	return `${input}.${b64url(signature)}`;
}

/**
 * The Authorization header for this dots user, or null when dots doesn't sign (the default) or
 * nobody is signed in. A user removed from DOTS_USERS gets nothing, even with a live session.
 */
export function authorizationFor(
	username: string | null | undefined,
	env: Record<string, string | undefined> = process.env,
): string | null {
	if (serveAuthMode(env) !== "jwt" || !username) return null;
	const user = findUser(username, env);
	if (!user) return null;
	return `Bearer ${signToken(user.username, user.isOwner, undefined, signingKey(env), env)}`;
}
