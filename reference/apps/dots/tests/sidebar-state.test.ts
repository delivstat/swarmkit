import { describe, expect, it } from "vitest";
import { SIDEBAR_COOKIE, parseSidebarMode, sidebarCookie } from "../lib/sidebar-state";

describe("the sidebar's remembered width", () => {
	it("is collapsed only when the cookie says so", () => {
		expect(parseSidebarMode("collapsed")).toBe("collapsed");
		expect(parseSidebarMode("expanded")).toBe("expanded");
	});

	it("shows names when the cookie is missing or holds anything else", () => {
		expect(parseSidebarMode(undefined)).toBe("expanded");
		expect(parseSidebarMode(null)).toBe("expanded");
		expect(parseSidebarMode("")).toBe("expanded");
		expect(parseSidebarMode("COLLAPSED")).toBe("expanded");
	});

	it("is set for the whole site for a year, not sent cross-site", () => {
		const c = sidebarCookie("collapsed");
		expect(c.startsWith(`${SIDEBAR_COOKIE}=collapsed;`)).toBe(true);
		expect(c).toContain("Path=/");
		expect(c).toContain("Max-Age=31536000");
		expect(c).toContain("SameSite=Lax");
	});
});
