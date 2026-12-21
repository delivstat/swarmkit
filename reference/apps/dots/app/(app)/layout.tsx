import { AppShell } from "@/components/sidebar/app-shell";
import { loadDots } from "@/lib/dots.config";
import { SIDEBAR_COOKIE, parseSidebarMode } from "@/lib/sidebar-state";
import { loadSpaces } from "@/lib/spaces.config";
import { cookies } from "next/headers";

export default async function DotsLayout({
	children,
}: {
	children: React.ReactNode;
}): Promise<React.ReactElement> {
	const [dots, spaces, jar] = await Promise.all([loadDots(), loadSpaces(), cookies()]);
	return (
		<AppShell
			dots={dots}
			spaces={spaces}
			initialMode={parseSidebarMode(jar.get(SIDEBAR_COOKIE)?.value)}
		>
			{children}
		</AppShell>
	);
}
