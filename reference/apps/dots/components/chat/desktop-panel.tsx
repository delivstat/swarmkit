"use client";

import { type DesktopView, type Frame, clickPoint } from "@/lib/operator-feed";
import { X } from "lucide-react";
import { useEffect, useState } from "react";

// The desktop panel: opens beside the chat when a run's first screenshot arrives, so the person
// watches the desktop and answers its approvals without leaving the conversation
// (design/details/dots-operator.md §5). Pure presentation: the feed reducer decides what's in it.

export interface PanelApproval {
	id: string;
	message: string;
	/** The desktop it's about, or "starting" for a desktop_create still waiting. */
	desktopId: string;
	tool: string;
	args: Record<string, unknown>;
	/** What the call will run, e.g. every file of an agent's stack. */
	details?: string;
}

export type ApprovalAnswer = { action: "approve" | "reject" | "request_changes"; comment?: string };

function describe(frame: Frame): string {
	const a = frame.args;
	switch (frame.action) {
		case "click":
			return `click (${String(a.x)}, ${String(a.y)})`;
		case "type":
			return `type ${typeof a.text === "string" ? `"${a.text}"` : ""}`;
		case "key":
			return `key ${String(a.keys ?? a.key ?? "")}`;
		case "scroll":
			return `scroll ${String(a.direction ?? "")}`;
		default:
			return frame.action;
	}
}

function Screen({ frame, ended }: { frame: Frame; ended: boolean }): React.ReactElement {
	const [size, setSize] = useState({ width: 0, height: 0 });
	const point = clickPoint(frame, size);
	return (
		<div className="relative overflow-hidden rounded-md border border-border bg-black">
			<img
				src={frame.url}
				alt={`the desktop after ${describe(frame)}`}
				className="block w-full"
				onLoad={(e) =>
					setSize({ width: e.currentTarget.naturalWidth, height: e.currentTarget.naturalHeight })
				}
				data-testid="desktop-screen"
			/>
			{point ? (
				<span
					aria-hidden
					className="pointer-events-none absolute h-6 w-6 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-primary bg-primary/30"
					style={{ left: `${point.left * 100}%`, top: `${point.top * 100}%` }}
				/>
			) : null}
			{ended ? (
				<div className="absolute inset-x-0 bottom-0 bg-background/85 px-3 py-2 text-center text-sm">
					Desktop ended
				</div>
			) : null}
		</div>
	);
}

/** A create from a desktop the agent designed (agent-designed-desktops.md §2): the card's details
 * are the design, so it's labelled as one. */
export function designedDesktop(args: Record<string, unknown>): boolean {
	return typeof args.profile === "string" && args.profile.startsWith("agent:");
}

function ApprovalCard({
	approval,
	onAnswer,
}: {
	approval: PanelApproval;
	onAnswer: (answer: ApprovalAnswer) => Promise<void>;
}): React.ReactElement {
	const [comment, setComment] = useState("");
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string>();
	const answer = async (action: ApprovalAnswer["action"]): Promise<void> => {
		if (action === "request_changes" && !comment.trim()) {
			setError("Say what to change.");
			return;
		}
		setBusy(true);
		setError(undefined);
		try {
			await onAnswer({ action, comment: comment.trim() || undefined });
		} catch (e) {
			setError(e instanceof Error ? e.message : String(e));
			setBusy(false);
		}
	};
	return (
		<div
			className="rounded-lg border border-primary/60 bg-primary/5 p-3 text-sm"
			data-testid="approval-card"
		>
			<p className="font-medium">Waiting for your approval</p>
			<p className="mt-1 text-muted-foreground">{approval.message}</p>
			<pre className="mt-2 max-h-24 overflow-auto whitespace-pre-wrap break-all rounded border border-border bg-background p-2 text-xs">
				{JSON.stringify(approval.args, null, 2)}
			</pre>
			{approval.details ? (
				<details className="mt-2" open>
					<summary className="cursor-pointer text-xs text-muted-foreground">
						{designedDesktop(approval.args) ? "The desktop it designed" : "What it will run"}
					</summary>
					<pre className="mt-1 max-h-64 overflow-auto whitespace-pre-wrap break-all rounded border border-border bg-background p-2 text-xs">
						{approval.details}
					</pre>
				</details>
			) : null}
			<input
				className="mt-2 w-full rounded-md border border-input bg-background px-2 py-1 text-sm"
				placeholder="Comment (needed to request changes)"
				value={comment}
				onChange={(e) => setComment(e.target.value)}
				disabled={busy}
			/>
			<div className="mt-2 flex gap-2">
				<button
					type="button"
					className="rounded-md bg-primary px-3 py-1 font-medium text-primary-foreground disabled:opacity-60"
					onClick={() => void answer("approve")}
					disabled={busy}
				>
					Approve
				</button>
				<button
					type="button"
					className="rounded-md border border-border px-3 py-1 disabled:opacity-60"
					onClick={() => void answer("reject")}
					disabled={busy}
				>
					Reject
				</button>
				<button
					type="button"
					className="rounded-md border border-border px-3 py-1 disabled:opacity-60"
					onClick={() => void answer("request_changes")}
					disabled={busy}
				>
					Request changes
				</button>
			</div>
			{error ? <p className="mt-2 text-xs text-red-400">{error}</p> : null}
		</div>
	);
}

