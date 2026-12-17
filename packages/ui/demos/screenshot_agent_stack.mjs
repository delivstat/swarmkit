// Screenshot the Gates page's tool-call card for a desktop created from an agent-written stack
// (#1183): the person sees the whole stack (hash, findings, every file) under "What it will run".
// See demos/seed_agent_stack_gate.py for the setup.
//
//   pnpm --filter @swarmkit/ui exec node demos/screenshot_agent_stack.mjs [outdir]

import { chromium } from "@playwright/test";

const out = process.argv[2] ?? ".";
const UI = process.env.UI_ORIGIN ?? "http://127.0.0.1:3009";

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1440, height: 1400 } });
page.on("console", (m) => {
	if (m.type() === "error") console.log("console error:", m.text());
});

await page.goto(`${UI}/gates`, { waitUntil: "networkidle" });
await page.waitForSelector("text=What it will run", { timeout: 20000 });
await page.waitForTimeout(800);
await page.screenshot({ path: `${out}/gates-agent-stack.png`, fullPage: true });
const shown = await page
	.locator("pre", { hasText: "--- compose.yaml" })
	.innerText();
console.log("files shown:", (shown.match(/^--- /gm) ?? []).length);
await browser.close();
