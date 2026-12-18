// The Files Dot's flow test (design/details/dots-files.md, slice 4): attach a file in the chat,
// it goes to the chat's own simple-kb base, ask about it, and the answer cites the file.
//
// Prereqs:
//   uv run python packages/runtime/demos/dots_files_serve.py --port 8199 --env-out /tmp/dots-files.env
//   set -a; . /tmp/dots-files.env; set +a; SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev
//
//   SESSION_SECRET=… node scripts/files-flow.mjs [--shots docs/screenshots] [--video <dir>]
//
// --video records the run at a watchable pace (files-dot.webm in <dir>); the page is compiled
// first, so the recording doesn't open on a blank dev-server build.
//
// Exits non-zero, naming the step, if any step fails.

import { mkdir, rename } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const BASE = process.env.APP_URL ?? "http://localhost:3500";
const FILE = fileURLToPath(new URL("./fixtures/q3-report.md", import.meta.url));
const args = process.argv.slice(2);
const SHOTS = args.includes("--shots") ? args[args.indexOf("--shots") + 1] : undefined;
const VIDEO = args.includes("--video") ? args[args.indexOf("--video") + 1] : undefined;
const SIZE = { width: 1440, height: 900 };
/** A pause a viewer can follow; none when not recording. */
const beat = (ms) => (VIDEO ? new Promise((r) => setTimeout(r, ms)) : Promise.resolve());

const browser = await chromium.launch();
if (VIDEO) {
	// Compile the page before recording starts.
	const warm = await browser.newContext({ viewport: SIZE });
	await warm.addCookies([
		{
			name: "dot_session",
			value: await signedCookie(process.env.SESSION_SECRET ?? ""),
			domain: new URL(BASE).hostname,
			path: "/",
		},
	]);
	await (await warm.newPage()).goto(`${BASE}/dots/files`, { timeout: 600_000 }).catch(() => {});
	await warm.close();
}
const ctx = await browser.newContext({
	viewport: SIZE,
	...(VIDEO ? { recordVideo: { dir: VIDEO, size: SIZE } } : {}),
});
const page = await ctx.newPage();
page.on("pageerror", (err) => console.error("[pageerror]", err.message));

let n = 0;
async function shot(name) {
	if (!SHOTS) return;
	await mkdir(SHOTS, { recursive: true });
	n += 1;
	await page.screenshot({ path: `${SHOTS}/files-0${n}-${name}.png` });
}

let failed = false;
async function step(name, fn) {
	const t = Date.now();
	try {
		await fn();
		console.log(`ok   ${name} (${((Date.now() - t) / 1000).toFixed(1)} s)`);
	} catch (err) {
		failed = true;
		console.log(`FAIL ${name}: ${err.message.split("\n")[0]}`);
		await page.screenshot({ path: "files-flow-failure.png" }).catch(() => {});
		await browser.close();
		process.exit(1);
	}
}

async function signedCookie(secret) {
	const now = Math.floor(Date.now() / 1000);
	const b64 = (buf) => Buffer.from(buf).toString("base64url");
	const body = b64(JSON.stringify({ owner: "owner", iat: now, exp: now + 3600, jti: "filestest" }));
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

await step("open the Files Dot", async () => {
	if (!process.env.SESSION_SECRET) throw new Error("set SESSION_SECRET (dots' own)");
	const { hostname } = new URL(BASE);
	const value = await signedCookie(process.env.SESSION_SECRET);
	await ctx.addCookies([{ name: "dot_session", value, domain: hostname, path: "/" }]);
	await page.goto(`${BASE}/dots/files`, { timeout: 600_000 });
	await page.getByText("Attach files with +").waitFor({ timeout: 60_000 });
	await shot("greeting");
	await beat(1500);
});

await step("attach a file: it uploads to the chat's base", async () => {
	const uploaded = page.waitForResponse(
		(r) => r.url().includes("/api/files?") && r.request().method() === "POST",
		{ timeout: 60_000 },
	);
	await page.locator('input[type="file"]').first().setInputFiles(FILE);
	const res = await uploaded;
	if (res.status() !== 201) throw new Error(`upload answered ${res.status()}`);
	await page.getByText("q3-report.md").first().waitFor({ timeout: 30_000 });
	await shot("attached");
	await beat(1500);
});

await step("ask about it: the agent waits for the file, searches, and cites it", async () => {
	const box = page.getByRole("textbox").first();
	if (VIDEO) await box.pressSequentially("What was the Q3 total?", { delay: 60 });
	else await box.fill("What was the Q3 total?");
	await box.press("Enter");
	await page.getByText("4.2 million euros").first().waitFor({ timeout: 120_000 });
	await page.getByText("Source: q3-report.md").first().waitFor({ timeout: 10_000 });
	await shot("answer");
	await beat(4000);
});

const video = page.video();
await ctx.close();
if (video) await rename(await video.path(), `${VIDEO}/files-dot.webm`);
await browser.close();
console.log(failed ? "FAIL" : "PASS");
