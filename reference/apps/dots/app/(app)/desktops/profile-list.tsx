"use client";

import { type DesktopProfile, limitsWords, networkWords } from "@/lib/desktop-profiles";
import { useState } from "react";

async function call(url: string, init: RequestInit): Promise<DesktopProfile | null> {
	const res = await fetch(url, init);
	const body = (await res.json().catch(() => ({}))) as {
		detail?: string;
	} & Partial<DesktopProfile>;
	if (!res.ok) throw new Error(body.detail ?? `request failed (${res.status})`);
	return "id" in body && body.id ? (body as DesktopProfile) : null;
}

// The same text on the server and in the browser, so the page hydrates cleanly.
const when = (at: number): string =>
	`${new Date(at * 1000).toISOString().slice(0, 16).replace("T", " ")} UTC`;

const path = (id: string): string => `/api/desktop-profiles/${encodeURIComponent(id)}`;

export function DesktopProfileList({ initial }: { initial: DesktopProfile[] }): React.ReactElement {
	const [profiles, setProfiles] = useState(initial);
	const mine = profiles.filter((p) => p.role === "owner");
	const shared = profiles.filter((p) => p.role === "shared");
	const replace = (next: DesktopProfile): void =>
		setProfiles((all) => all.map((p) => (p.id === next.id ? next : p)));
	const drop = (id: string): void => setProfiles((all) => all.filter((p) => p.id !== id));

	if (profiles.length === 0) {
		return (
			<div className="mt-8 rounded-lg border border-border bg-muted/20 p-6 text-sm text-muted-foreground">
				No desktops yet. Ask the Operator Dot to do something on a desktop: it designs one for the
				task, and it shows up here once you&apos;ve seen it.
			</div>
		);
	}
	return (
		<div className="mt-6 space-y-8">
			<Section title="Mine" empty="None of your own yet.">
				{mine.map((p) => (
					<ProfileCard key={p.id} profile={p} onChange={replace} onGone={drop} />
				))}
			</Section>
			<Section title="Shared with me" empty="Nobody has shared a desktop with you.">
				{shared.map((p) => (
					<ProfileCard key={p.id} profile={p} onChange={replace} onGone={drop} />
				))}
			</Section>
		</div>
	);
}

function Section(props: {
	title: string;
	empty: string;
	children: React.ReactNode[];
}): React.ReactElement {
	return (
		<section>
			<h2 className="text-sm font-medium text-muted-foreground">{props.title}</h2>
			{props.children.length === 0 ? (
				<p className="mt-2 text-sm text-muted-foreground">{props.empty}</p>
			) : (
				<div className="mt-2 space-y-3">{props.children}</div>
			)}
		</section>
	);
}

