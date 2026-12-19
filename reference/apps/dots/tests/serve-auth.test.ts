import { createPublicKey, generateKeyPairSync, verify } from "node:crypto";
import { mkdtempSync, readFileSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { dotsUsers, findUser } from "@/lib/auth-env";
import {
	AUDIENCE,
	TOKEN_SECONDS,
	authorizationFor,
	jwks,
	keyId,
	scopesFor,
	signToken,
	signingKey,
} from "@/lib/serve-auth";
import { describe, expect, it } from "vitest";

const HASH = "scrypt$16384$8$1$c2FsdA==$aGFzaA==";

function pem(): string {
	return generateKeyPairSync("ec", { namedCurve: "P-256" })
		.privateKey.export({ type: "pkcs8", format: "pem" })
		.toString();
}

function decode(part: string): Record<string, unknown> {
	return JSON.parse(Buffer.from(part, "base64url").toString("utf8")) as Record<string, unknown>;
}

describe("dotsUsers", () => {
	const env = {
		DOTS_OWNER_USERNAME: "owner",
		DOTS_OWNER_PASSWORD_HASH: HASH,
		DOTS_USERS: `alice=${HASH};bob=${HASH};Bad Name=${HASH};owner=${HASH};=x;carol=`,
	};

	it("lists the owner first, then valid DOTS_USERS entries", () => {
		expect(dotsUsers(env).map((u) => [u.username, u.isOwner])).toEqual([
			["owner", true],
			["alice", false],
			["bob", false],
		]);
	});

	it("a DOTS_USERS entry can't take the owner's name", () => {
		expect(findUser("owner", env)?.isOwner).toBe(true);
	});

	it("works with no owner configured", () => {
		expect(dotsUsers({ DOTS_USERS: `alice=${HASH}` }).map((u) => u.username)).toEqual(["alice"]);
	});
});

describe("signToken", () => {
	const env = { DOTS_SERVE_AUTH: "jwt", DOTS_JWT_PRIVATE_KEY: pem(), DOTS_JWT_ISSUER: "dots-test" };
	const key = signingKey(env);

	it("is an ES256 JWT serve can verify against the published key", () => {
		const token = signToken("alice", false, 1_000, key, env);
		const [h, p, s] = token.split(".") as [string, string, string];
		expect(decode(h)).toEqual({ alg: "ES256", typ: "JWT", kid: keyId(key) });
		expect(decode(p)).toEqual({
			iss: "dots-test",
			aud: AUDIENCE,
			sub: "alice",
			name: "alice",
			scope: "serve:read serve:run",
			iat: 1_000,
			exp: 1_000 + TOKEN_SECONDS,
		});
		const [jwk] = jwks(key).keys;
		const publicKey = createPublicKey({ key: jwk as never, format: "jwk" });
		const ok = verify(
			"sha256",
			Buffer.from(`${h}.${p}`),
			{ key: publicKey, dsaEncoding: "ieee-p1363" },
			Buffer.from(s, "base64url"),
		);
		expect(ok).toBe(true);
	});

	it("gives the owner administration, everyone else read and run", () => {
		expect(scopesFor(true)).toBe("serve:read serve:run serve:admin");
		expect(scopesFor(false)).toBe("serve:read serve:run");
	});

	it("publishes only the public half", () => {
		const [jwk] = jwks(key).keys;
		expect(Object.keys(jwk ?? {}).sort()).toEqual(["alg", "crv", "kid", "kty", "use", "x", "y"]);
	});
});

describe("authorizationFor", () => {
	const base = {
		DOTS_OWNER_USERNAME: "owner",
		DOTS_OWNER_PASSWORD_HASH: HASH,
		DOTS_USERS: `alice=${HASH}`,
		DOTS_JWT_PRIVATE_KEY: pem(),
	};

	it("sends nothing unless dots signs", () => {
		expect(authorizationFor("alice", base)).toBeNull();
	});

	it("signs for a listed user", () => {
		const header = authorizationFor("alice", { ...base, DOTS_SERVE_AUTH: "jwt" });
		expect(header).toMatch(/^Bearer [\w-]+\.[\w-]+\.[\w-]+$/);
		const payload = decode((header ?? "").split(" ")[1]?.split(".")[1] ?? "");
		expect(payload.sub).toBe("alice");
	});

	it("signs nothing for nobody, or for someone no longer listed", () => {
		const env = { ...base, DOTS_SERVE_AUTH: "jwt" };
		expect(authorizationFor(null, env)).toBeNull();
		expect(authorizationFor("mallory", env)).toBeNull();
	});
});

describe("signingKey", () => {
	it("creates a key file once, private to its owner, and reuses it", () => {
		const dir = mkdtempSync(join(tmpdir(), "dots-jwt-"));
		const file = join(dir, "nested", "key.pem");
		const first = signingKey({ DOTS_JWT_KEY_FILE: file });
		expect(statSync(file).mode & 0o777).toBe(0o600);
		const text = readFileSync(file, "utf8");
		expect(text).toContain("BEGIN PRIVATE KEY");
		const again = signingKey({ DOTS_JWT_KEY_FILE: file });
		expect(keyId(again)).toBe(keyId(first));
	});

	it("refuses a key that isn't P-256", () => {
		const rsa = generateKeyPairSync("rsa", { modulusLength: 2048 })
			.privateKey.export({ type: "pkcs8", format: "pem" })
			.toString();
		expect(() => signingKey({ DOTS_JWT_PRIVATE_KEY: rsa })).toThrow(/P-256/);
	});
});
