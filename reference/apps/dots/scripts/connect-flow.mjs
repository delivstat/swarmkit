// The connect card's flow test (design/details/connect-in-chat.md, slices 2 and 3). The Mail Dot is
// offered Gmail and Outlook with neither connected, so it asks which; the chat then shows a card
// for the one named, "Not now" tells the agent to carry on without it, "Sign in" connects it in a
// popup and the same run carries on by itself, and the next "check my mail" doesn't ask again.
//
// Prereqs:
//   uv run python packages/runtime/demos/dots_connect_serve.py --port 8199
//   SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev -p 3500
//
//   SESSION_SECRET=… node scripts/connect-flow.mjs [--shots docs/screenshots] [--video <dir>]
//
// Exits non-zero, naming the step, if any step fails.

import { mkdir, rename } from "node:fs/promises";
import { chromium } from "playwright";

const BASE = process.env.APP_URL ?? "http://localhost:3500";
const SERVE = process.env.SWARMKIT_URL ?? "http://127.0.0.1:8199";
const args = process.argv.slice(2);
const SHOTS = args.includes("--shots") ? args[args.indexOf("--shots") + 1] : undefined;
const VIDEO = args.includes("--video") ? args[args.indexOf("--video") + 1] : undefined;
const SIZE = { width: 1440, height: 900 };
const beat = (ms) => (VIDEO ? new Promise((r) => setTimeout(r, ms)) : Promise.resolve());

