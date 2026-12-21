"use client";

import type { BaseEvent } from "@ag-ui/client";
import { CopilotChat, CopilotKitProvider } from "@copilotkit/react-core/v2";
import "@copilotkit/react-core/v2/styles.css";
import {
	type AddRequest,
	type ConnectRequest,
	type Interrupt,
	addRequestOf,
	connectRequestOf,
} from "@/lib/connect";
import type { Dot } from "@/lib/dots.config";
import { EMPTY_FEED, type OperatorFeed, desktopOfInterrupt, reduceFeed } from "@/lib/operator-feed";
import { GuardedHttpAgent, type HeldMessage, type SecretGuard } from "@/lib/secret-guard";
import { uploadToChat } from "@/lib/upload-to-chat";
import { cn } from "@/lib/utils";
import { Monitor } from "lucide-react";
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { type AddAnswer, AddCard } from "./add-card";
import { type ConnectAnswer, ConnectCard, saveSecret } from "./connect-card";
import {
	type ApprovalAnswer,
	ApprovalCards,
	DesktopPanel,
	type PanelApproval,
} from "./desktop-panel";
import { Greeting } from "./greeting";

// Wrap each Dot in a CopilotKit provider whose "self-managed agent" is an AG-UI HttpAgent
// pointed at this app's /api/ag-ui proxy (which forwards to swarmkit serve's /api/ag-ui/run).
//
// Beside the chat, a desktop panel opens when a run works a disposable desktop
// (design/details/dots-operator.md §5): its screenshots, the approvals it waits for, and Stop, all
// in the same window as the conversation. The panel is fed from the same HttpAgent's events, so it
// shows exactly what the chat shows. A run that never uses a desktop never opens it.
//
// A run that needs an account nobody has connected shows a connect card under the conversation
// (design/details/connect-in-chat.md §2): sign in in a popup, and the run carries on by itself.
//
// A message that looks like a key or password is held before it leaves the browser (§5): the
// person can save it on the open connect card, send it anyway, or discard it.

function toApproval(i: Interrupt): PanelApproval {
	const m = i.metadata ?? {};
	return {
		id: i.id,
		message: i.message ?? "A step needs your approval.",
		desktopId: desktopOfInterrupt(m) ?? "",
		tool: String(m.tool ?? ""),
		args: (m.arguments as Record<string, unknown>) ?? {},
		details: typeof m.details === "string" ? m.details : undefined,
	};
}

const jobKey = (dotId: string): string => `dots:job:${dotId}`;

/** Replay a running (or paused) job's events into the panel after the tab was closed. */
async function attach(
	dotId: string,
	jobId: string,
	onEvent: (e: BaseEvent) => void,
): Promise<boolean> {
	const res = await fetch("/api/ag-ui/attach", {
		method: "POST",
		headers: { "content-type": "application/json" },
		body: JSON.stringify({ jobId, threadId: `${dotId}:default` }),
	});
	if (!res.ok || !res.body) return false;
	const reader = res.body.getReader();
	const decoder = new TextDecoder();
	let buffer = "";
	for (;;) {
		const { value, done } = await reader.read();
		if (done) break;
		buffer += decoder.decode(value, { stream: true });
		const chunks = buffer.split("\n\n");
		buffer = chunks.pop() ?? "";
		for (const chunk of chunks) {
			const line = chunk.split("\n").find((l) => l.startsWith("data:"));
			if (line) onEvent(JSON.parse(line.slice(5)) as BaseEvent);
		}
	}
	return true;
}

