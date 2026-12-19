"use client";

import type { AddRequest } from "@/lib/connect";
import { useRef, useState } from "react";

// The card a run shows when its Dot asks to add a provider the workspace offers but doesn't have
// (connect-in-chat.md §4). "Add" has SwarmKit write the provider and grant it to this Dot, then
// resumes the run with `added`; the Dot goes on, and its next call may ask the person to sign in.
// "Not now" resumes it with `declined`. What the card shows comes from the skill catalogue.

export type AddAnswer = { action: "added" | "declined" };

export function AddCard({
	request,
	onAnswer,
}: {
	request: AddRequest;
	onAnswer: (answer: AddAnswer) => Promise<void>;
}): React.ReactElement {
	const [phase, setPhase] = useState<"idle" | "adding" | "resuming">("idle");
	const [error, setError] = useState<string>();
	const answering = useRef(false);

	const answer = async (action: AddAnswer["action"]): Promise<void> => {
		if (answering.current) return;
		answering.current = true;
		setPhase("resuming");
		setError(undefined);
		try {
			await onAnswer({ action });
		} catch (e) {
			answering.current = false;
			setPhase("idle");
			setError(e instanceof Error ? e.message : String(e));
		}
	};

	const add = async (): Promise<void> => {
		setError(undefined);
		setPhase("adding");
		try {
			const res = await fetch("/api/connect/add", {
				method: "POST",
				headers: { "content-type": "application/json" },
				body: JSON.stringify({ reviewId: request.id }),
			});
			if (!res.ok) {
				const body = (await res.json().catch(() => ({}))) as { error?: string };
				throw new Error(body.error ?? `${request.label} couldn't be added (HTTP ${res.status}).`);
			}
		} catch (e) {
			setPhase("idle");
			setError(e instanceof Error ? e.message : String(e));
			return;
		}
		await answer("added");
	};

	const busy = phase !== "idle";
	return (
		<div
			className="rounded-lg border border-primary/60 bg-primary/5 p-3 text-sm"
			data-testid="add-card"
		>
			<p className="font-medium">Add {request.label}?</p>
			<p className="mt-1 text-muted-foreground">
				The assistant would like to use {request.label}, which this workspace offers but doesn't
				have yet.
			</p>
			<dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
				<dt className="text-muted-foreground">Server</dt>
				<dd className="break-all font-mono" data-testid="add-endpoint">
					{request.endpoint || "—"}
				</dd>
				<dt className="text-muted-foreground">Access</dt>
				<dd>{request.permission === "readonly" ? "Read only" : "Can make changes"}</dd>
				{request.skills.length > 0 ? (
					<>
						<dt className="text-muted-foreground">Adds</dt>
						<dd>{request.skills.join(", ")}</dd>
					</>
				) : null}
			</dl>
			<p className="mt-2 text-xs text-muted-foreground">
				Adding it lets this Dot use it. You'll be asked to sign in to {request.label} when it's
				first used.
			</p>
			{error ? (
				<p className="mt-2 text-destructive" role="alert">
					{error}
				</p>
			) : null}
			<div className="mt-2 flex items-center gap-2">
				<button
					type="button"
					className="rounded-md bg-primary px-3 py-1 font-medium text-primary-foreground disabled:opacity-60"
					onClick={() => void add()}
					disabled={busy}
				>
					Add {request.label}
				</button>
				<button
					type="button"
					className="rounded-md border border-border px-3 py-1 disabled:opacity-60"
					onClick={() => void answer("declined")}
					disabled={busy}
				>
					Not now
				</button>
				{phase === "adding" ? <span className="text-xs text-muted-foreground">Adding…</span> : null}
				{phase === "resuming" ? (
					<span className="text-xs text-muted-foreground">Continuing…</span>
				) : null}
			</div>
		</div>
	);
}
