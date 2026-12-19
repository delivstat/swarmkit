"use client";

import { type ConnectRequest, oauthResult } from "@/lib/connect";
import { useEffect, useRef, useState } from "react";

// The card a run shows when it needs an account nobody has connected (connect-in-chat.md §2).
// "Sign in" opens the provider in a popup; when the popup reports back, the run resumes on its
// own with `connected`. "Not now" resumes it with `declined`. The token goes from the provider to
// SwarmKit's encrypted store: neither this card nor the model ever sees it.
//
// A provider without OAuth (`kind: "stored"`, §5) gets a password field instead. It posts to
// /api/connect/<credential>/secret, never to the run, and is cleared once sent.

export type ConnectAnswer = { action: "connected" | "declined" };

type Phase = "idle" | "starting" | "signing-in" | "saving" | "resuming";

/** Keep a key or app password for a `stored` credential; throws with serve's reason. */
export async function saveSecret(credential: string, secret: string): Promise<void> {
	const res = await fetch(`/api/connect/${encodeURIComponent(credential)}/secret`, {
		method: "PUT",
		headers: { "content-type": "application/json" },
		body: JSON.stringify({ secret }),
	});
	if (!res.ok) {
		const body = (await res.json().catch(() => ({}))) as { error?: string };
		throw new Error(body.error ?? `The key couldn't be saved (HTTP ${res.status}).`);
	}
}

export function ConnectCard({
	request,
	onAnswer,
}: {
	request: ConnectRequest;
	onAnswer: (answer: ConnectAnswer) => Promise<void>;
}): React.ReactElement {
	const [phase, setPhase] = useState<Phase>("idle");
	const [error, setError] = useState<string>();
	const [secret, setSecret] = useState("");
	const popup = useRef<Window | null>(null);
	const answering = useRef(false);

	const answer = async (action: ConnectAnswer["action"]): Promise<void> => {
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

	// The popup's page posts back to this origin only; anything else is ignored.
	useEffect(() => {
		const onMessage = (event: MessageEvent): void => {
			const ok = oauthResult(event, window.location.origin);
			if (ok === undefined || phase !== "signing-in") return;
			if (ok) {
				void answer("connected");
			} else {
				setPhase("idle");
				setError("The sign-in didn't finish. You can try again.");
			}
		};
		window.addEventListener("message", onMessage);
		return () => window.removeEventListener("message", onMessage);
	});

	// A popup closed by hand never reports back: offer the button again.
	useEffect(() => {
		if (phase !== "signing-in") return;
		const timer = window.setInterval(() => {
			if (popup.current?.closed) {
				window.clearInterval(timer);
				setPhase((p) => (p === "signing-in" ? "idle" : p));
			}
		}, 500);
		return () => window.clearInterval(timer);
	}, [phase]);

	const signIn = async (): Promise<void> => {
		setError(undefined);
		// Opened now, inside the click, so the browser doesn't block it; pointed at the provider
		// once SwarmKit says where.
		const win = window.open("about:blank", "dots-connect", "width=520,height=700");
		if (!win) {
			setError("The sign-in window was blocked. Allow pop-ups for this site and try again.");
			return;
		}
		popup.current = win;
		setPhase("starting");
		try {
			const res = await fetch("/api/connect/login", {
				method: "POST",
				headers: { "content-type": "application/json" },
				body: JSON.stringify({ credential: request.credential, endpoint: request.endpoint }),
			});
			const body = (await res.json().catch(() => ({}))) as {
				authorizationUrl?: string;
				error?: string;
			};
			if (!res.ok || !body.authorizationUrl) {
				throw new Error(body.error ?? `The sign-in couldn't start (HTTP ${res.status}).`);
			}
			win.location.href = body.authorizationUrl;
			setPhase("signing-in");
		} catch (e) {
			win.close();
			setPhase("idle");
			setError(e instanceof Error ? e.message : String(e));
		}
	};

	const save = async (event: React.FormEvent): Promise<void> => {
		event.preventDefault();
		if (!secret.trim() || phase !== "idle") return;
		setError(undefined);
		setPhase("saving");
		const value = secret;
		setSecret(""); // gone from the page whether or not it's accepted
		try {
			await saveSecret(request.credential, value);
		} catch (e) {
			setPhase("idle");
			setError(e instanceof Error ? e.message : String(e));
			return;
		}
		setPhase("idle");
		await answer("connected");
	};

	const busy = phase !== "idle";
	if (request.kind === "stored") {
		return (
			<form
				className="rounded-lg border border-primary/60 bg-primary/5 p-3 text-sm"
				data-testid="connect-card"
				data-kind="stored"
				onSubmit={(e) => void save(e)}
				autoComplete="off"
			>
				<p className="font-medium">Connect {request.label} to continue</p>
				<p className="mt-1 text-muted-foreground">{request.message}</p>
				{request.hint ? <p className="mt-1 text-xs text-muted-foreground">{request.hint}</p> : null}
				<label
					className="mt-2 block text-xs text-muted-foreground"
					htmlFor={`secret-${request.id}`}
				>
					{request.label} key or app password
				</label>
				<input
					id={`secret-${request.id}`}
					type="password"
					autoComplete="off"
					spellCheck={false}
					className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1"
					value={secret}
					onChange={(e) => setSecret(e.target.value)}
					disabled={busy}
				/>
				<p className="mt-1 text-xs text-muted-foreground">
					It's kept encrypted by this workspace and used only for {request.label}. It doesn't go
					into the chat, and the assistant never sees it.
				</p>
				{error ? (
					<p className="mt-2 text-destructive" role="alert">
						{error}
					</p>
				) : null}
				<div className="mt-2 flex items-center gap-2">
					<button
						type="submit"
						className="rounded-md bg-primary px-3 py-1 font-medium text-primary-foreground disabled:opacity-60"
						disabled={busy || !secret.trim()}
					>
						Save and continue
					</button>
					<button
						type="button"
						className="rounded-md border border-border px-3 py-1 disabled:opacity-60"
						onClick={() => void answer("declined")}
						disabled={busy}
					>
						Not now
					</button>
					{phase === "saving" ? (
						<span className="text-xs text-muted-foreground">Saving…</span>
					) : null}
					{phase === "resuming" ? (
						<span className="text-xs text-muted-foreground">Continuing…</span>
					) : null}
				</div>
			</form>
		);
	}
	return (
		<div
			className="rounded-lg border border-primary/60 bg-primary/5 p-3 text-sm"
			data-testid="connect-card"
		>
			<p className="font-medium">Connect {request.label} to continue</p>
			<p className="mt-1 text-muted-foreground">{request.message}</p>
			<p className="mt-1 text-xs text-muted-foreground">
				You sign in with {request.label} in a new window. {request.label} shows what it's asking for
				there. Your password and the access it grants stay between you, {request.label} and this
				workspace.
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
					onClick={() => void signIn()}
					disabled={busy}
				>
					Sign in to {request.label}
				</button>
				<button
					type="button"
					className="rounded-md border border-border px-3 py-1 disabled:opacity-60"
					onClick={() => void answer("declined")}
					disabled={phase === "resuming" || phase === "starting"}
				>
					Not now
				</button>
				{phase === "signing-in" ? (
					<span className="text-xs text-muted-foreground">Waiting for the sign-in window…</span>
				) : null}
				{phase === "resuming" ? (
					<span className="text-xs text-muted-foreground">Continuing…</span>
				) : null}
			</div>
		</div>
	);
}
