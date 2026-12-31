import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Input, Space, Tag } from "antd";
import { Copy, Pencil, RotateCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import { ConfirmBooks, catalog, Delivery } from "./AgentBooks";
import { Composer } from "./Composer";
import { drafts, modelOptions, usePreferences } from "./preferences";

import { api, type Question, type Run, useSession } from "./useSession";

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

export function Conversation({ id }: { id: string }) {
	const { snapshot, activity, offline, draft, progress } = useSession(id);
	const prefs = usePreferences((s) => s.values);
	const books = useQuery({
		queryKey: ["catalog"],
		queryFn: catalog,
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
	const mode = choice ?? last?.autonomy ?? "standard";
	const repair = permission ?? (!last || last.mode === "repair");
	const scrollKey = last?.id + String(last?.status);
	useEffect(() => {
		if (scrollKey) {
			bottom.current?.scrollIntoView({ block: "end" });
			void client.invalidateQueries({ queryKey: ["sessions"] });
		}
	}, [scrollKey, client]);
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
			active && !active.publishing && !later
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
						...modelOptions(prefs),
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
							<Tag>
								{r.publishing && r.status === "running"
									? "发布中"
									: labels[r.status]}
							</Tag>
							<span>
								{labels[r.autonomy]} ·{" "}
								{r.mode === "report" ? "仅检查" : "允许修复"}
							</span>
							<small>
								引用 {r.sent_books.length} 本 · 授权 {r.book_ids.length} 本
							</small>
						</Space>
						<p className="requestText">{r.prompt}</p>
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
								<AgentMarkdown>{r.result.decision.summary}</AgentMarkdown>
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
								<details open={prefs.expanded}>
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
								<div aria-live="polite">
									{draft ? (
										<AgentMarkdown>{draft}</AgentMarkdown>
									) : (
										activity || "正在处理…"
									)}
								</div>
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
									!active.publishing &&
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
					queue={!!active?.publishing || queue}
					publishing={active?.publishing}
					later={setQueue}
				/>
			</div>
		</div>
	);
}

function AgentMarkdown({ children }: { children: string }) {
	return (
		<div className="agent-markdown">
			<Markdown skipHtml components={{ img: ({ alt }) => <span>{alt}</span> }}>
				{children}
			</Markdown>
		</div>
	);
}
