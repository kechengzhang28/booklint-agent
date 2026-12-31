import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import type { Access, Report } from "./AgentBooks";
import { acceptsProgress, appendDelta } from "./agentEvents";

export type Question = {
	id: string;
	question: string;
	options: string[];
	answer?: string;
};
type ChildRound = {
	run_id: string;
	goal: string;
	scope: string;
	status: string;
	summary?: string;
	error?: string;
	proposals: string[];
	model_id?: string;
};
export type Run = {
	subtasks: Record<string, ChildRound[]>;
	id: string;
	book_ids: string[];
	sent_books: string[];
	access_request?: Access;
	started: boolean;
	publishing: boolean;
	status: string;
	mode: string;
	autonomy: string;
	prompt: string;
	questions: Question[];
	instructions: { id: string; text: string; seq: number }[];
	seen: number;
	plan: { description: string; status: string }[];
	error?: string;
	result?: {
		report?: Report;
		decision: { summary: string };
		version?: string;
		draft_discarded?: boolean;
		events: { name: string; ok: boolean }[];
	};
};
type Snapshot = { selected: string[]; cursor: number; runs: Run[] };
export type Session = {
	id: string;
	title: string;
	pinned?: boolean;
	status?: string;
};

export async function api<T>(
	path: string,
	body?: object,
	method = "GET",
): Promise<T> {
	const res = await fetch(`/api/sessions${path}`, {
		method,
		headers: { "Content-Type": "application/json" },
		body: body ? JSON.stringify(body) : undefined,
	});
	if (res.status === 422) throw Error("参数无效，请检查模型设置和输入。");
	if (res.status === 204) return undefined as T;
	if (!res.ok)
		throw new Error(
			res.status === 503
				? "请先配置模型池并重启服务。"
				: res.status === 409
					? "状态已变化，请检查任务后重试。"
					: "操作失败，请检查连接和任务状态。",
		);
	return res.json();
}

export function useSession(id: string) {
	const snapshot = useQuery({
		queryKey: ["session", id],
		enabled: Boolean(id),
		queryFn: () => api<Snapshot>(`/${id}/snapshot`),
		retry: false,
	});
	const [activity, setActivity] = useState("");
	const [progress, setProgress] = useState<
		{ id: number; name: string; status: string }[]
	>([]);
	const [offline, setOffline] = useState(false);
	const [network, setNetwork] = useState(navigator.onLine);
	const reload = snapshot.refetch;
	useEffect(() => {
		const update = () => {
			setNetwork(navigator.onLine);
			if (navigator.onLine) void reload();
			else setOffline(true);
		};
		window.addEventListener("online", update);
		window.addEventListener("offline", update);
		return () => {
			window.removeEventListener("online", update);
			window.removeEventListener("offline", update);
		};
	}, [reload]);
	const [draft, setDraft] = useState({ id: "", text: "" });
	const cursor = snapshot.data?.cursor;
	const running = snapshot.data?.runs.find(
		(run) => run.status === "running",
	)?.id;
	const clearProgress = useCallback(() => {
		setActivity("");
		setProgress([]);
		setDraft({ id: "", text: "" });
	}, []);
	const previousRun = useRef(running);
	useEffect(() => {
		if (previousRun.current === running) return;
		previousRun.current = running;
		clearProgress();
	}, [running, clearProgress]);

	useEffect(() => {
		if (!id || cursor === undefined || !network) return;
		const source = new EventSource(
			`/api/sessions/${id}/events?after=${cursor}`,
		);
		let last = cursor;
		source.onopen = () => {
			setOffline(false);
		};
		source.onerror = () => setOffline(true);
		function receive(e: MessageEvent) {
			const event = JSON.parse(e.data);
			if (event.session_id !== id) return;
			if (event.kind === "reset") {
				source.close();
				clearProgress();
				void reload();
				return;
			}
			if (event.seq <= last) return;
			last = event.seq;
			if (!acceptsProgress(event.kind, event.run_id, running)) return;
			if (event.kind === "tool_start") {
				setDraft({ id: "", text: "" });
				setActivity(`正在调用 ${event.payload.name}`);
				return;
			}
			if (event.kind === "tool_result") {
				setActivity(`${event.payload.name} 已返回`);
				setProgress((items) => [
					...items.slice(-39),
					{
						id: event.seq,
						name: event.payload.name,
						status: event.payload.status,
					},
				]);
				return;
			}
			if (event.kind === "text_delta") {
				setDraft((value) => appendDelta(value, event.payload));
				return;
			}
			void reload();
		}
		for (const name of [
			"reset",
			"references",
			"subtask",
			"tool_start",
			"tool_result",
			"text_delta",
			"text",
			"usage",
			"plan",
			"message",
			"status",
			"questions",
			"read",
		]) {
			source.addEventListener(name, receive as EventListener);
		}
		return () => source.close();
	}, [id, cursor, reload, network, running, clearProgress]);
	return {
		snapshot,
		activity,
		offline: offline || !network,
		draft: draft.text,
		progress,
	};
}
