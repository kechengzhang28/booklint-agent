export type Draft = { id: string; text: string };
export type Delta = { id: string; offset: number; delta: string };

// Server offsets count Unicode code points. A reconnect may repeat a chunk.
export function appendDelta(current: Draft, event: Delta): Draft {
	if (event.offset === 0 && event.id !== current.id)
		return { id: event.id, text: event.delta };
	if (
		current.id !== event.id ||
		Array.from(current.text).length !== event.offset
	)
		return current;
	return { id: event.id, text: current.text + event.delta };
}

export function sendAction(
	shift: boolean,
	alt: boolean,
	composing: boolean,
	queue: boolean,
) {
	if (shift || composing) return "newline";
	return alt || queue ? "queue" : "steer";
}

// Only transient events belong to one run. Session changes still trigger a refresh.
export function acceptsProgress(
	kind: string,
	runId: string | null,
	running: string | undefined,
) {
	return (
		!["tool_start", "tool_result", "text_delta"].includes(kind) ||
		(running !== undefined && runId === running)
	);
}
