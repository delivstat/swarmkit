// Two people, each with their own mail (design/details/connect-in-chat.md, slice 5).
//
// dots signs every request to serve with a short-lived token naming who is signed in, and serve
// (`server.auth.provider: jwt`) resolves `identity: per-user` accounts to that person's own
// sign-in. The owner connects Outlook; bob, signed in to the same dots, is still asked, signs in
// to Outlook as himself, and declines Gmail by name. Each person's Connections page shows only
// their own accounts, and serve refuses a request that doesn't carry a token.
//
// Prereqs:
//   uv run python packages/runtime/demos/dots_connect_serve.py --port 8199 \
//     --per-person http://127.0.0.1:3500/api/auth/jwks
//   DOTS_SERVE_AUTH=jwt DOTS_USERS="bob=<hash>" SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev -p 3500
//
//   SESSION_SECRET=… node scripts/people-flow.mjs [--shots docs/screenshots] [--video <dir>]

import { mkdir } from "node:fs/promises";
import { chromium } from "playwright";

const BASE = process.env.APP_URL ?? "http://localhost:3500";
const SERVE = process.env.SWARMKIT_URL ?? "http://127.0.0.1:8199";
const args = process.argv.slice(2);
const SHOTS = args.includes("--shots") ? args[args.indexOf("--shots") + 1] : undefined;
const VIDEO = args.includes("--video") ? args[args.indexOf("--video") + 1] : undefined;
const SIZE = { width: 1440, height: 900 };
const ANSWER = "2 unread: Priya: Q3 report draft";
const beat = (ms) => (VIDEO ? new Promise((r) => setTimeout(r, ms)) : Promise.resolve());

async function signedCookie(secret, owner) {
	const now = Math.floor(Date.now() / 1000);
	const b64 = (buf) => Buffer.from(buf).toString("base64url");
	const body = b64(JSON.stringify({ owner, iat: now, exp: now + 3600, jti: `people-${owner}` }));
	const key = await crypto.subtle.importKey(
		"raw",
		new TextEncoder().encode(secret),
		{ name: "HMAC", hash: "SHA-256" },
		false,
		["sign"],
	);
	const sig = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(body));
	return `${body}.${b64(sig)}`;
}

if (!process.env.SESSION_SECRET) {
	console.log("FAIL set SESSION_SECRET (dots' own)");
	process.exit(1);
}

const browser = await chromium.launch();
let n = 0;
let current;

async function person(owner) {
	const ctx = await browser.newContext({
		viewport: SIZE,
		...(VIDEO ? { recordVideo: { dir: `${VIDEO}/${owner}`, size: SIZE } } : {}),
	});
	await ctx.addCookies([
		{
			name: "dot_session",
			value: await signedCookie(process.env.SESSION_SECRET, owner),
			domain: new URL(BASE).hostname,
			path: "/",
		},
	]);
	const page = await ctx.newPage();
	page.on("pageerror", (err) => console.error("[pageerror]", err.message));
	current = page;
	return { ctx, page, card: page.getByTestId("connect-card") };
}

async function shot(name, target = current) {
	if (!SHOTS) return;
	await mkdir(SHOTS, { recursive: true });
	n += 1;
	await target.screenshot({ path: `${SHOTS}/people-${String(n).padStart(2, "0")}-${name}.png` });
}

async function step(name, fn) {
	const t = Date.now();
	try {
		await fn();
		console.log(`ok   ${name} (${((Date.now() - t) / 1000).toFixed(1)} s)`);
	} catch (err) {
		console.log(`FAIL ${name}: ${err.message.split("\n")[0]}`);
		await current?.screenshot({ path: "people-flow-failure.png" }).catch(() => {});
		await browser.close();
		process.exit(1);
	}
}

async function ask(page, text) {
	const box = page.getByRole("textbox").first();
	if (VIDEO) await box.pressSequentially(text, { delay: 60 });
	else await box.fill(text);
	await box.press("Enter");
}

