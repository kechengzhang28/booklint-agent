import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
	Alert,
	Button,
	Checkbox,
	Drawer,
	Input,
	Select,
	Space,
	Tag,
} from "antd";
import { Copy, Pencil, RotateCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import {
	type Access,
	ConfirmBooks,
	catalog,
	Delivery,
	References,
	type Report,
} from "./AgentBooks";
import { appendDelta, sendAction } from "./agentEvents";
import { Composer } from "./Composer";
import { drafts, modelOptions, usePreferences } from "./preferences";

type Question = {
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
type Run = {
	subtasks: Record<string, ChildRound[]>;
	id: string;
	book_ids: string[];
	sent_books: string[];
	access_request?: Access;
	started: boolean;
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
type Action = (
	path: string,
	body?: object,
	method?: string,
) => Promise<boolean>;
const labels: Record<string, string> = {
	queued: "排队中",
	failed: "失败",
	paused: "已暂停",
	waiting: "等待答复",
	running: "进行中",
	completed: "已完成",
	cancelled: "已取消",
	standard: "标准模式",
	writing: "写作模式",
	automatic: "自动模式",
	pending: "待处理",
	in_progress: "进行中",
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

function useSession(id: string) {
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
	const refresh = snapshot.refetch;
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
				void refresh();
				return;
			}
			if (event.seq <= last) return;
			last = event.seq;
			if (event.kind === "tool_start") {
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
			if (event.kind === "status") {
				setActivity("");
				setProgress([]);
				setDraft({ id: "", text: "" });
			}
			void refresh();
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
	}, [id, cursor, refresh, network]);
	return {
		snapshot,
		activity,
		offline: offline || !network,
		draft: draft.text,
		progress,
	};
}

function Reply({
	q,
	run,
	act,
	busy,
}: {
	q: Question;
	run: Run;
	act: Action;
	busy: boolean;
}) {
	const [text, setText] = useState("");
	return (
		<div className="agent-question">
			<strong>{q.question}</strong>
			<Space wrap>
				{q.options.map((option) => (
					<Button size="small" key={option} onClick={() => setText(option)}>
						{option}
					</Button>
				))}
			</Space>
			<Space.Compact block>
				<Input
					aria-label="答复"
					value={text}
					onChange={(e) => setText(e.target.value)}
					placeholder="选择建议或输入答复"
				/>
				<Button
					disabled={busy || !text.trim()}
					onClick={() =>
						act(`/runs/${run.id}/messages`, {
							message_id: crypto.randomUUID(),
							question_id: q.id,
							text,
						})
					}
				>
					答复
				</Button>
			</Space.Compact>
		</div>
	);
}

export function Conversation({
	product = false,
	id,
	book,
	childModel,
}: {
	id: string;
	book?: string;
	childModel?: string;
	product?: boolean;
}) {
	const { snapshot, activity, offline, draft, progress } = useSession(id);
	const prefs = usePreferences((s) => s.values);
	const books = useQuery({
		queryKey: ["catalog"],
		queryFn: catalog,
		enabled: product,
	});
	const [text, write] = useState(() => drafts.get(id) ?? "");
	function setText(value: string) {
		write(value);
		if (value) drafts.set(id, value);
		else drafts.delete(id);
	}
	const [copied, setCopied] = useState("");
	async function copy(value: string, key: string) {
		try {
			await navigator.clipboard.writeText(value);
			setCopied(key);
			setTimeout(() => setCopied(""), 1600);
		} catch {
			setError("复制失败，请手动选择文本");
		}
	}
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState("");
	const [choice, setMode] = useState<string>();
	const [permission, setRepair] = useState<boolean>();
	const [queue, setQueue] = useState(false);
	const [edit, setEdit] = useState("");
	const [replacement, setReplacement] = useState("");
	const sending = useRef(false);
	const bottom = useRef<HTMLDivElement>(null);
	const client = useQueryClient();
	const last = snapshot.data?.runs.at(-1);
	const mode = choice ?? (product ? last?.autonomy : undefined) ?? "standard";
	const repair = permission ?? (product && (!last || last.mode === "repair"));
	const scrollKey = last?.id + String(last?.status);
	useEffect(() => {
		if (product && scrollKey) {
			bottom.current?.scrollIntoView({ block: "end" });
			void client.invalidateQueries({ queryKey: ["sessions"] });
		}
	}, [scrollKey, product, client]);
	const runs = snapshot.data?.runs ?? [];
	const active = runs.find(
		(r) => r.started && !["completed", "cancelled"].includes(r.status),
	);
	const selected = snapshot.data?.selected ?? [];
	const waiting = runs.filter((r) => !r.started && r.status === "queued");
	const act: Action = async (path, body, method = "POST") => {
		if (sending.current) return false;
		sending.current = true;
		setBusy(true);
		setError("");
		try {
			await api(path, body, method);
			return true;
		} catch (e) {
			setError(String(e));
			return false;
		} finally {
			await snapshot.refetch();
			sending.current = false;
			setBusy(false);
		}
	};
	async function submit(later: boolean, replay?: string) {
		if (!(replay ?? text).trim() || busy || !snapshot.data) return;
		const ok =
			active && !later
				? await act(`/runs/${active.id}/messages`, {
						message_id: crypto.randomUUID(),
						text,
					})
				: await act(`/${id}/runs`, {
						request_id: crypto.randomUUID(),
						book_ids: selected,
						prompt: replay ?? text,
						mode: repair ? "repair" : "report",
						autonomy: mode,
						...(product
							? modelOptions(prefs)
							: { subagent_model_id: childModel }),
					});
		if (ok && !replay) setText("");
	}
	if (snapshot.isError)
		return <Alert type="error" message={snapshot.error.message} />;
	return (
		<div className="agent-pane">
			{offline && <Alert type="warning" message="事件流已断开，正在重连…" />}
			{runs
				.filter((r) => r.started || r.status === "paused")
				.map((r) => (
					<div className="agent-turn" key={r.id}>
						<Space wrap>
							<Tag>{labels[r.status]}</Tag>
							<span>
								{labels[r.autonomy]} ·{" "}
								{r.mode === "report" ? "仅检查" : "允许修复"}
							</span>
							<small>
								引用 {r.sent_books.length} 本 · 授权 {r.book_ids.length} 本
							</small>
						</Space>
						<p className="requestText">{r.prompt}</p>
						{product && (
							<div className="messageOps">
								{r.sent_books.map((k) => (
									<small key={k}>
										{books.data?.find((b) => b.book_id === k)?.title ??
											(books.data ? "已删除的书籍" : k.slice(0, 6))}
									</small>
								))}
								<Button
									type="text"
									size="small"
									aria-label="复制要求"
									icon={<Copy size={14} />}
									onClick={() => copy(r.prompt, r.id)}
								>
									{copied === r.id ? "已复制" : ""}
								</Button>
								<Button
									type="text"
									size="small"
									disabled={!!active || busy}
									aria-label="编辑重发"
									icon={<Pencil size={14} />}
									onClick={() => {
										setText(r.prompt);
										bottom.current?.scrollIntoView();
										bottom.current?.querySelector("textarea")?.focus();
									}}
								/>
							</div>
						)}
						{r.access_request && r.status !== "cancelled" && (
							<ConfirmBooks
								key={r.access_request.id}
								request={r.access_request}
								disabled={busy}
								submit={(ids) =>
									act(`/runs/${r.id}/references/${r.access_request?.id}`, {
										book_ids: ids,
									})
								}
							/>
						)}
						{Object.entries(r.subtasks).map(([key, rounds]) => (
							<details key={key}>
								<summary>
									子任务 · {rounds[0].scope} ·{" "}
									{labels[rounds[rounds.length - 1].status]}
								</summary>
								{rounds.map((child, index) => (
									<div key={child.run_id} className="agent-question">
										<small>
											第 {index + 1} 轮 · {child.model_id} ·{" "}
											{labels[child.status]} · {child.proposals.length} 份提案
										</small>
										<div>{child.goal}</div>
										{child.summary || child.error}
									</div>
								))}
							</details>
						))}
						{r.plan.map((p, i) => (
							<div key={p.description + String(i)}>
								{labels[p.status]} · {p.description}
							</div>
						))}
						{r.instructions.map((m) => (
							<p key={m.id}>
								{m.seq <= r.seen ? "已读取" : "待读取"} · {m.text}
							</p>
						))}
						{r.questions.map((q) =>
							q.answer || r.status === "cancelled" ? (
								<p key={q.id}>
									{q.question}　{q.answer}
								</p>
							) : (
								<Reply key={q.id} q={q} run={r} act={act} busy={busy} />
							),
						)}
						{r.result && (
							<>
								<p>{r.result.decision.summary}</p>
								{product && (
									<div className="replyOps">
										<Button
											type="text"
											size="small"
											icon={<Copy size={14} />}
											onClick={() =>
												copy(r.result?.decision.summary ?? "", `${r.id}answer`)
											}
										>
											{copied === `${r.id}answer` ? "已复制" : "复制"}
										</Button>
										<Button
											type="text"
											size="small"
											disabled={!!active || busy || !selected.length}
											title="使用当前引用、权限和模式重新运行"
											icon={<RotateCw size={14} />}
											onClick={() => submit(true, r.prompt)}
										>
											重新生成
										</Button>
									</div>
								)}
								{r.result.report && (
									<Delivery id={r.id} report={r.result.report} />
								)}
								{r.result.draft_discarded && (
									<Alert
										type="info"
										title="本轮提案草稿已放弃，未发布书籍版本。"
									/>
								)}
								{r.result.version && (
									<div>已保存版本 {r.result.version.slice(0, 12)}</div>
								)}
								<details open={product && prefs.expanded}>
									<summary>工具记录 · {r.result.events.length} 次</summary>
									<ol className="trace">
										{r.result.events.map((e, i) => (
											<li key={e.name + String(i)}>
												<code>{e.name}</code>
												<small>{e.ok ? "成功" : "失败"}</small>
											</li>
										))}
									</ol>
								</details>
							</>
						)}
						{r.error && (
							<p role="alert">
								{r.error === "predecessor_cancelled"
									? "前一任务已取消，请决定是否继续。"
									: r.error === "NoProgressError"
										? "重复操作未取得进展，任务已暂停。继续将从检查点恢复并重新计数。"
										: r.error}
							</p>
						)}
						{r.status === "running" && (
							<>
								{progress.length > 0 && (
									<details open={prefs.expanded}>
										<summary>最近完成的工具调用 · {progress.length}</summary>
										<ol className="trace">
											{progress.map((t) => (
												<li key={t.id}>
													<code>{t.name}</code>
													<small>
														{t.status === "error" ? "调用失败" : "已返回"}
													</small>
												</li>
											))}
										</ol>
									</details>
								)}
								<p aria-live="polite">{draft || activity || "正在处理…"}</p>
							</>
						)}
						{["running", "waiting", "paused"].includes(r.status) && (
							<Space>
								<Button
									disabled={busy}
									onClick={() =>
										act(
											"/runs/" +
												r.id +
												(r.status === "paused" ? "/resume" : "/pause"),
										)
									}
								>
									{r.status === "paused" ? "继续" : "暂停"}
								</Button>
								<Button
									danger
									disabled={busy}
									onClick={() => act(`/runs/${r.id}/cancel`)}
								>
									取消任务
								</Button>
							</Space>
						)}
					</div>
				))}
			{error && <Alert type="error" message={error} />}
			<div className="agent-compose" ref={bottom}>
				{waiting.map((r) => (
					<div key={r.id}>
						{edit === r.id ? (
							<Space.Compact block>
								<Input
									value={replacement}
									onChange={(e) => setReplacement(e.target.value)}
								/>
								<Button
									disabled={!replacement.trim() || busy}
									onClick={async () => {
										if (
											await act(
												`/queue/${r.id}`,
												{ text: replacement },
												"PATCH",
											)
										)
											setEdit("");
									}}
								>
									保存
								</Button>
								<Button onClick={() => setEdit("")}>返回</Button>
							</Space.Compact>
						) : (
							<Space wrap>
								排队 · {r.prompt}
								<Button
									size="small"
									onClick={() => {
										setEdit(r.id);
										setReplacement(r.prompt);
									}}
								>
									编辑
								</Button>
								<Button
									size="small"
									disabled={busy}
									onClick={() => act(`/runs/${r.id}/cancel`)}
								>
									撤回
								</Button>
								{active &&
									active.book_ids.join() === r.book_ids.join() &&
									active.mode === r.mode && (
										<Button
											size="small"
											disabled={busy}
											onClick={() => act(`/queue/${r.id}/steer/${active.id}`)}
										>
											立即引导
										</Button>
									)}
							</Space>
						)}
					</div>
				))}
				{product ? (
					<Composer
						ids={selected}
						select={(ids) =>
							void act(`/${id}/references`, { book_ids: ids }, "PUT")
						}
						text={text}
						write={setText}
						busy={busy || !snapshot.data}
						send={(later) => void submit(later)}
						mode={mode}
						change={setMode}
						repair={repair}
						permit={setRepair}
						active={!!active}
						queue={queue}
						later={setQueue}
					/>
				) : (
					<>
						<References
							book={book}
							value={selected}
							disabled={busy || !snapshot.data}
							onChange={(ids) =>
								act(`/${id}/references`, { book_ids: ids }, "PUT")
							}
						/>
						<Input.TextArea
							value={text}
							maxLength={16000}
							disabled={busy}
							autoSize={{ minRows: 3, maxRows: 8 }}
							onChange={(e) => setText(e.target.value)}
							placeholder={
								active ? "补充要求，或 Alt + Enter 排队" : "输入检查或修复要求"
							}
							onKeyDown={(e) => {
								const action = sendAction(
									e.shiftKey,
									e.altKey,
									e.nativeEvent.isComposing,
									queue,
								);
								if (e.key === "Enter" && action !== "newline") {
									e.preventDefault();
									void submit(action === "queue");
								}
							}}
						/>
						<Space wrap>
							{active && !queue && (
								<span>引导当前任务 · {active.book_ids.length} 本</span>
							)}
							{
								<>
									<Select
										aria-label="自主模式"
										value={mode}
										onChange={setMode}
										options={["writing", "standard", "automatic"].map(
											(value) => ({
												value,
												label: labels[value],
											}),
										)}
									/>
									<Checkbox
										checked={repair}
										onChange={(e) => setRepair(e.target.checked)}
									>
										允许保存修复
									</Checkbox>
								</>
							}
							{active && (
								<Select
									aria-label="发送方式"
									value={queue ? "queue" : "steer"}
									onChange={(v) => setQueue(v === "queue")}
									options={[
										{ value: "steer", label: "引导当前任务" },
										{ value: "queue", label: "完成后发送" },
									]}
								/>
							)}
							<Button
								type="primary"
								loading={busy}
								disabled={!text.trim() || !snapshot.data}
								onClick={() => submit(queue)}
							>
								发送
							</Button>
						</Space>
					</>
				)}
			</div>
		</div>
	);
}

export function AgentPanel({ book }: { book?: string }) {
	const [open, setOpen] = useState(false);
	const [id, setId] = useState("");
	const [error, setError] = useState("");
	const sessions = useQuery({
		queryKey: ["sessions"],
		queryFn: () => api<Session[]>(""),
		enabled: open,
		retry: false,
	});
	const selected = id || sessions.data?.[0]?.id;
	const [childModel, setChildModel] = useState<string>();
	const [saving, setSaving] = useState(false);
	const settings = useQuery({
		queryKey: ["delegation"],
		queryFn: () =>
			api<{ max_children: number; models: string[] }>("/settings/delegation"),
		enabled: open,
		retry: false,
	});
	async function saveLimit(value: number) {
		setSaving(true);
		try {
			await api("/settings/delegation", { max_children: value }, "PUT");
			await settings.refetch();
			setError("");
		} catch (e) {
			setError(String(e));
		} finally {
			setSaving(false);
		}
	}
	async function create() {
		try {
			const { id } = await api<Session>(
				"",
				{ title: `校对 · ${new Date().toLocaleString()}` },
				"POST",
			);
			setId(id);
			setError("");
			await sessions.refetch();
		} catch (e) {
			setError(String(e));
		}
	}
	return (
		<>
			<Button onClick={() => setOpen(true)}>Agent 对话</Button>
			<Drawer
				title="Agent 对话"
				open={open}
				onClose={() => setOpen(false)}
				size={580}
			>
				<Space wrap>
					<Select
						style={{ width: 260 }}
						aria-label="选择对话"
						placeholder="选择对话"
						value={selected}
						options={sessions.data?.map((s) => ({
							label: s.title,
							value: s.id,
						}))}
						onChange={setId}
					/>
					<Button disabled={sessions.isError} onClick={create}>
						新建对话
					</Button>
				</Space>
				{settings.data && (
					<details style={{ margin: "14px 0" }}>
						<summary>
							子 Agent ·{" "}
							{settings.data.max_children === 0
								? "已关闭"
								: `并发上限 ${settings.data.max_children}`}
						</summary>
						<Space wrap style={{ marginTop: 10 }}>
							所有对话共享
							<Select
								aria-label="子任务并发上限"
								value={settings.data.max_children}
								disabled={saving}
								onChange={saveLimit}
								options={Array.from({ length: 9 }, (_, value) => ({
									value,
									label: value === 0 ? "关闭" : String(value),
								}))}
							/>
							<Select
								aria-label="下一任务子模型"
								style={{ minWidth: 170 }}
								allowClear
								placeholder="跟随主模型"
								value={childModel}
								onChange={setChildModel}
								options={settings.data.models.map((value) => ({
									value,
									label: value,
								}))}
							/>
						</Space>
					</details>
				)}
				{(error || sessions.isError) && (
					<Alert type="error" message={error || sessions.error?.message} />
				)}
				{open && selected && (
					<Conversation
						key={selected}
						id={selected}
						book={book}
						childModel={childModel}
					/>
				)}
			</Drawer>
		</>
	);
}