export function DotCopilotChat({ dot }: { dot: Dot }): React.ReactElement {
	const [feed, dispatch] = useReducer(
		(state: OperatorFeed, event: BaseEvent) =>
			reduceFeed(state, event as unknown as { type: string }),
		EMPTY_FEED,
	);
	const [approvals, setApprovals] = useState<PanelApproval[]>([]);
	const [connects, setConnects] = useState<ConnectRequest[]>([]);
	const [adds, setAdds] = useState<AddRequest[]>([]);
	const [notice, setNotice] = useState<string>();
	const [hasMessages, setHasMessages] = useState(false);
	const [held, setHeld] = useState<HeldMessage>();
	// Files: on when dots' server has simple-kb set up for this Dot (GET /api/files).
	const [maxFileBytes, setMaxFileBytes] = useState(0);
	useEffect(() => {
		let live = true;
		fetch(`/api/files?dotId=${encodeURIComponent(dot.id)}`)
			.then((r) => (r.ok ? r.json() : { enabled: false }))
			.then((b: { enabled?: boolean; maxFileBytes?: number }) => {
				if (live) setMaxFileBytes(b.enabled ? (b.maxFileBytes ?? 0) : 0);
			})
			.catch(() => {});
		return () => {
			live = false;
		};
	}, [dot.id]);
	const onEvent = useRef<(e: BaseEvent) => void>(() => {});
	onEvent.current = (event: BaseEvent) => {
		dispatch(event);
		const e = event as unknown as {
			type: string;
			outcome?: { type?: string; interrupts?: Interrupt[] };
			metadata?: { jobId?: string };
		};
		if (e.type === "RUN_STARTED") {
			setHeld(undefined);
			setApprovals([]);
			setConnects([]);
			setAdds([]);
			setNotice(undefined);
			if (e.metadata?.jobId) sessionStorage.setItem(jobKey(dot.id), e.metadata.jobId);
		}
		if (e.type === "RUN_FINISHED") {
			if (e.outcome?.type === "interrupt") {
				const interrupts = e.outcome.interrupts ?? [];
				const asked = interrupts.map((i) => connectRequestOf(i));
				setConnects(asked.filter((c): c is ConnectRequest => c !== undefined));
				const toAdd = interrupts.map((i) => addRequestOf(i));
				setAdds(toAdd.filter((a): a is AddRequest => a !== undefined));
				setApprovals(
					interrupts.filter((i) => i.reason !== "connect" && i.reason !== "add").map(toApproval),
				);
			} else {
				sessionStorage.removeItem(jobKey(dot.id));
			}
		}
		if (e.type === "RUN_ERROR") {
			const code = (event as unknown as { code?: string }).code;
			if (code !== "deferred" && code !== "interrupted") sessionStorage.removeItem(jobKey(dot.id));
		}
	};

	// HttpAgent's agentId is used by CopilotKit as the map key regardless of what we pass to
	// selfManagedAgents, so we fix it to "default" (matching CopilotChat's implicit lookup) and
	// let the per-Dot URL + threadId carry the Dot identity server-side. The panel subscribes
	// before CopilotKit sees the agent, so any copy it makes carries the subscription.
	const guard = useMemo<SecretGuard>(() => ({ onHold: (message) => setHeld(message) }), []);
	const agent = useMemo(() => {
		const a = new GuardedHttpAgent(
			{
				agentId: "default",
				url: `/api/ag-ui?dotId=${encodeURIComponent(dot.id)}`,
				threadId: `${dot.id}:default`,
			},
			guard,
		);
		a.subscribe({
			onEvent: ({ event }) => onEvent.current(event),
			onMessagesChanged: ({ messages }) => setHasMessages(messages.length > 0),
		});
		return a;
	}, [dot.id, guard]);

	// Reopened while a run was still going, or waiting for approval: rebuild the panel.
	useEffect(() => {
		const jobId = sessionStorage.getItem(jobKey(dot.id));
		if (jobId) void attach(dot.id, jobId, (e) => onEvent.current(e));
	}, [dot.id]);

	const answer = useCallback(
		async (id: string, reply: ApprovalAnswer): Promise<void> => {
			const open = approvals.map((a) => a.id);
			if (!open.includes(id)) return;
			// One resume answers every open interrupt; the others stay as they are by being
			// answered again from their own card, so only send when it is the last one open.
			await agent.runAgent({
				resume: [{ interruptId: id, status: "resolved", payload: reply }],
			});
		},
		[agent, approvals],
	);

	const connect = useCallback(
		async (id: string, reply: ConnectAnswer): Promise<void> => {
			if (!connects.some((c) => c.id === id)) return;
			await agent.runAgent({
				resume: [{ interruptId: id, status: "resolved", payload: reply }],
			});
		},
		[agent, connects],
	);

	const addProvider = useCallback(
		async (id: string, reply: AddAnswer): Promise<void> => {
			if (!adds.some((a) => a.id === id)) return;
			await agent.runAgent({
				resume: [{ interruptId: id, status: "resolved", payload: reply }],
			});
		},
		[agent, adds],
	);

	const storedCard = connects.find((c) => c.kind === "stored");
	const saveHeld = useCallback(async (): Promise<void> => {
		if (!held || !storedCard) return;
		const text = held.text.trim();
		setHeld(undefined);
		try {
			await saveSecret(storedCard.credential, text);
		} catch (e) {
			setNotice(e instanceof Error ? e.message : String(e));
			return;
		}
		await connect(storedCard.id, { action: "connected" });
	}, [held, storedCard, connect]);
	const sendHeld = useCallback(async (): Promise<void> => {
		if (!held) return;
		guard.allowed = held.text;
		setHeld(undefined);
		agent.addMessage({ id: held.id, role: "user", content: held.text });
		await agent.runAgent();
	}, [held, guard, agent]);

	// Stop asks serve to end the job; its desktops end with it. A stop is cooperative, so the
	// panel waits for the stream's own RUN_FINISHED{cancelled} rather than assuming it.
	const stop = useCallback(async () => {
		const jobId = feed.jobId;
		if (!jobId) return;
		const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/stop`, { method: "POST" });
		if (!res.ok) {
			// Serve says why, e.g. a run paused on an approval has nothing running to stop.
			const body = (await res.json().catch(() => ({}))) as { detail?: string };
			setNotice(body.detail ?? `Stop was refused (HTTP ${res.status}).`);
			return;
		}
		setNotice("Stopping: the run ends at its next step, and its desktops with it.");
	}, [feed.jobId]);

	const desktopApprovals = approvals.filter((a) => a.desktopId);
	const otherApprovals = approvals.filter((a) => !a.desktopId);
	const showPanel = feed.desktops.length > 0 || desktopApprovals.length > 0;

	// Below `lg` the desktop panel is a sheet over the chat: opened from a bar under the chat, and
	// by itself when an approval for a desktop arrives, so it can't be missed.
	const [sheetOpen, setSheetOpen] = useState(false);
	const seenApprovals = useRef(0);
	useEffect(() => {
		if (desktopApprovals.length > seenApprovals.current) setSheetOpen(true);
		seenApprovals.current = desktopApprovals.length;
	}, [desktopApprovals.length]);

	return (
		<CopilotKitProvider
			key={dot.id}
			selfManagedAgents={{ default: agent }}
			showDevConsole={false}
			enableInspector={false}
		>
			<div className="flex min-h-0 flex-1 flex-col lg:flex-row">
				{/* CopilotKit v2 themes from a `.dark` ancestor; dots marks its theme with data-theme. */}
				<div className="dark flex min-h-0 min-w-0 flex-1 flex-col">
					{/* v2 hides its welcome screen whenever a threadId is given, and without one it
					    replaces the agent's thread with a random id, which reattaching relies on. */}
					{hasMessages ? null : (
						<div className="pt-10">
							<Greeting text={dot.greeting} />
						</div>
					)}
					{/* Its own shrinkable box, so a long conversation scrolls inside it and the cards
					    below stay in view instead of being pushed under the fold. */}
					<div className="flex min-h-0 flex-1 flex-col overflow-hidden">
						<CopilotChat
							agentId="default"
							threadId={`${dot.id}:default`}
							labels={{ chatInputPlaceholder: `Message ${dot.name}…` }}
							attachments={{
								enabled: maxFileBytes > 0,
								maxSize: maxFileBytes,
								maxConcurrentUploads: 2,
								onUpload: (file) => uploadToChat(dot.id, `${dot.id}:default`, file),
								onUploadFailed: (e) => setNotice(e.message),
							}}
						/>
					</div>
					{showPanel ? (
						<button
							type="button"
							data-testid="desktop-sheet-open"
							onClick={() => setSheetOpen(true)}
							className="flex items-center gap-2 border-t border-border px-4 py-2 text-left text-sm lg:hidden"
						>
							<Monitor className="h-4 w-4 shrink-0" aria-hidden="true" />
							<span className="font-medium">Desktop</span>
							<span className="min-w-0 truncate text-muted-foreground">
								{desktopApprovals.length > 0
									? "an approval is waiting"
									: feed.running
										? "working"
										: "view the screen"}
							</span>
						</button>
					) : null}
					{notice && !showPanel ? (
						<output className="block border-t border-border px-4 py-2 text-muted-foreground text-sm">
							{notice}
						</output>
					) : null}
					{held ? (
						<div
							className="space-y-2 border-t border-border p-3 text-sm"
							data-testid="held-message"
							role="alert"
						>
							<p className="font-medium">That looks like a key or password, so it wasn't sent.</p>
							<p className="text-muted-foreground">
								{storedCard
									? `Save it as the ${storedCard.label} key instead: it's kept encrypted and the assistant never sees it.`
									: "Keys belong on a connect card, where they're kept encrypted and the assistant never sees them. If it's not a key, you can send it as a message."}
							</p>
							<div className="flex items-center gap-2">
								{storedCard ? (
									<button
										type="button"
										className="rounded-md bg-primary px-3 py-1 font-medium text-primary-foreground"
										onClick={() => void saveHeld()}
									>
										Save as the {storedCard.label} key
									</button>
								) : null}
								<button
									type="button"
									className="rounded-md border border-border px-3 py-1"
									onClick={() => void sendHeld()}
								>
									Send it as a message
								</button>
								<button
									type="button"
									className="rounded-md border border-border px-3 py-1"
									onClick={() => setHeld(undefined)}
								>
									Discard
								</button>
							</div>
						</div>
					) : null}
					{connects.length > 0 || adds.length > 0 ? (
						<div className="space-y-2 border-t border-border p-3">
							{adds.map((a) => (
								<AddCard key={a.id} request={a} onAnswer={(reply) => addProvider(a.id, reply)} />
							))}
							{connects.map((c) => (
								<ConnectCard key={c.id} request={c} onAnswer={(reply) => connect(c.id, reply)} />
							))}
						</div>
					) : null}
					{otherApprovals.length > 0 ? (
						<div className="border-t border-border p-3">
							<ApprovalCards approvals={otherApprovals} onAnswer={answer} />
						</div>
					) : null}
				</div>
				{showPanel ? (
					// From `lg` up `contents` drops this wrapper and the panel sits beside the chat.
					<div
						data-testid="desktop-sheet"
						data-open={sheetOpen ? "true" : "false"}
						className={cn(
							"lg:contents",
							sheetOpen ? "fixed inset-0 z-50 flex flex-col bg-background" : "hidden",
						)}
					>
						<DesktopPanel
							desktops={feed.desktops}
							approvals={desktopApprovals}
							running={feed.running}
							notice={notice}
							onAnswer={answer}
							onStop={feed.jobId ? () => void stop() : undefined}
							onClose={() => setSheetOpen(false)}
						/>
					</div>
				) : null}
			</div>
		</CopilotKitProvider>
	);
}
