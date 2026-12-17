// The Operator Dot's one-flow test (design/details/dots-operator.md, test plan): ask in the chat,
// the desktop panel opens beside it, the stack approval is answered in the panel, the desktop's
// screenshots follow the agent's moves, and the page never changes.
//
// Prereqs:
//   uv run python packages/runtime/demos/dots_operator_serve.py --port 8199     # needs docker
//   SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev                                  # dots on :3500
//
//   node scripts/operator-flow.mjs [--shots docs/screenshots] [--video <dir>]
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
	await page.screenshot({ path: `${SHOTS}/operator-${String(n).padStart(2, "0")}-${name}.png` });
}

async function step(name, fn) {
	const t0 = Date.now();
	try {
		await fn();
		console.log(`ok   ${name} (${((Date.now() - t0) / 1000).toFixed(1)} s)`);
	} catch (err) {
		console.log(`FAIL ${name}: ${err.message.split("\n")[0]}`);
		await page.screenshot({ path: "operator-flow-failure.png" }).catch(() => {});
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
	await composer.fill("Mark order 7193 shipped with tracking 1Z999AA10123456784");
	await composer.press("Enter");
});

await step("the approval for the agent's stack appears in the panel", async () => {
	const card = page.getByTestId("approval-card");
	await card.waitFor({ timeout: 90_000 });
	const panel = page.getByTestId("desktop-panel");
	if (!(await panel.isVisible())) throw new Error("the card is not in the desktop panel");
	const text = await card.innerText();
	if (!text.includes("desktop_create")) throw new Error("the card does not name desktop_create");
	if (!text.includes("busybox:1.36")) throw new Error("the card does not show the stack's files");
	await shot("approval-in-panel");
});

await step("approve it from the panel", async () => {
	await page.getByTestId("approval-card").getByRole("button", { name: "Approve" }).click();
	await page.getByTestId("approval-card").waitFor({ state: "detached", timeout: 30_000 });
});

await step("the desktop's screenshot appears", async () => {
	await page.getByTestId("desktop-screen").waitFor({ timeout: 120_000 });
	await page.waitForFunction(
		() => {
			const img = document.querySelector("[data-testid=desktop-screen]");
			return img instanceof HTMLImageElement && img.complete && img.naturalWidth > 0;
		},
		null,
		{ timeout: 30_000 },
	);
	await page.waitForTimeout(500);
	await shot("desktop-open");
});

await step("reloading mid-run rebuilds the panel from the job", async () => {
	const before = await page
		.getByTestId("filmstrip")
		.locator("button")
		.count()
		.catch(() => 0);
	await page.reload({ timeout: 120_000 });
	await page.getByTestId("desktop-panel").waitFor({ timeout: 60_000 });
	await page.getByTestId("desktop-screen").waitFor({ timeout: 60_000 });
	const after = await page
		.getByTestId("filmstrip")
		.locator("button")
		.count()
		.catch(() => 1);
	if (after < Math.max(before, 1)) throw new Error(`frames before ${before}, after ${after}`);
	await shot("after-reload");
});

await step("the screen follows the agent's clicks and typing", async () => {
	await page.getByTestId("filmstrip").waitFor({ timeout: 60_000 });
	await page.waitForFunction(
		() =>
			[...document.querySelectorAll("[data-testid=filmstrip] button")].some((b) =>
				b.textContent?.startsWith("type"),
			),
		null,
		{ timeout: 90_000 },
	);
	await page.waitForTimeout(400);
	await shot("typing");
});

await step("the run finishes and the desktop is shown as ended", async () => {
	await page.getByText("Desktop ended").waitFor({ timeout: 120_000 });
	await page.waitForTimeout(400);
	await shot("ended");
});

await step("the page never changed", async () => {
	const after = urls.filter((u) => !u.includes("/login"));
	if (page.url() !== chatUrl || after.some((u) => u !== chatUrl)) {
		throw new Error(`navigated: ${after.join(" → ")}`);
	}
});

await step("an earlier frame can be picked from the filmstrip", async () => {
	await page.getByTestId("filmstrip").locator("button").first().click();
	await page.waitForTimeout(300);
	await shot("filmstrip-pick");
});

await ctx.close();
await browser.close();
console.log("PASS");
