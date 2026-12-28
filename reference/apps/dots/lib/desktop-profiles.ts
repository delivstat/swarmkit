// Desktop profiles the Operator Dot designed (design/details/agent-designed-desktops.md §2): what
// serve's /api/desktop-profiles returns, and the checks dots' proxy makes before passing a request on.

export interface DesktopProfileUse {
	person: string;
	at: number;
	run_id?: string;
	desktop_id?: string;
}

export interface InstalledPackage {
	name: string;
	version: string;
	summary?: string;
}

export interface DesktopProfile {
	id: string;
	description: string;
	owner: string;
	role: "owner" | "shared" | "";
	packages: string[];
	network: string;
	allow: string[];
	limits: { cpus?: number; memory_mb?: number; ttl_seconds?: number };
	approve: string[];
	start: string[][];
	approved_by_you: boolean;
	shared_with: string[];
	everyone: boolean;
	owner_removed: boolean;
	sharing: string;
	built: { packages?: InstalledPackage[]; image_id?: string };
	uses: DesktopProfileUse[];
	proposed_at: number;
	card: string;
}

const PROFILE_ID = /^agent:[a-z][a-z0-9-]{0,40}@[0-9a-f]{16}$/;
// Who to share with: an identity as serve knows it. No slashes, spaces or control characters, so it
// can sit in a URL path segment as is.
const PERSON = /^[A-Za-z0-9._@+-]{1,128}$/;

export function isProfileId(value: string): boolean {
	return PROFILE_ID.test(value);
}

export function isPerson(value: string): boolean {
	return PERSON.test(value);
}

/** Network, in the words the page shows. */
export function networkWords(p: Pick<DesktopProfile, "network" | "allow">): string {
	switch (p.network) {
		case "deny":
			return "No network";
		case "internet":
			return "Any public website, nothing on your local network";
		case "host":
			return "This machine's network, local network included";
		default:
			return `Only ${p.allow.join(", ") || "the listed sites"}`;
	}
}

/** "2 CPUs · 4096 MB · 60 min", with serve's defaults for what the design left out. */
export function limitsWords(limits: DesktopProfile["limits"]): string {
	const cpus = limits.cpus ?? 2;
	const memory = limits.memory_mb ?? 2048;
	const minutes = Math.floor((limits.ttl_seconds ?? 1800) / 60);
	return `${cpus} CPU${cpus === 1 ? "" : "s"} · ${memory} MB · ${minutes} min`;
}
