// A site with no connection at all (design/details/connect-in-chat.md §4, slices 6b and 6c). The
// Mail Dot is asked for Ledger Post, a stand-in webmail site with only a sign-in page. Nothing in the
// listing fits, so it falls back to a disposable desktop, fills in the username, and asks to type the
// stored Ledger Post password: the chat first asks for the password (not stored yet), then for
// approval to type it. Then it signs in.
//
// Checks: the desktop panel opens in the chat; the password went only to the secret route and no
// response carried it; the stand-in site recorded the sign-in (so the right value was typed); and
// the desktop and its stack are gone after the run.
//
// Prereqs (Docker):
//   uv run python packages/runtime/demos/dots_desktop_fallback_serve.py --port 8199
//   SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev -p 3500
//
//   SESSION_SECRET=… node scripts/desktop-fallback-flow.mjs [--shots <dir>] [--video <dir>]
//
// Exits non-zero, naming the step, if any step fails.

import { execFileSync } from "node:child_process";
import { mkdir, readFile, rename } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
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
		JSON.stringify({ owner: "owner", iat: now, exp: now + 3600, jti: "fallbacktest" }),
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
	await target.screenshot({ path: `${SHOTS}/fallback-${String(n).padStart(2, "0")}-${name}.png` });
}

async function step(name, fn) {
	const t = Date.now();
	try {
		await fn();
		console.log(`ok   ${name} (${((Date.now() - t) / 1000).toFixed(1)} s)`);
	} catch (err) {
		console.log(`FAIL ${name}: ${err.message.split("\n")[0]}`);
		await page.screenshot({ path: "desktop-fallback-flow-failure.png" }).catch(() => {});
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

// The demo value Ledger Post's stack accepts (dots_desktop_fallback_serve.py).
const PASSWORD = "lp-Demo-4417";
const ANSWER = "Ledger Post: 2 unread.";
const card = page.getByTestId("connect-card");
const approval = page.getByTestId("approval-card");

function docker(...argv) {
	return execFileSync("docker", argv, { encoding: "utf8" }).trim();
}

function stackContainer() {
	return docker("ps", "-q", "--filter", "label=com.docker.compose.service=ledger-post");
}

await step("open the Mail Dot", async () => {
	await page.goto(`${BASE}/dots/mail`, { timeout: 600_000 });
	await page.getByRole("textbox").first().waitFor({ timeout: 60_000 });
	await beat(1200);
});

await step("ask for Ledger Post: nothing fits, so it opens a desktop in the chat", async () => {
	await ask("Check my Ledger Post mail");
	await page.getByTestId("desktop-panel").waitFor({ timeout: 300_000 });
	await shot("desktop-opened");
});

await step("the password isn't stored: the chat asks for it", async () => {
	await card.waitFor({ timeout: 300_000 });
	if ((await card.getAttribute("data-kind")) !== "stored") throw new Error("not a stored card");
	await card.getByText("Connect Ledger Post to continue").waitFor();
	await shot("password-card");
	await beat(2000);
	const field = card.getByLabel(/Ledger Post/);
	if ((await field.getAttribute("type")) !== "password") throw new Error("the field isn't masked");
	if (VIDEO) await field.pressSequentially(PASSWORD, { delay: 40 });
	else await field.fill(PASSWORD);
	await beat(800);
	await card.getByRole("button", { name: "Save and continue" }).click();
});

await step("then for approval to type it, beside the page it goes into", async () => {
	await approval.waitFor({ timeout: 120_000 });
	await approval.getByText("desktop_type_secret").first().waitFor();
	await approval.getByText("ledger-post").first().waitFor();
	await page.getByTestId("desktop-screen").waitFor();
	await shot("approve-typing");
	await beat(2500);
	await approval.getByRole("button", { name: "Approve" }).click();
});

await step("approved: it signs in and reads the inbox", async () => {
	await page.getByText(ANSWER).first().waitFor({ timeout: 180_000 });
	if ((await card.count()) || (await approval.count())) throw new Error("a card stayed");
	await shot("signed-in");
	await beat(3000);
});

await step("the site recorded the sign-in: the right value was typed", async () => {
	// The stand-in's /data, in its stack's folder; dots_desktop_fallback_serve.py says where.
	const data = (await readFile(join(tmpdir(), "ledger-post-data.path"), "utf8")).trim();
	const signins = await readFile(join(data, "signins"), "utf8");
	if (signins.trim().split("\n").at(-1) !== "priya") throw new Error(`signins: ${signins}`);
});

await step("the password went only to the secret route, and nothing returned it", async () => {
	const carried = sent.filter((r) => r.body.includes(PASSWORD));
	const routes = [...new Set(carried.map((r) => `${r.method} ${new URL(r.url).pathname}`))];
	if (routes.length !== 1 || routes[0] !== "PUT /api/connect/ledger-post/secret")
		throw new Error(`the password was sent to: ${routes.join(", ") || "nowhere"}`);
	if (seen.some((body) => body.includes(PASSWORD)))
		throw new Error("a response carried the password");
	console.log(`     ${sent.length} requests and ${seen.length} responses checked`);
});

await step("the run's end takes the desktop and its stack with it", async () => {
	for (let i = 0; i < 60 && stackContainer(); i += 1) await page.waitForTimeout(1000);
	if (stackContainer()) throw new Error("the stack is still running");
});

const video = page.video();
await ctx.close();
if (video) await rename(await video.path(), `${VIDEO}/desktop-fallback.webm`);
await browser.close();
console.log("PASS");
