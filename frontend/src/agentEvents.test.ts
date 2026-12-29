import { expect, it } from "vitest";
import { acceptsProgress, appendDelta, sendAction } from "./agentEvents";

it("keeps streamed text ordered across reconnects", () => {
	const first = { id: "a", text: "第一章📚" };
	const event = { id: "a", offset: 4, delta: "目录" };
	const next = appendDelta(first, event);
	expect(next.text).toBe("第一章📚目录");
	expect(appendDelta(next, event)).toEqual(next);
	expect(appendDelta(first, { ...event, offset: 5 })).toEqual(first);
	expect(appendDelta(first, { ...event, id: "b", offset: 0 }).text).toBe(
		"目录",
	);
});

it("respects composition, newline and queue shortcuts", () => {
	expect(sendAction(false, false, false, false)).toBe("steer");
	expect(sendAction(false, true, false, false)).toBe("queue");
	expect(sendAction(false, false, false, true)).toBe("queue");
	expect(sendAction(true, true, false, true)).toBe("newline");
	expect(sendAction(false, false, true, false)).toBe("newline");
});

it("ignores replayed progress from another run without dropping session changes", () => {
	for (const kind of ["tool_start", "tool_result", "text_delta"]) {
		expect(acceptsProgress(kind, "old", "new")).toBe(false);
		expect(acceptsProgress(kind, "old", undefined)).toBe(false);
		expect(acceptsProgress(kind, "new", "new")).toBe(true);
	}
	expect(acceptsProgress("status", "old", "new")).toBe(true);
	expect(acceptsProgress("references", null, undefined)).toBe(true);
});
