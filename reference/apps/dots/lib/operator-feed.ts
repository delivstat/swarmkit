// What the desktop panel shows, built from a run's AG-UI events
// (design/details/dots-operator.md §5).
//
// SwarmKit streams each tool call as TOOL_CALL_START / ARGS / END / RESULT. A desktop action's
// RESULT carries an `image` content part per screenshot, whose `metadata.desktopId` names the
// desktop (runtime 1.281.0). This reducer keeps, per desktop, the screenshots in order with the
// action that produced each; whether the run is still going; and the serve job id, which Stop
// and reattach need. It is pure, so the panel's behaviour is tested without a browser.

export interface Frame {
	toolCallId: string;
	/** The skill the agent called, e.g. `desktop-click`. */
	tool: string;
	/** The desktop action, e.g. `click`, from the image's metadata. */
	action: string;
	args: Record<string, unknown>;
	/** Where the image is served: `/api/artifacts/raw/<ref>`, proxied by this app. */
	url: string;
	sha256?: string;
}

export interface DesktopView {
	id: string;
	frames: Frame[];
	/** Destroyed, or its run ended: the panel shows "desktop ended" over the last frame. */
	ended: boolean;
}

export interface OperatorFeed {
	jobId?: string;
	/** A run is streaming. A run paused on an approval isn't running, but its desktops live on. */
	running: boolean;
	desktops: DesktopView[];
	/** Calls seen but not finished, by toolCallId: their name and the arguments so far. */
	pending: Record<string, { tool: string; args: string }>;
}

export const EMPTY_FEED: OperatorFeed = { running: false, desktops: [], pending: {} };

interface Part {
	type?: string;
	source?: { type?: string; value?: string };
	metadata?: { desktopId?: string; action?: string; sha256?: string };
}

type Event = { type: string; [key: string]: unknown };

function parseArgs(text: string): Record<string, unknown> {
	try {
		const value: unknown = JSON.parse(text || "{}");
		return value && typeof value === "object" && !Array.isArray(value)
			? (value as Record<string, unknown>)
			: {};
	} catch {
		return {};
	}
}

function upsert(
	desktops: DesktopView[],
	id: string,
	change: (d: DesktopView) => DesktopView,
): DesktopView[] {
	const existing = desktops.find((d) => d.id === id);
	if (!existing) return [...desktops, change({ id, frames: [], ended: false })];
	return desktops.map((d) => (d.id === id ? change(d) : d));
}

/** True for a skill that destroys a desktop, however the workspace names it. */
function isDestroy(tool: string): boolean {
	return /(^|[-_])destroy$/.test(tool);
}

export function reduceFeed(feed: OperatorFeed, event: Event): OperatorFeed {
	switch (event.type) {
		case "RUN_STARTED": {
			const metadata = (event.metadata ?? {}) as { jobId?: string };
			return { ...feed, jobId: metadata.jobId ?? feed.jobId, running: true };
		}
		case "TOOL_CALL_START": {
			const id = String(event.toolCallId);
			const tool = String(event.toolCallName ?? "");
			return { ...feed, pending: { ...feed.pending, [id]: { tool, args: "" } } };
		}
		case "TOOL_CALL_ARGS": {
			const id = String(event.toolCallId);
			const call = feed.pending[id];
			if (!call) return feed;
			const args = call.args + String(event.delta ?? "");
			return { ...feed, pending: { ...feed.pending, [id]: { ...call, args } } };
		}
		case "TOOL_CALL_RESULT": {
			const id = String(event.toolCallId);
			const call = feed.pending[id] ?? { tool: "", args: "" };
			const { [id]: _done, ...pending } = feed.pending;
			const args = parseArgs(call.args);
			let desktops = feed.desktops;
			const parts = Array.isArray(event.content) ? (event.content as Part[]) : [];
			for (const part of parts) {
				const desktopId = part.metadata?.desktopId;
				const url = part.source?.type === "url" ? part.source.value : undefined;
				if (part.type !== "image" || !desktopId || !url) continue;
				const frame: Frame = {
					toolCallId: id,
					tool: call.tool,
					action: part.metadata?.action ?? call.tool,
					args,
					url,
					sha256: part.metadata?.sha256,
				};
				desktops = upsert(desktops, desktopId, (d) => ({ ...d, frames: [...d.frames, frame] }));
			}
			const destroyed = typeof args.desktop_id === "string" ? args.desktop_id : undefined;
			if (isDestroy(call.tool) && destroyed) {
				desktops = desktops.map((d) => (d.id === destroyed ? { ...d, ended: true } : d));
			}
			return { ...feed, pending, desktops };
		}
		case "RUN_FINISHED": {
			const outcome = (event.outcome ?? {}) as { type?: string };
			// Paused on an approval: the desktops are held for it. Otherwise the run is over, and
			// a run's desktops end with it (SwarmKit destroys them at run end).
			if (outcome.type === "interrupt") return { ...feed, running: false };
			return endAll({ ...feed, running: false });
		}
		case "RUN_ERROR": {
			// A run that parked on something else, or that serve lost, can continue: keep them.
			const code = String(event.code ?? "");
			if (code === "deferred" || code === "interrupted") return { ...feed, running: false };
			return endAll({ ...feed, running: false });
		}
		default:
			return feed;
	}
}

function endAll(feed: OperatorFeed): OperatorFeed {
	return { ...feed, desktops: feed.desktops.map((d) => ({ ...d, ended: true })) };
}

/** The interrupt is about a desktop: it names one, or it creates one. */
export function desktopOfInterrupt(metadata: unknown): string | "starting" | undefined {
	const m = (metadata ?? {}) as { desktopId?: unknown; tool?: unknown };
	if (typeof m.desktopId === "string" && m.desktopId) return m.desktopId;
	if (typeof m.tool === "string" && /^desktop_create$/.test(m.tool)) return "starting";
	return undefined;
}

/** Where on a frame the action pointed, as fractions of the image, for the click marker. */
export function clickPoint(
	frame: Frame,
	natural: { width: number; height: number },
): { left: number; top: number } | undefined {
	const { x, y } = frame.args;
	if (typeof x !== "number" || typeof y !== "number" || !natural.width || !natural.height) {
		return undefined;
	}
	return { left: x / natural.width, top: y / natural.height };
}
