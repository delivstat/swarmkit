// The responsive shell's check (#1269). At a phone, tablet and desktop width:
//   - no page scrolls sideways, and the content gets the whole width on a phone;
//   - phone: the sidebar is a drawer, off screen and untabbable until the menu opens it; Escape,
//     the backdrop and following a link each close it;
//   - md and up: the sidebar sits beside the content and collapses to an icon rail, which a
//     reload remembers (cookie), and expands again;
//   - the desktop panel: beside the chat from `lg` up; below it a sheet over the chat that opens by
//     itself when a desktop approval arrives, closes back to the chat, and reopens from the bar.
// The chat's run is a canned AG-UI stream (two desktop actions with screenshots, then an approval)
// served by Playwright in place of /api/ag-ui, so no runtime, model or desktop is needed.
//
// Prereqs: the app on APP_URL (any SWARMKIT_URL; page loads only), e.g.
//   SWARMKIT_URL=http://127.0.0.1:8099 pnpm dev -p 3500
//   SESSION_SECRET=… node scripts/responsive-flow.mjs [--shots docs/screenshots]
//
// Exits non-zero, naming the step, if any step fails.

import { mkdir } from "node:fs/promises";
import { chromium } from "playwright";

const BASE = process.env.APP_URL ?? "http://localhost:3500";
const args = process.argv.slice(2);
const SHOTS = args.includes("--shots") ? args[args.indexOf("--shots") + 1] : undefined;
const SIZES = {
	phone: { width: 390, height: 844 },
	tablet: { width: 820, height: 1180 },
	desktop: { width: 1440, height: 900 },
};
const ROUTES = [
	"/dots/morning-brief",
	"/dots/operator",
	"/dots/new",
	"/connections",
	"/usage",
	"/spaces",
	"/spaces/new",
];
const OPERATOR = "/dots/operator";

let failed = false;
function check(ok, step) {
	console.log(`${ok ? "PASS" : "FAIL"} ${step}`);
	if (!ok) failed = true;
}

