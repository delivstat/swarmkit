// The Operator Dot designs a desktop (design/details/agent-designed-desktops.md, slice 4): ask in the
// chat, the approval card shows the desktop it designed (packages, network, limits), approve it in
// the panel, the desktop's screenshot appears, then the Desktops page shows the design with its
// installed versions, and it can be shared and unshared there.
//
// Prereqs:
//   uv run python packages/runtime/demos/dots_designed_desktop_serve.py --port 8199   # needs docker
//   SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev                                        # dots on :3500
//
//   node scripts/designed-desktop-flow.mjs [--shots docs/screenshots] [--video <dir>]
//
// Exits non-zero, naming the step, if any step fails.

import { mkdir } from "node:fs/promises";
import { chromium } from "playwright";

const BASE = process.env.APP_URL ?? "http://127.0.0.1:3500";
const args = process.argv.slice(2);
const opt = (name) => {
	const i = args.indexOf(name);
	return i >= 0 ? args[i + 1] : undefined;
};
const SHOTS = opt("--shots");
const VIDEO = opt("--video");

const browser = await chromium.launch();
const ctx = await browser.newContext({
	viewport: { width: 1440, height: 900 },
	...(VIDEO ? { recordVideo: { dir: VIDEO, size: { width: 1440, height: 900 } } } : {}),
});
const page = await ctx.newPage();
page.on("pageerror", (err) => console.error("[pageerror]", err.message));

const urls = [];
page.on("framenavigated", (f) => {
	if (f === page.mainFrame()) urls.push(f.url());
});

let n = 0;
async function shot(name) {
	if (!SHOTS) return;
	await mkdir(SHOTS, { recursive: true });
	n += 1;
	await page.screenshot({ path: `${SHOTS}/designed-${String(n).padStart(2, "0")}-${name}.png` });
}

async function step(name, fn) {
	const t0 = Date.now();
	try {
		await fn();
		console.log(`ok   ${name} (${((Date.now() - t0) / 1000).toFixed(1)} s)`);
	} catch (err) {
		console.log(`FAIL ${name}: ${err.message.split("\n")[0]}`);
		await page.screenshot({ path: "designed-desktop-flow-failure.png" }).catch(() => {});
		await ctx.close();
		await browser.close();
		process.exit(1);
	}
}

// With SESSION_SECRET set (the dev server's), sign the session cookie the way lib/session.ts
// does instead of typing a password: handy when the password hash in the environment can't be
// passed through cleanly (Next expands `$` in a value its .env files also define).
async function signedCookie(secret) {
	const now = Math.floor(Date.now() / 1000);
	const b64 = (buf) => Buffer.from(buf).toString("base64url");
	const body = b64(JSON.stringify({ owner: "owner", iat: now, exp: now + 3600, jti: "flowtest" }));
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

await step("log in", async () => {
	if (process.env.SESSION_SECRET) {
		const { hostname } = new URL(BASE);
		const value = await signedCookie(process.env.SESSION_SECRET);
		await ctx.addCookies([{ name: "dot_session", value, domain: hostname, path: "/" }]);
		// The first visit compiles the page in dev, which can take minutes.
		await page.goto(`${BASE}/dots/operator`, { timeout: 600_000 });
		if (new URL(page.url()).pathname !== "/dots/operator")
			throw new Error("the session was refused");
		await page.waitForTimeout(1500);
		await shot("greeting");
		return;
	}
	await page.goto(`${BASE}/login?next=/dots/operator`);
	await page.fill("input[name=username]", "owner");
	await page.fill("input[name=password]", "change-me");
	await Promise.all([
		page.waitForURL((u) => u.pathname === "/dots/operator"),
		page.click("button[type=submit]"),
	]);
	await page.waitForTimeout(1500);
	await shot("greeting");
});

const chatUrl = page.url();

await step("ask in the chat", async () => {
	const composer = page.locator("textarea").first();
	await composer.fill("Open example.com and tell me what it says");
	await composer.press("Enter");
});

await step("the card shows the desktop it designed", async () => {
	const card = page.getByTestId("approval-card");
	await card.waitFor({ timeout: 120_000 });
	const text = await card.innerText();
	for (const want of [
		"The desktop it designed",
		"apps and packages (1): firefox-esr",
		"any public website, nothing on the local network",
		"4096 MB memory",
		"lowered from 8192",
	]) {
		if (!text.includes(want)) throw new Error(`the card lacks "${want}"`);
	}
	await shot("design-card");
});

await step("approve the design", async () => {
	await page.getByTestId("approval-card").getByRole("button", { name: "Approve" }).click();
	await page.getByTestId("approval-card").waitFor({ state: "detached", timeout: 30_000 });
});

await step("the desktop it built shows the page", async () => {
	// Building the image the first time takes a few minutes; later runs reuse it.
	await page.getByTestId("desktop-screen").waitFor({ timeout: 900_000 });
	await page.waitForFunction(
		() => {
			const img = document.querySelector("[data-testid=desktop-screen]");
			return img instanceof HTMLImageElement && img.complete && img.naturalWidth > 0;
		},
		null,
		{ timeout: 60_000 },
	);
	await page.waitForTimeout(500);
	await shot("desktop");
});

await step("the run finishes and the desktop is removed", async () => {
	await page.getByText("Desktop ended").waitFor({ timeout: 180_000 });
	await shot("ended");
	if (page.url() !== chatUrl) throw new Error(`the page changed to ${page.url()}`);
});

let card;
await step("the Desktops page shows the design, approved, with installed versions", async () => {
	await page.goto(`${BASE}/desktops`, { timeout: 600_000 });
	card = page.locator(`[data-testid^="desktop-profile-agent:web-reader@"]`);
	await card.waitFor({ timeout: 30_000 });
	const text = await card.innerText();
	for (const want of ["Firefox for reading public web pages.", "Approved by you", "Private"]) {
		if (!text.toLowerCase().includes(want.toLowerCase())) throw new Error(`lacks "${want}"`);
	}
	await card.getByText(/Installed when last built/).click();
	if (!(await card.innerText()).match(/firefox-esr \d/)) throw new Error("no installed version");
	await card.getByText(/Desktops made from it/).click();
	await shot("desktops-page");
});

await step("share it, then unshare it", async () => {
	await card.getByLabel("Share with").fill("bob");
	await card.getByRole("button", { name: "Share", exact: true }).click();
	await card.getByText("shared with bob").waitFor({ timeout: 15_000 });
	await shot("shared");
	await card.getByRole("button", { name: "Stop sharing with bob" }).click();
	await card.getByText("private").waitFor({ timeout: 15_000 });
});

await step("delete it", async () => {
	page.once("dialog", (d) => d.accept());
	await card.getByRole("button", { name: "Delete" }).click();
	await card.waitFor({ state: "detached", timeout: 15_000 });
	await page.getByText("No desktops yet").waitFor({ timeout: 15_000 });
	await shot("deleted");
});

await ctx.close();
await browser.close();
console.log("PASS");
