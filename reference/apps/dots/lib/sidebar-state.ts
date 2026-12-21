// Whether the sidebar is collapsed to an icon rail on wide screens. Kept in a cookie rather than
// localStorage so the server renders the right width on the first paint (no flash on reload).
// Phones ignore it: there the sidebar is a drawer that always shows names.

export const SIDEBAR_COOKIE = "dots_sidebar";

export type SidebarMode = "expanded" | "collapsed";

/** Anything but an explicit "collapsed" is expanded: a missing or stale cookie never hides names. */
export function parseSidebarMode(value: string | null | undefined): SidebarMode {
	return value === "collapsed" ? "collapsed" : "expanded";
}

/** The cookie to set for a mode: a year, whole site, not sent cross-site. */
export function sidebarCookie(mode: SidebarMode): string {
	return `${SIDEBAR_COOKIE}=${mode}; Path=/; Max-Age=31536000; SameSite=Lax`;
}
