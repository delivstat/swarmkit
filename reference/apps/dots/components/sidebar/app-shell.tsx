"use client";

// The app's frame. Below `md` the sidebar is an off-canvas drawer behind a menu button: it closes
// on navigation, Escape or a tap on the backdrop. From `md` up it sits beside the content and
// collapses to an icon rail; the choice is remembered in a cookie (lib/sidebar-state.ts).

import type { Dot } from "@/lib/dots.config";
import { type SidebarMode, sidebarCookie } from "@/lib/sidebar-state";
import type { Space } from "@/lib/spaces.config";
import { cn } from "@/lib/utils";
import { Menu } from "lucide-react";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { DotsList } from "./dots-list";

const WIDE = "(min-width: 768px)"; // Tailwind's `md`

function useWide(): boolean | undefined {
	const [wide, setWide] = useState<boolean>();
	useEffect(() => {
		const mq = window.matchMedia(WIDE);
		const update = (): void => setWide(mq.matches);
		update();
		mq.addEventListener("change", update);
		return () => mq.removeEventListener("change", update);
	}, []);
	return wide;
}

export function AppShell({
	dots,
	spaces,
	initialMode,
	children,
}: {
	dots: Dot[];
	spaces: Space[];
	initialMode: SidebarMode;
	children: React.ReactNode;
}): React.ReactElement {
	const [collapsed, setCollapsed] = useState(initialMode === "collapsed");
	const [open, setOpen] = useState(false);
	const wide = useWide();
	const pathname = usePathname();

	// A link in the drawer was followed: put the drawer away.
	// biome-ignore lint/correctness/useExhaustiveDependencies: closing is the point of the change
	useEffect(() => setOpen(false), [pathname]);

	useEffect(() => {
		if (!open) return;
		const onKey = (e: KeyboardEvent): void => {
			if (e.key === "Escape") setOpen(false);
		};
		window.addEventListener("keydown", onKey);
		return () => window.removeEventListener("keydown", onKey);
	}, [open]);

	// Growing past `md` with the drawer open leaves nothing to close it with otherwise.
	useEffect(() => {
		if (wide) setOpen(false);
	}, [wide]);

	const toggleCollapsed = (): void => {
		const next = !collapsed;
		setCollapsed(next);
		document.cookie = sidebarCookie(next ? "collapsed" : "expanded");
	};

	// Only the rail is collapsed: the drawer on a phone always shows names.
	const rail = collapsed && wide !== false;

	return (
		<div className="flex h-dvh overflow-hidden">
			{open ? (
				<button
					type="button"
					aria-label="Close menu"
					className="fixed inset-0 z-30 bg-black/60 md:hidden"
					onClick={() => setOpen(false)}
				/>
			) : null}
			<aside
				id="dots-sidebar"
				aria-label="Navigation"
				data-testid="sidebar"
				data-collapsed={rail ? "true" : "false"}
				data-open={open ? "true" : "false"}
				// Off screen on a phone until opened, so its links can't be tabbed to there.
				inert={wide === false && !open ? true : undefined}
				className={cn(
					"fixed inset-y-0 left-0 z-40 flex w-72 max-w-[85vw] shrink-0 flex-col border-r border-border bg-background transition-transform duration-200",
					"md:static md:z-auto md:max-w-none md:translate-x-0 md:bg-muted/20 md:transition-[width]",
					open ? "translate-x-0" : "-translate-x-full",
					rail ? "md:w-14" : "md:w-60",
				)}
			>
				<DotsList
					dots={dots}
					spaces={spaces}
					collapsed={rail}
					onToggleCollapsed={toggleCollapsed}
					onClose={() => setOpen(false)}
				/>
			</aside>
			<div className="flex min-w-0 flex-1 flex-col">
				<header className="flex h-12 shrink-0 items-center gap-2 border-b border-border px-2 md:hidden">
					<button
						type="button"
						aria-label="Open menu"
						aria-expanded={open}
						aria-controls="dots-sidebar"
						className="rounded-md p-2 text-muted-foreground transition-colors hover:bg-accent/50 hover:text-foreground"
						onClick={() => setOpen(true)}
					>
						<Menu className="h-5 w-5" aria-hidden="true" />
					</button>
					<span className="text-sm font-semibold">dots</span>
				</header>
				<main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto">{children}</main>
			</div>
		</div>
	);
}