export function ApprovalCards({
	approvals,
	onAnswer,
}: {
	approvals: PanelApproval[];
	onAnswer: (id: string, answer: ApprovalAnswer) => Promise<void>;
}): React.ReactElement | null {
	if (approvals.length === 0) return null;
	return (
		<div className="space-y-2">
			{approvals.map((a) => (
				<ApprovalCard key={a.id} approval={a} onAnswer={(answer) => onAnswer(a.id, answer)} />
			))}
		</div>
	);
}

export function DesktopPanel({
	desktops,
	approvals,
	running,
	notice,
	onAnswer,
	onStop,
	onClose,
}: {
	desktops: DesktopView[];
	approvals: PanelApproval[];
	running: boolean;
	/** A line under the header, e.g. why Stop was refused. */
	notice?: string;
	onAnswer: (id: string, answer: ApprovalAnswer) => Promise<void>;
	onStop?: () => void;
	/** Below `lg` the panel is a sheet over the chat; this puts it away. */
	onClose?: () => void;
}): React.ReactElement {
	const starting = approvals.some((a) => a.desktopId === "starting");
	const ids = desktops.map((d) => d.id);
	const [chosen, setChosen] = useState<string>();
	const latest = ids[ids.length - 1];
	// Follow a newly opened desktop; keep a tab the person picked otherwise.
	useEffect(() => {
		if (latest) setChosen(latest);
	}, [latest]);
	const desk = desktops.find((d) => d.id === chosen) ?? desktops[desktops.length - 1];
	// A frame the person picked from the filmstrip, until the next screenshot arrives.
	const [picked, setPicked] = useState<{ desk: string; index: number; seen: number }>();
	const pick =
		desk && picked?.desk === desk.id && picked.seen === desk.frames.length
			? picked.index
			: undefined;
	const setPick = (index: number | undefined): void =>
		setPicked(
			desk && index !== undefined ? { desk: desk.id, index, seen: desk.frames.length } : undefined,
		);
	const frame = desk ? desk.frames[pick ?? desk.frames.length - 1] : undefined;
	const forThis = approvals.filter(
		(a) => a.desktopId === desk?.id || (a.desktopId === "starting" && !desk),
	);
	const live = desktops.some((d) => !d.ended) || starting;
	return (
		<aside
			className="flex min-h-0 w-full min-w-0 flex-1 flex-col overflow-hidden bg-muted/10 lg:w-[55%] lg:flex-none lg:border-l lg:border-border"
			data-testid="desktop-panel"
		>
			<header className="flex min-w-0 items-center gap-2 border-b border-border px-4 py-2">
				<span className="text-sm font-medium">Desktop</span>
				<div className="flex min-w-0 gap-1 overflow-x-auto">
					{ids.map((id) => (
						<button
							type="button"
							key={id}
							onClick={() => setChosen(id)}
							className={`rounded-full px-2.5 py-0.5 text-xs ${
								id === desk?.id ? "bg-primary/15 text-primary" : "text-muted-foreground"
							}`}
						>
							{id}
						</button>
					))}
				</div>
				<span className="ml-auto shrink-0 text-xs text-muted-foreground">
					{approvals.length
						? "waiting for you"
						: desk?.ended || !live
							? "ended"
							: running
								? "working"
								: "idle"}
				</span>
				{onStop && (running || approvals.length > 0) ? (
					<button
						type="button"
						onClick={onStop}
						className="shrink-0 rounded-md border border-border px-2 py-0.5 text-xs"
						data-testid="stop-run"
					>
						Stop
					</button>
				) : null}
				{onClose ? (
					<button
						type="button"
						aria-label="Back to the chat"
						onClick={onClose}
						className="shrink-0 rounded-md p-1 text-muted-foreground transition-colors hover:bg-accent/50 hover:text-foreground lg:hidden"
					>
						<X className="h-4 w-4" aria-hidden="true" />
					</button>
				) : null}
			</header>
			{notice ? (
				<p
					className="border-b border-border px-4 py-1.5 text-xs text-muted-foreground"
					data-testid="panel-notice"
				>
					{notice}
				</p>
			) : null}
			<div className="min-h-0 min-w-0 flex-1 space-y-3 overflow-y-auto p-4">
				{frame && desk ? (
					<>
						<Screen frame={frame} ended={desk.ended && pick === undefined} />
						<p className="text-xs text-muted-foreground" data-testid="frame-caption">
							{describe(frame)}
						</p>
					</>
				) : (
					<div className="rounded-md border border-dashed border-border p-10 text-center text-sm text-muted-foreground">
						{starting ? "The desktop starts once you approve it." : "Starting the desktop…"}
					</div>
				)}
				<ApprovalCards approvals={forThis} onAnswer={onAnswer} />
				{desk && desk.frames.length > 1 ? (
					<div className="flex gap-2 overflow-x-auto pb-1" data-testid="filmstrip">
						{desk.frames.map((f, i) => (
							<button
								type="button"
								key={f.toolCallId}
								onClick={() => setPick(i === desk.frames.length - 1 ? undefined : i)}
								className={`w-28 shrink-0 rounded border text-left ${
									f === frame ? "border-primary" : "border-border"
								}`}
							>
								<img src={f.url} alt="" className="block w-full rounded-t" />
								<span className="block truncate px-1 py-0.5 text-[10px] text-muted-foreground">
									{describe(f)}
								</span>
							</button>
						))}
					</div>
				) : null}
			</div>
		</aside>
	);
}
