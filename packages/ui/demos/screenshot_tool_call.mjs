// Screenshot the Gates page's tool-call card (#1168) against a REAL serve and two runs parked on a
// `strict` MCP call. It answers them through the card, so the captures prove the round trip:
// Request changes stays disabled until there's a comment, then one run gets changes requested and
// the other is approved. See demos/seed_parked_tool_call.py for the setup and the resume step.
//
//   pnpm --filter @swarmkit/ui exec node demos/screenshot_tool_call.mjs [outdir]

import { chromium } from "@playwright/test";

const out = process.argv[2] ?? ".";
const UI = process.env.UI_ORIGIN ?? "http://127.0.0.1:3009";

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
page.on("console", (m) => {
	if (m.type() === "error") console.log("console error:", m.text());
});

const card = (text) =>
	page.locator("div.rounded-lg, div[class*='card']", { hasText: text }).last();

// 1. Both parked calls, with what would run.
await page.goto(`${UI}/gates`, { waitUntil: "networkidle" });
await page.waitForSelector("text=Wants to call", { timeout: 15000 });
await page.waitForTimeout(1000);
await page.screenshot({ path: `${out}/gates-tool-calls.png` });

// 2. Request changes needs a comment: disabled until one is typed.
const refund = card("Refund order 88");
const requestChanges = refund.getByRole("button", { name: "Request changes" });
console.log(
	"request changes enabled before a comment:",
	await requestChanges.isEnabled(),
);
await refund.getByPlaceholder(/Comment/).fill("refund half, not all");
console.log(
	"request changes enabled after a comment:",
	await requestChanges.isEnabled(),
);
await page.screenshot({ path: `${out}/gates-tool-call-comment.png` });
await requestChanges.click();
await page.waitForTimeout(1500);

// 3. Approve the other, with a comment the agent will see.
const order = card("Order 7193");
await order.getByPlaceholder(/Comment/).fill("fine, but log the ticket");
await order.getByRole("button", { name: "Approve" }).click();
await page.waitForTimeout(2500);
await page.screenshot({ path: `${out}/gates-tool-calls-answered.png` });

await browser.close();
console.log(
	`wrote gates-tool-calls.png, gates-tool-call-comment.png, gates-tool-calls-answered.png to ${out}`,
);
