import { useQuery } from "@tanstack/react-query";
import { Button, Checkbox, Space, Tag } from "antd";
import { useState } from "react";
import { Download, HistoryButton } from "./History";
import type { Counts } from "./Usage";

export type Book = {
	current_version: string;
	size_bytes: number;
	last_used?: string;
	book_id: string;
	title: string;
	author?: string;
	language?: string;
};
export type Access = { id: string; items: Book[]; expires: number };
type Goal = {
	failed?: number[];
	completed: number[];
	missing: number[];
	reasons: string[];
};
type Entry = {
	format?: Record<string, number>;
	base?: string;
	check_status?: string;
	findings?: {
		id: string;
		type: "doubt" | "incomplete";
		location: string;
		reason: string;
		status: "open" | "resolved";
	}[];
	doubts?: { location: string; reason: string }[];
	book_id: string;
	title?: string;
	version?: string;
	status: string;
	eligible: boolean;
	paths?: string[];
	error?: string;
	coverage?: {
		total: number | null;
		partial?: number[];
		modified?: number[];
		reread?: number[];
		files?: string[];
		searches?: number;
		failures?: number;
		goals?: Record<string, Goal>;
		observed: number[];
	};
	proposals?: Record<string, number>;
};
export type Report = {
	books: Entry[];
	elapsed_seconds?: number;
	usage: Counts;
};

export async function catalog() {
	const books: Book[] = [];
	let offset: number | null = 0;
	while (offset !== null) {
		const res = await fetch(`/api/books?offset=${offset}`);
		if (!res.ok) throw new Error("书库加载失败");
		const page: { items: Book[]; next_offset: number | null } =
			await res.json();
		books.push(...page.items);
		offset = page.next_offset;
	}
	return books;
}

export function ConfirmBooks({
	request,
	disabled,
	submit,
}: {
	request: Access;
	disabled: boolean;
	submit: (ids: string[]) => void;
}) {
	const [ids, setIds] = useState<string[]>([]);
	const expired = request.expires * 1000 < Date.now();
	return (
		<div className="agent-question">
			<strong>
				{expired
					? "引用请求已过期，请取消后重新搜索"
					: "本轮允许处理哪些书籍？修复任务可保存新版本。"}
			</strong>
			{request.items.map((b) => (
				<Checkbox
					key={b.book_id}
					checked={ids.includes(b.book_id)}
					onChange={(e) =>
						setIds(
							e.target.checked
								? [...ids, b.book_id]
								: ids.filter((id) => id !== b.book_id),
						)
					}
				>
					{[b.title, b.author, b.book_id.slice(0, 8)]
						.filter(Boolean)
						.join(" · ")}
				</Checkbox>
			))}
			<Space>
				<Button onClick={() => setIds(request.items.map((b) => b.book_id))}>
					全选
				</Button>
				<Button disabled={disabled} onClick={() => submit([])}>
					取消
				</Button>
				<Button
					type="primary"
					disabled={expired || disabled || !ids.length}
					onClick={() => submit(ids)}
				>
					确认引用
				</Button>
			</Space>
		</div>
	);
}

