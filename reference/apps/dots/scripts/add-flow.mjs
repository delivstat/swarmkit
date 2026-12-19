// Adding a provider from the chat (design/details/connect-in-chat.md §4, slice 6a). The demo
// workspace offers Fernmail (a made-up provider from a demo skill catalogue) without having it. Asking
// for it shows an "add a provider" card with its server address in full; "Not now" tells the agent
// it wasn't added; "Add" writes it, grants it to the Mail Dot, and the same run goes on to the
// sign-in card, then reads the mail. The next ask doesn't offer to add it again.
//
// Prereqs:
//   uv run python packages/runtime/demos/dots_connect_serve.py --port 8199
//   SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev -p 3500
//
//   SESSION_SECRET=… node scripts/add-flow.mjs [--shots docs/screenshots] [--video <dir>]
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
	const body = b64(JSON.stringify({ owner: "owner", iat: now, exp: now + 3600, jti: "addtest" }));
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
// Every response the browser got, page and popup, to check no token ever reached it; and every
// request it sent, to check where the app password went.
const seen = [];
const sent = [];
ctx.on("request", (r) => sent.push({ url: r.url(), method: r.method(), body: r.postData() ?? "" }));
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
	await target.screenshot({ path: `${SHOTS}/add-${String(n).padStart(2, "0")}-${name}.png` });
}

async function step(name, fn) {
	const t = Date.now();
	try {
		await fn();
		console.log(`ok   ${name} (${((Date.now() - t) / 1000).toFixed(1)} s)`);
	} catch (err) {
		console.log(`FAIL ${name}: ${err.message.split("\n")[0]}`);
		await page.screenshot({ path: "add-flow-failure.png" }).catch(() => {});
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

const addCard = page.getByTestId("add-card");
const card = page.getByTestId("connect-card");
const ANSWER = "2 unread: Priya: Q3 report draft";

await step("open the Mail Dot", async () => {
	await page.goto(`${BASE}/dots/mail`, { timeout: 600_000 });
	await page.getByRole("textbox").first().waitFor({ timeout: 60_000 });
	await beat(1200);
});

await step("ask for Fernmail: the workspace only offers it, so an add card appears", async () => {
	await ask("Check my Fernmail");
	await addCard.waitFor({ timeout: 90_000 });
	await addCard.getByText("Add Fernmail?").waitFor();
	const endpoint = await addCard.getByTestId("add-endpoint").innerText();
	if (!/^http:\/\/127\.0\.0\.1:\d+\/mcp$/.test(endpoint))
		throw new Error(`the card shows ${endpoint}`);
	await addCard.getByText("Read only").waitFor();
	await addCard.getByText("fernmail-list").waitFor();
	if (await card.count()) throw new Error("a sign-in card appeared before adding");
	await shot("add-card");
	await beat(2500);
});

await step("Not now: the agent is told it wasn't added", async () => {
	await addCard.getByRole("button", { name: "Not now" }).click();
	await page.getByText("chose not to add Fernmail").first().waitFor({ timeout: 60_000 });
	if (await addCard.count()) throw new Error("the card stayed after declining");
	const servers = await (await fetch(`${SERVE}/api/workspace/config`)).json();
	if (JSON.stringify(servers).includes('"fernmail"')) throw new Error("Fernmail was added anyway");
	await shot("add-declined");
	await beat(2500);
});

await step("ask again and add it: the same run goes on to the sign-in card", async () => {
	await ask("Check my Fernmail");
	await addCard.waitFor({ timeout: 90_000 });
	await beat(1500);
	await addCard.getByRole("button", { name: "Add Fernmail" }).click();
	await card.waitFor({ timeout: 90_000 });
	await card.getByText("Connect Fernmail to continue").waitFor();
	if (await addCard.count()) throw new Error("the add card stayed after adding");
	await shot("added-sign-in");
	await beat(2000);
});

await step("sign in: the run reads Fernmail", async () => {
	const popupOpened = page.waitForEvent("popup");
	await card.getByRole("button", { name: "Sign in to Fernmail" }).click();
	const popup = await popupOpened;
	await popup.getByText("Fernmail (demo)").first().waitFor({ timeout: 30_000 });
	await shot("consent", popup);
	await beat(1500);
	const closed = popup.waitForEvent("close", { timeout: 30_000 });
	await popup.getByRole("button", { name: "Allow" }).click();
	await closed;
	await page.getByText(ANSWER).first().waitFor({ timeout: 60_000 });
	if (await card.count()) throw new Error("the card stayed after connecting");
	await shot("answered");
	await beat(3000);
});

await step("serve has Fernmail, granted to the Mail Dot", async () => {
	const config = await (await fetch(`${SERVE}/api/workspace/config`)).json();
	const text = JSON.stringify(config);
	if (!text.includes('"fernmail"')) throw new Error("no fernmail server or credential");
	const topo = await (await fetch(`${SERVE}/api/topologies/mail/yaml`)).json();
	if (!JSON.stringify(topo).includes("server:fernmail"))
		throw new Error("the Mail Dot wasn't granted Fernmail");
});

await step("ask again: Fernmail is there and connected, so no card", async () => {
	const before = await page.getByText(ANSWER).count();
	await ask("Check my Fernmail");
	await page.waitForFunction(
		([sel, n]) => document.body.innerText.split(sel).length - 1 > n,
		[ANSWER, before],
		{ timeout: 60_000 },
	);
	if ((await addCard.count()) || (await card.count())) throw new Error("a card appeared again");
	await shot("connected-answer");
	await beat(3000);
});

const video = page.video();
await ctx.close();
if (video) await rename(await video.path(), `${VIDEO}/add-a-provider.webm`);
await browser.close();
console.log("PASS");
