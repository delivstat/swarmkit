// Every call dots makes to serve goes through here, so each carries who is signed in
// (lib/serve-auth.ts). Node only.

import { cookies } from "next/headers";
import { authorizationFor } from "./serve-auth";
import { COOKIE_NAME, verifySession } from "./session";

export function serveUrl(path: string): string {
	return `${process.env.SWARMKIT_URL ?? "http://127.0.0.1:8000"}${path}`;
}

/** The signed-in dots user, from the session cookie, or null. */
export async function currentUser(): Promise<string | null> {
	try {
		const store = await cookies();
		const session = await verifySession(store.get(COOKIE_NAME)?.value);
		return session?.owner ?? null;
	} catch {
		return null;
	}
}

/** `fetch` against serve as the signed-in user. */
export async function serveFetch(path: string, init: RequestInit = {}): Promise<Response> {
	const headers = new Headers(init.headers);
	const authorization = authorizationFor(await currentUser());
	if (authorization) headers.set("authorization", authorization);
	return fetch(serveUrl(path), { ...init, headers });
}
