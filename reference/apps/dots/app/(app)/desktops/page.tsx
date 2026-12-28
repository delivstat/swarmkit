import type { DesktopProfile } from "@/lib/desktop-profiles";
import { headers } from "next/headers";
import Link from "next/link";
import { DesktopProfileList } from "./profile-list";

// The desktops the Operator Dot designed for you, and ones shared with you
// (design/details/agent-designed-desktops.md §2): what each installs and reaches, who it's shared
// with, and the desktops made from it. The same list serve gives over /api/desktop-profiles.

async function loadProfiles(): Promise<{ person: string; profiles: DesktopProfile[] }> {
	const h = await headers();
	const host = h.get("host") ?? "127.0.0.1:3500";
	const protocol = h.get("x-forwarded-proto") ?? "http";
	try {
		const res = await fetch(`${protocol}://${host}/api/desktop-profiles`, {
			cache: "no-store",
			headers: { cookie: h.get("cookie") ?? "" },
		});
		if (!res.ok) return { person: "", profiles: [] };
		const body = (await res.json()) as { person?: string; profiles?: DesktopProfile[] };
		return { person: body.person ?? "", profiles: body.profiles ?? [] };
	} catch {
		return { person: "", profiles: [] };
	}
}

export default async function DesktopsPage(): Promise<React.ReactElement> {
	const { profiles } = await loadProfiles();
	return (
		<main className="mx-auto w-full max-w-screen-md px-4 py-6 md:px-6 md:py-10">
			<Link href="/" className="text-sm text-muted-foreground hover:text-foreground">
				← Dots
			</Link>
			<h1 className="mt-4 text-2xl font-semibold tracking-tight">Desktops</h1>
			<p className="mt-1 text-sm text-muted-foreground">
				Desktops the Operator Dot designed for your tasks. Each is yours until you share it; the
				first time anyone creates a desktop from one, they approve it themselves.
			</p>
			<DesktopProfileList initial={profiles} />
		</main>
	);
}