async function signedCookie(secret) {
	const now = Math.floor(Date.now() / 1000);
	const b64 = (buf) => Buffer.from(buf).toString("base64url");
	const body = b64(
		JSON.stringify({ owner: "owner", iat: now, exp: now + 3600, jti: "connecttest" }),
	);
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
const cookie = {
	name: "dot_session",
	value: await signedCookie(process.env.SESSION_SECRET),
	domain: new URL(BASE).hostname,
	path: "/",
};

const browser = await chromium.launch();
if (VIDEO) {
	const warm = await browser.newContext({ viewport: SIZE });
	await warm.addCookies([cookie]);
	await (await warm.newPage()).goto(`${BASE}/dots/mail`, { timeout: 600_000 }).catch(() => {});
	await warm.close();
}
const ctx = await browser.newContext({
	viewport: SIZE,
	...(VIDEO ? { recordVideo: { dir: VIDEO, size: SIZE } } : {}),
});
await ctx.addCookies([cookie]);
// Every response the browser got, page and popup, to check no token ever reached it.
const seen = [];
ctx.on("response", async (r) => {
	const type = r.headers()["content-type"] ?? "";
	if (/json|html|text|event-stream/.test(type)) seen.push(await r.text().catch(() => ""));
});
const page = await ctx.newPage();
page.on("pageerror", (err) => console.error("[pageerror]", err.message));
page.on(
	"console",
	(m) => m.type() === "error" && console.error("[console]", m.text().slice(0, 300)),
);

let n = 0;
async function shot(name, target = page) {
	if (!SHOTS) return;
	await mkdir(SHOTS, { recursive: true });
	n += 1;
	await target.screenshot({ path: `${SHOTS}/connect-0${n}-${name}.png` });
}

async function step(name, fn) {
	const t = Date.now();
	try {
		await fn();
		console.log(`ok   ${name} (${((Date.now() - t) / 1000).toFixed(1)} s)`);
	} catch (err) {
		console.log(`FAIL ${name}: ${err.message.split("\n")[0]}`);
		await page.screenshot({ path: "connect-flow-failure.png" }).catch(() => {});
		await browser.close();
		process.exit(1);
	}
}

async function ask(text) {
	const box = page.getByRole("textbox").first();
	if (VIDEO) await box.pressSequentially(text, { delay: 60 });
	else await box.fill(text);
	await box.press("Enter");
}

const card = page.getByTestId("connect-card");

await step("open the Mail Dot", async () => {
	await page.goto(`${BASE}/dots/mail`, { timeout: 600_000 });
	await page.getByRole("textbox").first().waitFor({ timeout: 60_000 });
	await shot("greeting");
	await beat(1200);
});

await step("ask for mail: with two accounts offered, it asks which", async () => {
	await ask("Check my mail");
	await page
		.getByText("Which mail do you use: Gmail or Outlook?")
		.first()
		.waitFor({ timeout: 90_000 });
	if (await card.count()) throw new Error("a card appeared before choosing");
	await shot("which-account");
	await beat(2500);
});

await step("name it: the run pauses on a card for that account", async () => {
	await ask("Outlook");
	await card.waitFor({ timeout: 90_000 });
	await card.getByText("Connect Outlook to continue").waitFor();
	await shot("connect-card");
	await beat(2500);
});

await step("Not now: the agent carries on without it", async () => {
	await card.getByRole("button", { name: "Not now" }).click();
	await page.getByText("chose not to connect Outlook").first().waitFor({ timeout: 60_000 });
	if (await card.count()) throw new Error("the card stayed after declining");
	await shot("declined");
	await beat(2500);
});

await step("name it again, sign in in the popup: the same run carries on", async () => {
	await ask("Outlook");
	await card.waitFor({ timeout: 90_000 });
	await beat(1500);
	const popupOpened = page.waitForEvent("popup");
	await card.getByRole("button", { name: "Sign in to Outlook" }).click();
	const popup = await popupOpened;
	await popup.getByText("Outlook (demo)").first().waitFor({ timeout: 30_000 });
	await shot("consent", popup);
	await beat(1500);
	const closed = popup.waitForEvent("close", { timeout: 30_000 });
	await popup.getByRole("button", { name: "Allow" }).click();
	await closed;
	await page.getByText("2 unread: Priya: Q3 report draft").first().waitFor({ timeout: 60_000 });
	if (await card.count()) throw new Error("the card stayed after connecting");
	await shot("answered");
	await beat(3000);
});

await step("ask again: Outlook is connected, so it doesn't ask", async () => {
	const answers = page.getByText("2 unread: Priya: Q3 report draft");
	const before = await answers.count();
	const questions = await page.getByText("Which mail do you use").count();
	await ask("Check my mail");
	await page.waitForFunction(
		([sel, n]) => document.body.innerText.split(sel).length - 1 > n,
		["2 unread: Priya: Q3 report draft", before],
		{ timeout: 60_000 },
	);
	if ((await page.getByText("Which mail do you use").count()) !== questions)
		throw new Error("it asked which account again");
	if (await card.count()) throw new Error("a card appeared for a connected account");
	await shot("connected-answer");
	await beat(4000);
});

await step("serve holds the token; dots never saw it", async () => {
	const listed = await (await fetch(`${SERVE}/api/oauth/credentials`)).json();
	const mail = (listed.credentials ?? []).find((c) => c.credential_id === "outlook");
	if (!mail)
		throw new Error(`no stored Outlook credential: ${JSON.stringify(listed).slice(0, 200)}`);
	if ((listed.credentials ?? []).some((c) => c.credential_id === "gmail"))
		throw new Error("Gmail was connected though nobody chose it");
	// serve describes the token (scopes, expiry, whether it can refresh) but never returns one.
	for (const key of ["access_token", "refresh_token", "token"]) {
		if (key in mail) throw new Error(`the listing has a ${key}`);
	}
	if (!mail.has_refresh_token || mail.expired) throw new Error("the stored token isn't usable");
	const provider = new URL(mail.endpoint).origin;
	const issued = await (await fetch(`${provider}/test/issued`)).json();
	if (issued.length === 0) throw new Error("the provider issued no token");
	const leaked = issued.filter((t) => seen.some((body) => body.includes(t)));
	if (leaked.length) throw new Error(`${leaked.length} token(s) reached the browser`);
	console.log(`     ${seen.length} responses checked: no token among them`);
});

const video = page.video();
await ctx.close();
if (video) await rename(await video.path(), `${VIDEO}/connect-in-chat.webm`);
await browser.close();
console.log("PASS");
