import { describe, expect, it } from "vitest";
import {
	EMPTY_FEED,
	type OperatorFeed,
	clickPoint,
	desktopOfInterrupt,
	reduceFeed,
} from "../lib/operator-feed";

type Ev = { type: string; [key: string]: unknown };

function call(id: string, tool: string, args: object, images: object[] = []): Ev[] {
	return [
		{ type: "TOOL_CALL_START", toolCallId: id, toolCallName: tool },
		{ type: "TOOL_CALL_ARGS", toolCallId: id, delta: JSON.stringify(args) },
		{ type: "TOOL_CALL_END", toolCallId: id },
		{
			type: "TOOL_CALL_RESULT",
			toolCallId: id,
			messageId: `r-${id}`,
			role: "tool",
			content: [{ type: "text", text: "ok" }, ...images],
		},
	];
}

function shot(desktopId: string, action: string, ref: string): object {
	return {
		type: "image",
		source: { type: "url", value: `/api/artifacts/raw/${ref}`, mimeType: "image/png" },
		metadata: { desktopId, action, sha256: `sha-${ref}` },
	};
}

function run(events: Ev[], from: OperatorFeed = EMPTY_FEED): OperatorFeed {
	return events.reduce(reduceFeed, from);
}

const started: Ev = { type: "RUN_STARTED", runId: "r1", metadata: { jobId: "job-1" } };

describe("the desktop panel's feed", () => {
	it("knows the job and that a run is going", () => {
		const feed = run([started]);
		expect(feed.jobId).toBe("job-1");
		expect(feed.running).toBe(true);
		expect(feed.desktops).toEqual([]);
	});

	it("has no desktop for a run that never makes one", () => {
		const feed = run([started, ...call("c1", "lookup", { q: "x" })]);
		expect(feed.desktops).toEqual([]);
		expect(feed.pending).toEqual({});
	});

	it("opens a desktop at its first screenshot and adds each next one in order", () => {
		const feed = run([
			started,
			...call("c1", "desktop-create", { profile: "p" }, [shot("desk-1", "create", "a")]),
			...call("c2", "desktop-click", { desktop_id: "desk-1", x: 10, y: 20 }, [
				shot("desk-1", "click", "b"),
			]),
		]);
		expect(feed.desktops).toHaveLength(1);
		const [desk] = feed.desktops;
		expect(desk?.id).toBe("desk-1");
		expect(desk?.frames.map((f) => f.action)).toEqual(["create", "click"]);
		expect(desk?.frames[1]?.args).toEqual({ desktop_id: "desk-1", x: 10, y: 20 });
		expect(desk?.frames[1]?.url).toBe("/api/artifacts/raw/b");
		expect(desk?.ended).toBe(false);
	});

	it("keeps a second desktop separate, as a second tab", () => {
		const feed = run([
			started,
			...call("c1", "desktop-create", {}, [shot("desk-1", "create", "a")]),
			...call("c2", "desktop-create", {}, [shot("desk-2", "create", "b")]),
		]);
		expect(feed.desktops.map((d) => d.id)).toEqual(["desk-1", "desk-2"]);
	});

	it("ends a desktop that is destroyed, and only that one", () => {
		const feed = run([
			started,
			...call("c1", "desktop-create", {}, [shot("desk-1", "create", "a")]),
			...call("c2", "desktop-create", {}, [shot("desk-2", "create", "b")]),
			...call("c3", "desktop-destroy", { desktop_id: "desk-1" }),
		]);
		expect(feed.desktops.map((d) => [d.id, d.ended])).toEqual([
			["desk-1", true],
			["desk-2", false],
		]);
	});

	it("ends every desktop when the run ends, and keeps them while it waits for approval", () => {
		const withDesk = run([
			started,
			...call("c1", "desktop-create", {}, [shot("desk-1", "create", "a")]),
		]);
		const paused = reduceFeed(withDesk, {
			type: "RUN_FINISHED",
			outcome: { type: "interrupt", interrupts: [{ id: "i1", reason: "tool_approval" }] },
		});
		expect(paused.running).toBe(false);
		expect(paused.desktops[0]?.ended).toBe(false);
		for (const outcome of [{ type: "success" }, { type: "cancelled" }]) {
			const done = reduceFeed(withDesk, { type: "RUN_FINISHED", outcome });
			expect(done.desktops[0]?.ended).toBe(true);
		}
		const parked = reduceFeed(withDesk, { type: "RUN_ERROR", code: "deferred", message: "" });
		expect(parked.desktops[0]?.ended).toBe(false);
		const failed = reduceFeed(withDesk, { type: "RUN_ERROR", code: "internal", message: "" });
		expect(failed.desktops[0]?.ended).toBe(true);
	});

	it("continues across a resumed run: the same desktop gets the new screenshots", () => {
		const before = run([
			started,
			...call("c1", "desktop-create", {}, [shot("desk-1", "create", "a")]),
			{ type: "RUN_FINISHED", outcome: { type: "interrupt", interrupts: [{ id: "i1" }] } },
		]);
		const after = run(
			[
				{ type: "RUN_STARTED", runId: "r2", metadata: { jobId: "job-1" } },
				...call("c2", "desktop-click", { desktop_id: "desk-1", x: 1, y: 1 }, [
					shot("desk-1", "click", "b"),
				]),
			],
			before,
		);
		expect(after.running).toBe(true);
		expect(after.desktops[0]?.frames).toHaveLength(2);
	});

	it("ignores an image without a desktop, and unknown events", () => {
		const feed = run([
			started,
			...call("c1", "chart", {}, [
				{ type: "image", source: { type: "url", value: "/x.png" }, metadata: {} },
			]),
			{ type: "STATE_SNAPSHOT", snapshot: {} },
		]);
		expect(feed.desktops).toEqual([]);
	});
});

describe("interrupts about a desktop", () => {
	it("names the desktop a call is about, or says one is starting", () => {
		expect(desktopOfInterrupt({ tool: "desktop_click", desktopId: "desk-1" })).toBe("desk-1");
		expect(desktopOfInterrupt({ tool: "desktop_create", arguments: {} })).toBe("starting");
		expect(desktopOfInterrupt({ tool: "append_note" })).toBeUndefined();
		expect(desktopOfInterrupt(undefined)).toBeUndefined();
	});
});

describe("the click marker", () => {
	it("places a click as a fraction of the screenshot", () => {
		const frame = {
			toolCallId: "c",
			tool: "desktop-click",
			action: "click",
			args: { x: 640, y: 200 },
			url: "/u",
		};
		expect(clickPoint(frame, { width: 1280, height: 800 })).toEqual({ left: 0.5, top: 0.25 });
		expect(clickPoint({ ...frame, args: {} }, { width: 1280, height: 800 })).toBeUndefined();
	});
});