async function signedCookie(secret) {
	const now = Math.floor(Date.now() / 1000);
	const b64 = (buf) => Buffer.from(buf).toString("base64url");
	const body = b64(
		JSON.stringify({ owner: "owner", iat: now, exp: now + 3600, jti: "responsive" }),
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
if (SHOTS) await mkdir(SHOTS, { recursive: true });
const shot = async (page, name) => {
	if (SHOTS) await page.screenshot({ path: `${SHOTS}/responsive-${name}.png` });
};

// A screen for the canned screenshots: a plain page rendered once.
const screenPng = await (async () => {
	const p = await browser.newPage({ viewport: { width: 1024, height: 640 } });
	await p.setContent(
		`<body style="margin:0;background:#2b2f36;font:24px sans-serif;color:#eee;display:grid;place-items:center;height:100vh">
		 <div style="background:#fff;color:#111;padding:40px 60px;border-radius:8px">Orders · #7193 · <b>Save</b></div></body>`,
	);
	const png = await p.screenshot();
	await p.close();
	return png;
})();

function cannedRun() {
	const thread = "operator:default";
	const ev = [
		{ type: "RUN_STARTED", threadId: thread, runId: "r1", metadata: { jobId: "job-responsive" } },
	];
	const call = (id, tool, a, ref, action) =>
		ev.push(
			{ type: "TOOL_CALL_START", toolCallId: id, toolCallName: tool },
			{ type: "TOOL_CALL_ARGS", toolCallId: id, delta: JSON.stringify(a) },
			{ type: "TOOL_CALL_END", toolCallId: id },
			{
				type: "TOOL_CALL_RESULT",
				toolCallId: id,
				messageId: `m-${id}`,
				role: "tool",
				content: [
					{ type: "text", text: "ok" },
					{
						type: "image",
						source: { type: "url", value: `/api/artifacts/raw/${ref}`, mimeType: "image/png" },
						metadata: { desktopId: "desk-1", action, sha256: `sha-${ref}` },
					},
				],
			},
		);
	call("c1", "desktop-create", { profile: "order-desk" }, "s1", "create");
	call("c2", "desktop-click", { desktop_id: "desk-1", x: 512, y: 320 }, "s2", "click");
	ev.push({
		type: "RUN_FINISHED",
		threadId: thread,
		runId: "r1",
		outcome: {
			type: "interrupt",
			interrupts: [
				{
					id: "i1",
					reason: "approval",
					message: "Click Save on order 7193?",
					metadata: { tool: "desktop_click", desktopId: "desk-1", arguments: { x: 600, y: 320 } },
				},
			],
		},
	});
	return ev.map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
}

async function newPage(size) {
	const ctx = await browser.newContext({ viewport: size });
	await ctx.addCookies([cookie]);
	await ctx.route("**/api/ag-ui?*", (route) =>
		route.request().method() === "POST"
			? route.fulfill({ status: 200, contentType: "text/event-stream", body: cannedRun() })
			: route.continue(),
	);
	await ctx.route("**/api/artifacts/raw/**", (route) =>
		route.fulfill({ status: 200, contentType: "image/png", body: screenPng }),
	);
	return { ctx, page: await ctx.newPage() };
}

async function open(page, route) {
	await page.goto(BASE + route, { waitUntil: "load" });
	await page.waitForSelector("[data-testid=sidebar]");
	await page.waitForTimeout(800);
}

const layout = (page) =>
	page.evaluate(() => {
		const aside = document.querySelector("[data-testid=sidebar]").getBoundingClientRect();
		const main = document.querySelector("main").getBoundingClientRect();
		const sideways =
			document.documentElement.scrollWidth > window.innerWidth ||
			[...document.querySelectorAll("main")].some((m) => m.scrollWidth > m.clientWidth + 1);
		return {
			sidebar: aside.right > 0 ? Math.round(aside.width) : 0,
			main: Math.round(main.width),
			sideways,
		};
	});

async function sendMessage(page) {
	const box = page.getByPlaceholder(/Message /);
	await box.fill("Mark order 7193 shipped");
	await box.press("Enter");
}

// ---------------------------------------------------------------------------------------------
for (const [label, size] of Object.entries(SIZES)) {
	const { ctx, page } = await newPage(size);
	for (const route of ROUTES) {
		await open(page, route);
		const m = await layout(page);
		check(!m.sideways, `${label} ${route}: nothing scrolls sideways`);
		if (label === "phone")
			check(
				m.main === size.width,
				`${label} ${route}: content is the full ${size.width}px (got ${m.main})`,
			);
	}
	await ctx.close();
}

// --- phone: the drawer --------------------------------------------------------------------------
{
	const { ctx, page } = await newPage(SIZES.phone);
	await open(page, "/dots/morning-brief");
	const sidebar = page.getByTestId("sidebar");
	check((await layout(page)).sidebar === 0, "phone: the sidebar starts off screen");
	check(
		(await sidebar.getAttribute("inert")) !== null,
		"phone: the closed drawer's links can't be tabbed to",
	);
	await shot(page, "phone-chat");

	await page.getByRole("button", { name: "Open menu" }).click();
	await page.waitForTimeout(300);
	check(
		(await sidebar.getAttribute("data-open")) === "true" && (await layout(page)).sidebar > 0,
		"phone: the menu opens the drawer",
	);
	check((await sidebar.getAttribute("inert")) === null, "phone: the open drawer can be used");
	await shot(page, "phone-drawer");

	await page.keyboard.press("Escape");
	await page.waitForTimeout(300);
	check((await sidebar.getAttribute("data-open")) === "false", "phone: Escape closes the drawer");

	await page.getByRole("button", { name: "Open menu" }).click();
	await page.mouse.click(380, 420); // the backdrop, right of the drawer
	await page.waitForTimeout(300);
	check(
		(await sidebar.getAttribute("data-open")) === "false",
		"phone: tapping the backdrop closes the drawer",
	);

	await page.getByRole("button", { name: "Open menu" }).click();
	await sidebar.getByRole("link", { name: "Connections" }).click();
	await page.waitForURL("**/connections");
	await page.waitForTimeout(300);
	check(
		(await sidebar.getAttribute("data-open")) === "false",
		"phone: following a link closes the drawer",
	);
	await shot(page, "phone-connections");
	await ctx.close();
}

// --- md and up: the rail ------------------------------------------------------------------------
for (const label of ["tablet", "desktop"]) {
	const { ctx, page } = await newPage(SIZES[label]);
	await open(page, "/dots/morning-brief");
	check(
		(await layout(page)).sidebar === 240,
		`${label}: the sidebar sits beside the content at 240px`,
	);
	await page.getByRole("button", { name: "Collapse sidebar" }).click();
	await page.waitForTimeout(400);
	const railed = await layout(page);
	check(
		railed.sidebar === 56,
		`${label}: collapse leaves a 56px icon rail (got ${railed.sidebar})`,
	);
	check(
		(await page.getByTestId("sidebar").getByRole("link", { name: "Morning Brief" }).count()) === 1,
		`${label}: the rail's icons keep their names`,
	);
	if (label === "desktop") await shot(page, "desktop-rail");
	await page.reload({ waitUntil: "load" });
	await page.waitForSelector("[data-testid=sidebar]");
	check((await layout(page)).sidebar === 56, `${label}: a reload keeps the rail`);
	await page.getByRole("button", { name: "Expand sidebar" }).click();
	await page.waitForTimeout(400);
	check((await layout(page)).sidebar === 240, `${label}: expand brings the names back`);
	await ctx.close();
}

// --- the desktop panel ---------------------------------------------------------------------------
{
	const { ctx, page } = await newPage(SIZES.phone);
	await open(page, OPERATOR);
	await sendMessage(page);
	const sheet = page.getByTestId("desktop-sheet");
	await sheet.waitFor({ state: "attached", timeout: 15000 });
	await page.waitForTimeout(800);
	check(
		(await sheet.getAttribute("data-open")) === "true",
		"phone: an approval opens the desktop sheet by itself",
	);
	const box = await sheet.boundingBox();
	check(
		box && box.width === SIZES.phone.width && box.height === SIZES.phone.height,
		"phone: the sheet covers the screen",
	);
	check(
		await page.getByText("Click Save on order 7193?").isVisible(),
		"phone: the approval is on the sheet",
	);
	await shot(page, "phone-desktop-sheet");

	await page.getByRole("button", { name: "Back to the chat" }).click();
	await page.waitForTimeout(300);
	check(
		(await sheet.getAttribute("data-open")) === "false",
		"phone: the sheet closes back to the chat",
	);
	const bar = page.getByTestId("desktop-sheet-open");
	check(
		(await bar.textContent())?.includes("an approval is waiting"),
		"phone: the bar says an approval is waiting",
	);
	await shot(page, "phone-desktop-bar");
	await bar.click();
	await page.waitForTimeout(300);
	check((await sheet.getAttribute("data-open")) === "true", "phone: the bar reopens the sheet");
	await ctx.close();
}
{
	const { ctx, page } = await newPage(SIZES.desktop);
	await open(page, OPERATOR);
	await sendMessage(page);
	const panel = page.getByTestId("desktop-panel");
	await panel.waitFor({ timeout: 15000 });
	await page.waitForTimeout(800);
	const p = await panel.boundingBox();
	check(p && p.x > 500 && p.height > 700, "desktop: the panel sits beside the chat");
	check(!(await page.getByTestId("desktop-sheet-open").isVisible()), "desktop: no sheet bar");
	await shot(page, "desktop-panel");
	await ctx.close();
}

await browser.close();
if (failed) process.exit(1);
console.log("all steps passed");
