"use client";

import { type ConnectRequest, oauthResult } from "@/lib/connect";
import { useEffect, useRef, useState } from "react";

// The card a run shows when it needs an account nobody has connected (connect-in-chat.md §2).
// "Sign in" opens the provider in a popup; when the popup reports back, the run resumes on its
// own with `connected`. "Not now" resumes it with `declined`. The token goes from the provider to
// SwarmKit's encrypted store: neither this card nor the model ever sees it.

export type ConnectAnswer = { action: "connected" | "declined" };

type Phase = "idle" | "starting" | "signing-in" | "resuming";

export function ConnectCard({
	request,
	onAnswer,
}: {
	request: ConnectRequest;
	onAnswer: (answer: ConnectAnswer) => Promise<void>;
}): React.ReactElement {
	const [phase, setPhase] = useState<Phase>("idle");
	const [error, setError] = useState<string>();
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

	const busy = phase !== "idle";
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
