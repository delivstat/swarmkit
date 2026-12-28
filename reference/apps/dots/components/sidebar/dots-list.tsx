"use client";

import type { Dot } from "@/lib/dots.config";
import type { Space } from "@/lib/spaces.config";
import { cn } from "@/lib/utils";
import {
	ChartNoAxesColumn,
	FileSearch,
	Folder,
	GitFork,
	Mail,
	Monitor,
	PanelLeftClose,
	PanelLeftOpen,
	Plug,
	Plus,
	Reply,
	Sparkles,
	Sunrise,
	X,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

const ICONS: Record<string, React.ElementType> = {
	sunrise: Sunrise,
	"mail-reply": Reply,
	github: GitFork,
	sparkles: Sparkles,
	monitor: Monitor,
	files: FileSearch,
	mail: Mail,
};

const UTILITY_LINKS: Array<{ href: string; label: string; icon: React.ElementType }> = [
	{ href: "/connections", label: "Connections", icon: Plug },
	{ href: "/desktops", label: "Desktops", icon: Monitor },
	{ href: "/usage", label: "Usage & cost", icon: ChartNoAxesColumn },
];

const ICON_BUTTON =
	"rounded-md p-1 text-muted-foreground transition-colors hover:bg-accent/50 hover:text-foreground";

/** A row in the list. Collapsed to the rail, it's the icon alone, named by its tooltip. */
function NavLink({
	href,
	label,
	icon: Icon,
	active,
	collapsed,
}: {
	href: string;
	label: string;
	icon: React.ElementType;
	active: boolean;
	collapsed: boolean;
}): React.ReactElement {
	return (
		<Link
			href={href}
			title={collapsed ? label : undefined}
			aria-label={collapsed ? label : undefined}
			aria-current={active ? "page" : undefined}
			className={cn(
				"flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors",
				collapsed && "justify-center px-0",
				active
					? "bg-accent text-accent-foreground"
					: "text-muted-foreground hover:bg-accent/50 hover:text-foreground",
			)}
		>
			<Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
			{collapsed ? null : <span className="truncate">{label}</span>}
		</Link>
	);
}

export function DotsList({
	dots,
	spaces = [],
	collapsed = false,
	onToggleCollapsed,
	onClose,
}: {
	dots: Dot[];
	spaces?: Space[];
	collapsed?: boolean;
	onToggleCollapsed?: () => void;
	onClose?: () => void;
}): React.ReactElement {
	const pathname = usePathname();
	return (
		<nav
			className={cn("flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto p-3", collapsed && "px-2")}
		>
			<div
				className={cn(
					"flex items-center justify-between px-2 pb-1",
					collapsed && "justify-center px-0",
				)}
			>
				{collapsed ? null : <span className="text-sm font-semibold">dots</span>}
				{onToggleCollapsed ? (
					<button
						type="button"
						onClick={onToggleCollapsed}
						aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
						title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
						className={cn(ICON_BUTTON, "hidden md:block")}
					>
						{collapsed ? (
							<PanelLeftOpen className="h-4 w-4" aria-hidden="true" />
						) : (
							<PanelLeftClose className="h-4 w-4" aria-hidden="true" />
						)}
					</button>
				) : null}
				{onClose ? (
					<button
						type="button"
						onClick={onClose}
						aria-label="Close menu"
						className={cn(ICON_BUTTON, "md:hidden")}
					>
						<X className="h-4 w-4" aria-hidden="true" />
					</button>
				) : null}
			</div>

			<div
				className={cn(
					"flex items-center justify-between px-2 py-3 text-xs font-semibold uppercase tracking-wider text-muted-foreground",
					collapsed && "justify-center px-0 py-2",
				)}
			>
				{collapsed ? null : <span>Dots</span>}
				<Link
					href="/dots/author"
					aria-label="Add a coworker"
					title="Add a coworker"
					className={cn(
						ICON_BUTTON,
						pathname === "/dots/author" && "bg-accent text-accent-foreground",
					)}
				>
					<Plus className="h-4 w-4" aria-hidden="true" />
				</Link>
			</div>
			{dots.map((dot) => (
				<NavLink
					key={dot.id}
					href={`/dots/${dot.id}`}
					label={dot.name}
					icon={ICONS[dot.icon] ?? Sunrise}
					active={pathname === `/dots/${dot.id}`}
					collapsed={collapsed}
				/>
			))}

			<div
				className={cn(
					"mt-4 flex items-center justify-between px-2 py-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground",
					collapsed && "justify-center border-t border-border px-0 pt-3",
				)}
			>
				{collapsed ? null : (
					<Link
						href="/spaces"
						className={cn(
							"transition-colors hover:text-foreground",
							pathname === "/spaces" && "text-accent-foreground",
						)}
					>
						Spaces
					</Link>
				)}
				<Link
					href="/spaces/new"
					aria-label="New Space"
					title="New Space"
					className={cn(
						ICON_BUTTON,
						pathname === "/spaces/new" && "bg-accent text-accent-foreground",
					)}
				>
					<Plus className="h-4 w-4" aria-hidden="true" />
				</Link>
			</div>
			{spaces.length === 0 ? (
				collapsed ? null : (
					<p className="px-3 pb-2 text-xs text-muted-foreground">No Spaces yet.</p>
				)
			) : (
				spaces.map((space) => (
					<NavLink
						key={space.id}
						href={`/spaces/${space.id}`}
						label={space.name}
						icon={Folder}
						active={pathname === `/spaces/${space.id}`}
						collapsed={collapsed}
					/>
				))
			)}

			<div className="mt-auto space-y-1 border-t border-border pt-3">
				{UTILITY_LINKS.map(({ href, label, icon }) => (
					<NavLink
						key={href}
						href={href}
						label={label}
						icon={icon}
						active={pathname === href}
						collapsed={collapsed}
					/>
				))}
			</div>
		</nav>
	);
}