function ProfileCard(props: {
	profile: DesktopProfile;
	onChange: (p: DesktopProfile) => void;
	onGone: (id: string) => void;
}): React.ReactElement {
	const p = props.profile;
	const owner = p.role === "owner";
	const [who, setWho] = useState("");
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string>();
	const installed = p.built.packages ?? [];

	const run = async (work: () => Promise<void>): Promise<void> => {
		setBusy(true);
		setError(undefined);
		try {
			await work();
		} catch (e) {
			setError(e instanceof Error ? e.message : String(e));
		} finally {
			setBusy(false);
		}
	};
	const share = (body: object): Promise<void> =>
		run(async () => {
			const next = await call(`${path(p.id)}/share`, {
				method: "POST",
				headers: { "content-type": "application/json" },
				body: JSON.stringify(body),
			});
			if (next) props.onChange(next);
			setWho("");
		});
	const unshare = (person: string): Promise<void> =>
		run(async () => {
			const next = await call(`${path(p.id)}/share/${encodeURIComponent(person)}`, {
				method: "DELETE",
			});
			if (next) props.onChange(next);
		});
	const remove = (): Promise<void> =>
		run(async () => {
			const question = owner
				? "Delete this desktop design? Desktops already running from it keep running."
				: "Remove this shared desktop from your list?";
			if (!window.confirm(question)) return;
			await call(path(p.id), { method: "DELETE" });
			props.onGone(p.id);
		});

	return (
		<article
			className="rounded-lg border border-border bg-muted/10 p-4 text-sm"
			data-testid={`desktop-profile-${p.id}`}
		>
			<div className="flex flex-wrap items-start justify-between gap-2">
				<div className="min-w-0">
					<p className="font-medium">{p.description}</p>
					<p className="break-all text-xs text-muted-foreground">{p.id}</p>
				</div>
				<span className="rounded-full border border-border px-2.5 py-1 text-xs text-muted-foreground">
					{p.approved_by_you ? "Approved by you" : "Not yet approved by you"}
				</span>
			</div>
			<dl className="mt-3 grid grid-cols-1 gap-x-4 gap-y-1 sm:grid-cols-[8rem_1fr]">
				<dt className="text-muted-foreground">Apps</dt>
				<dd>{p.packages.join(", ") || "Only the desktop itself"}</dd>
				<dt className="text-muted-foreground">Opens</dt>
				<dd className="break-all">
					{p.start.map((argv) => argv.join(" ")).join("; ") || "Nothing"}
				</dd>
				<dt className="text-muted-foreground">Network</dt>
				<dd>{networkWords(p)}</dd>
				<dt className="text-muted-foreground">Limits</dt>
				<dd>{limitsWords(p.limits)}</dd>
				<dt className="text-muted-foreground">Asks first</dt>
				<dd>
					Creating it, the first time each person uses it
					{p.approve.length ? `; ${p.approve.join(", ")}` : ""}
				</dd>
				<dt className="text-muted-foreground">Sharing</dt>
				<dd>{p.sharing}</dd>
			</dl>
			{installed.length > 0 ? (
				<details className="mt-3">
					<summary className="cursor-pointer text-xs text-muted-foreground">
						Installed when last built ({installed.length})
					</summary>
					<ul className="mt-1 space-y-0.5 text-xs">
						{installed.map((pkg) => (
							<li key={pkg.name}>
								<span className="font-mono">
									{pkg.name} {pkg.version}
								</span>
								{pkg.summary ? (
									<span className="text-muted-foreground">: {pkg.summary}</span>
								) : null}
							</li>
						))}
					</ul>
				</details>
			) : null}
			{p.uses.length > 0 ? (
				<details className="mt-2">
					<summary className="cursor-pointer text-xs text-muted-foreground">
						Desktops made from it ({p.uses.length})
					</summary>
					<ul className="mt-1 space-y-0.5 text-xs">
						{[...p.uses].reverse().map((u) => (
							<li key={`${u.at}-${u.desktop_id ?? ""}`}>
								{when(u.at)} · {u.person}
								{u.run_id ? <span className="text-muted-foreground"> · run {u.run_id}</span> : null}
							</li>
						))}
					</ul>
				</details>
			) : null}
			{owner ? (
				<div className="mt-3 space-y-2">
					{p.shared_with.length > 0 || p.everyone ? (
						<div className="flex flex-wrap gap-2">
							{p.everyone ? (
								<Chip label="Everyone" onRemove={() => void unshare("*")} busy={busy} />
							) : null}
							{p.shared_with.map((person) => (
								<Chip
									key={person}
									label={person}
									onRemove={() => void unshare(person)}
									busy={busy}
								/>
							))}
						</div>
					) : null}
					<form
						className="flex flex-wrap gap-2"
						onSubmit={(e) => {
							e.preventDefault();
							if (who.trim()) void share({ people: [who.trim()] });
						}}
					>
						<input
							className="min-w-0 flex-1 rounded-md border border-input bg-background px-2 py-1"
							placeholder="Share with (their sign-in name)"
							aria-label="Share with"
							value={who}
							onChange={(e) => setWho(e.target.value)}
							disabled={busy}
						/>
						<button
							type="submit"
							className="rounded-md bg-primary px-3 py-1 font-medium text-primary-foreground disabled:opacity-60"
							disabled={busy || !who.trim()}
						>
							Share
						</button>
						{p.everyone ? null : (
							<button
								type="button"
								className="rounded-md border border-border px-3 py-1 disabled:opacity-60"
								onClick={() => void share({ everyone: true })}
								disabled={busy}
							>
								Share with everyone
							</button>
						)}
					</form>
				</div>
			) : null}
			<div className="mt-3 flex items-center gap-3">
				<button
					type="button"
					className="rounded-md border border-border px-3 py-1 text-destructive disabled:opacity-60"
					onClick={() => void remove()}
					disabled={busy}
				>
					{owner ? "Delete" : "Remove from my list"}
				</button>
				{error ? (
					<p className="text-xs text-destructive" role="alert">
						{error}
					</p>
				) : null}
			</div>
		</article>
	);
}

function Chip(props: { label: string; onRemove: () => void; busy: boolean }): React.ReactElement {
	return (
		<span className="inline-flex items-center gap-1 rounded-full border border-border px-2.5 py-0.5 text-xs">
			{props.label}
			<button
				type="button"
				className="text-muted-foreground hover:text-foreground disabled:opacity-60"
				aria-label={`Stop sharing with ${props.label}`}
				onClick={props.onRemove}
				disabled={props.busy}
			>
				×
			</button>
		</span>
	);
}