async function signIn({ page, card }, label) {
	await card.waitFor({ timeout: 90_000 });
	await card.getByText(`Connect ${label} to continue`).waitFor();
	await beat(1500);
	const popupOpened = page.waitForEvent("popup");
	await card.getByRole("button", { name: `Sign in to ${label}` }).click();
	const popup = await popupOpened;
	await popup.getByText(`${label} (demo)`).first().waitFor({ timeout: 30_000 });
	const closed = popup.waitForEvent("close", { timeout: 30_000 });
	await popup.getByRole("button", { name: "Allow" }).click();
	await closed;
	await page.getByText(ANSWER).first().waitFor({ timeout: 60_000 });
	if (await card.count()) throw new Error("the card stayed after connecting");
}

async function connections(page) {
	await page.goto(`${BASE}/connections`, { timeout: 120_000 });
	await page.getByRole("heading", { name: "Connections" }).waitFor();
	const state = {};
	for (const id of ["gmail", "outlook"]) {
		const text = await page.getByTestId(`connection-${id}`).innerText();
		state[id] = /Not connected/.test(text) ? false : /Connected/.test(text) ? true : null;
	}
	return state;
}

await step("serve refuses a request without a token", async () => {
	const res = await fetch(`${SERVE}/api/oauth/my-credentials`);
	if (res.status !== 401) throw new Error(`got ${res.status}, not 401`);
});

const owner = await person("owner");

await step("owner: ask for mail, pick Outlook, sign in; the run carries on", async () => {
	await owner.page.goto(`${BASE}/dots/mail`, { timeout: 600_000 });
	await owner.page.getByRole("textbox").first().waitFor({ timeout: 60_000 });
	await ask(owner.page, "Check my mail");
	await owner.page.getByText("Which mail do you use").first().waitFor({ timeout: 90_000 });
	await ask(owner.page, "Outlook");
	await signIn(owner, "Outlook");
	await shot("owner-connected");
	await beat(2500);
});

await step("owner's Connections page: Outlook connected, Gmail not", async () => {
	const state = await connections(owner.page);
	if (state.outlook !== true || state.gmail !== false)
		throw new Error(`owner sees ${JSON.stringify(state)}`);
	await shot("owner-connections");
	await beat(2000);
});

const bob = await person("bob");

await step(
	"bob, on the same dots: still asked, because the owner's Outlook isn't his",
	async () => {
		await bob.page.goto(`${BASE}/dots/mail`, { timeout: 120_000 });
		await bob.page.getByRole("textbox").first().waitFor({ timeout: 60_000 });
		await ask(bob.page, "Check my mail");
		await bob.page.getByText("Which mail do you use").first().waitFor({ timeout: 90_000 });
		if (await bob.page.getByText(ANSWER).count()) throw new Error("bob got the owner's mail");
		await shot("bob-asked");
		await beat(2500);
	},
);

await step("bob declines Gmail: the agent is told it was bob", async () => {
	await ask(bob.page, "Gmail");
	await bob.card.waitFor({ timeout: 90_000 });
	await bob.card.getByRole("button", { name: "Not now" }).click();
	await bob.page.getByText("bob chose not to connect Gmail").first().waitFor({ timeout: 60_000 });
	await shot("bob-declined");
	await beat(2500);
});

await step("bob signs in to Outlook as himself; his run carries on", async () => {
	await ask(bob.page, "Outlook");
	await signIn(bob, "Outlook");
	await shot("bob-connected");
	await beat(2500);
});

await step("each Connections page shows only that person's accounts", async () => {
	const bobs = await connections(bob.page);
	if (bobs.outlook !== true || bobs.gmail !== false)
		throw new Error(`bob sees ${JSON.stringify(bobs)}`);
	await shot("bob-connections");
	const owners = await connections(owner.page);
	if (owners.outlook !== true || owners.gmail !== false)
		throw new Error(`owner now sees ${JSON.stringify(owners)}`);
});

await step("the provider issued two different tokens, one per person", async () => {
	const provider = process.env.OUTLOOK_PROVIDER;
	if (!provider) throw new Error("set OUTLOOK_PROVIDER to the fake Outlook's URL (serve's log)");
	const issued = await (await fetch(`${provider}/test/issued`)).json();
	if (new Set(issued).size !== 2) throw new Error(`issued ${issued.length} token(s)`);
	console.log("     the Outlook provider issued 2 distinct tokens");
});

for (const p of [owner, bob]) await p.ctx.close();
await browser.close();
console.log("PASS");