const states: Record<string, string> = {
	checked: "已检查格式",
	unchecked: "未确认检查",
	failed: "处理失败",
	published: "已发布",
	unchanged: "未发布变更",
};
export function Delivery({ id, report }: { id: string; report: Report }) {
	const base = `/api/sessions/runs/${id}`;
	const library = useQuery({
		queryKey: ["catalog"],
		queryFn: catalog,
		retry: false,
	});
	const exists = (key: string) =>
		!library.data || library.data.some((b) => b.book_id === key);
	const [ids, setIds] = useState(() =>
		report.books.filter((b) => b.eligible).map((b) => b.book_id),
	);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState(false);
	const available = ids.filter(exists);
	async function download() {
		setBusy(true);
		setError(false);
		try {
			const res = await fetch(`${base}/bundle`, {
				method: "POST",
				headers: { "Content-Type": "application/json" },
				body: JSON.stringify({ book_ids: available }),
			});
			if (!res.ok) throw new Error();
			const link = document.createElement("a");
			link.href = URL.createObjectURL(await res.blob());
			link.download = "delivery.zip";
			link.click();
			setTimeout(() => URL.revokeObjectURL(link.href), 30000);
		} catch {
			setError(true);
		} finally {
			setBusy(false);
		}
	}
	return (
		<div className="agent-question">
			{report.books.map((b) => (
				<div key={b.book_id}>
					<Checkbox
						disabled={!b.eligible || !exists(b.book_id)}
						checked={available.includes(b.book_id)}
						onChange={(e) =>
							setIds(
								e.target.checked
									? [...ids, b.book_id]
									: ids.filter((k) => k !== b.book_id),
							)
						}
					>
						{b.title ?? b.book_id}
					</Checkbox>
					<Tag>
						{states[b.status]} {b.error}
					</Tag>
					{!b.eligible && <small>未交付</small>}
					{b.findings
						?.filter((f) => f.status === "open")
						.map((f) => (
							<p key={f.id}>
								{f.type === "doubt" ? "存疑" : "未完成"} · {f.location}　
								{f.reason}
							</p>
						))}
					{b.doubts?.map((d) => (
						<p key={d.location + d.reason}>
							存疑 · {d.location}　{d.reason}
						</p>
					))}
					{!exists(b.book_id) ? (
						<small>书籍已删除，历史记录仅供查阅</small>
					) : (
						<div className="deliveryActions">
							{b.eligible && b.version && (
								<Download book={b.book_id} version={b.version} />
							)}
							<HistoryButton
								book={b.book_id}
								base={b.base}
								target={b.version}
							/>
						</div>
					)}
					{b.format && Object.keys(b.format).length > 0 && (
						<small>
							EPUBCheck · 严重 {b.format.fatal ?? 0} · 错误{" "}
							{b.format.error ?? 0} · 警告 {b.format.warning ?? 0}
						</small>
					)}
					{b.paths?.length ? <div>涉及文件 · {b.paths.join("、")}</div> : null}
					{b.check_status && b.check_status !== "checked" && (
						<small>
							EPUBCheck ·{" "}
							{b.check_status === "unchecked"
								? "当前版本未检查"
								: "校验未通过或执行失败"}
						</small>
					)}
					{b.coverage?.partial && (
						<div>
							<div>
								本轮完整读取 {b.coverage.observed.length} 章 · 部分读取{" "}
								{b.coverage.partial.length} 章 · 源码读取{" "}
								{b.coverage.files?.length} 个文件
							</div>
							<div>
								搜索 {b.coverage.searches} 次 · 修改{" "}
								{b.coverage.modified?.length} 章 · 修改后重读{" "}
								{b.coverage.reread?.length} 章 · 工具失败 {b.coverage.failures}{" "}
								次
							</div>
						</div>
					)}
					{b.coverage?.goals &&
						Object.entries(b.coverage.goals).map(([goal, g]) => (
							<div key={goal}>
								{goal} · {g.completed.length} / {b.coverage?.total ?? "未知"} 章{" "}
								{g.missing.length ? `待核实 ${g.missing.join("、")}` : ""}{" "}
								{g.failed?.length ? `失败 ${g.failed.join("、")}` : ""}{" "}
								{g.reasons.join("、")}
							</div>
						))}
					{b.coverage?.goals && !Object.keys(b.coverage.goals).length && (
						<small>未声明章节覆盖</small>
					)}
					<details>
						<summary>查看检查证据与版本</summary>
						<pre style={{ whiteSpace: "pre-wrap" }}>
							{JSON.stringify(b, null, 2)}
						</pre>
					</details>
				</div>
			))}
			<small>
				模型调用 {report.usage.calls} 次 ·{" "}
				{report.usage.missing_calls ? "已知用量（部分缺失） · " : ""}输入{" "}
				{report.usage.input_tokens ?? report.usage.known_input_tokens ?? "未知"}{" "}
				· 输出{" "}
				{report.usage.output_tokens ??
					report.usage.known_output_tokens ??
					"未知"}{" "}
				Token · 含等待 {report.elapsed_seconds ?? "未知"} 秒
			</small>
			<Space wrap>
				<a href={`${base}/report.md`}>下载 Markdown 报告</a>
				<Button disabled={!available.length} loading={busy} onClick={download}>
					下载交付包（{available.length}）
				</Button>
			</Space>
			{error && <div role="alert">下载失败，请重试。</div>}
		</div>
	);
}
