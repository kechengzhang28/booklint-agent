import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Checkbox, Dropdown, Input, Modal, Select, Space } from "antd";
import {
	ArrowUp,
	BookOpen,
	Check,
	ChevronDown,
	FileCheck2,
	Library,
	Plus,
	Upload,
	X,
} from "lucide-react";
import { useRef, useState } from "react";
import { catalog } from "./AgentBooks";
import { sendAction } from "./agentEvents";
import { usePreferences } from "./preferences";

export function UploadBook({
	done,
	open,
	close,
}: {
	done: (keys: string[]) => void;
	open: boolean;
	close: () => void;
}) {
	const client = useQueryClient();
	const [error, setError] = useState("");
	const [busy, setBusy] = useState(false);
	const file = useRef<HTMLInputElement>(null);
	async function save(files: File[]) {
		if (!files.length || busy) return;
		setBusy(true);
		setError("");
		const keys = new Set<string>(),
			errors: string[] = [];
		try {
			for (const data of files) {
				try {
					if (!/\.epub$/i.test(data.name) || data.size > 64 * 1024 * 1024)
						throw Error("请选择不超过 64 MiB 的 EPUB");
					const response = await fetch("/api/books", {
						method: "POST",
						headers: { "Content-Type": "application/epub+zip" },
						body: data,
					});
					const body = await response.json();
					if (!response.ok)
						throw Error(
							typeof body.detail === "string" ? body.detail : "导入失败",
						);
					keys.add(body.book_id);
				} catch (e) {
					errors.push(`${data.name} · ${String(e)}`);
				}
			}
			await client.invalidateQueries({ queryKey: ["catalog"] });
			if (errors.length)
				setError(`已入库 ${keys.size} 本。${errors.join("；")}`);
			else done([...keys]);
		} finally {
			setBusy(false);
		}
	}
	return (
		<Modal
			title="上传 EPUB"
			open={open}
			onCancel={() => {
				if (!busy) {
					setError("");
					close();
				}
			}}
			footer={null}
		>
			<input
				ref={file}
				hidden
				type="file"
				multiple
				accept=".epub,application/epub+zip"
				onChange={(e) => {
					void save(Array.from(e.target.files ?? []));
					e.target.value = "";
				}}
			/>
			<button
				className="dropbook"
				type="button"
				disabled={busy}
				onClick={() => file.current?.click()}
				onDragOver={(e) => e.preventDefault()}
				onDrop={(e) => {
					e.preventDefault();
					void save(Array.from(e.dataTransfer.files));
				}}
			>
				<Upload />
				{busy ? "正在导入…" : "点击选择，或拖入多本 EPUB"}
				<small>保留原书 · 最大 64 MiB</small>
			</button>
			{error && <p role="alert">{error}</p>}
		</Modal>
	);
}

type Props = {
	ids: string[];
	select: (ids: string[]) => void;
	text: string;
	write: (s: string) => void;
	busy: boolean;
	send: (later: boolean) => void;
	mode: string;
	change: (s: string) => void;
	repair: boolean;
	permit: (b: boolean) => void;
	active: boolean;
	queue: boolean;
	publishing?: boolean;
	later: (b: boolean) => void;
};
const modes = [
	["writing", "写作模式", "遇到歧义时与你讨论"],
	["standard", "标准模式", "仅在重要取舍时询问"],
	["automatic", "自动模式", "自主判断，不主动提问"],
];
export function Composer(p: Props) {
	const shortcut = usePreferences((s) => s.values.shortcut);
	const books = useQuery({
		queryKey: ["catalog"],
		queryFn: catalog,
		retry: false,
	});
	const [panel, setPanel] = useState("");
	const [query, setQuery] = useState("");
	const [pending, setPending] = useState<string[]>([]);
	function choose() {
		setQuery("");
		setPending(p.ids);
		setPanel("choose");
	}
	const rows =
		books.data?.filter((b) =>
			[b.title, b.author, b.language]
				.join(" ")
				.toLowerCase()
				.includes(query.toLowerCase()),
		) ?? [];
	return (
		<div className="writebox">
			{p.ids.length > 0 && (
				<div className="chips">
					{p.ids.map((key) => (
						<button
							type="button"
							key={key}
							onClick={() => p.select(p.ids.filter((k) => k !== key))}
							disabled={p.busy}
						>
							<BookOpen size={14} />
							{books.data?.find((b) => b.book_id === key)?.title ||
								key.slice(0, 8)}
							<X size={13} />
						</button>
					))}
				</div>
			)}
			<textarea
				aria-label="描述任务"
				value={p.text}
				rows={2}
				onInput={(e) => {
					const t = e.currentTarget;
					t.style.height = "auto";
					t.style.height = `${t.scrollHeight}px`;
				}}
				maxLength={16000}
				disabled={p.busy}
				placeholder={
					p.active
						? "补充要求，或 Alt + Enter 排队"
						: "描述任务，输入 @ 引用书籍…"
				}
				onChange={(e) => {
					const v = e.target.value;
					if (v.endsWith("@") && v.length === p.text.length + 1) choose();
					else p.write(v);
				}}
				onKeyDown={(e) => {
					if (
						e.key !== "Enter" ||
						(shortcut === "ctrl" && !e.ctrlKey && !e.metaKey && !e.altKey)
					)
						return;
					const action = sendAction(
						e.shiftKey,
						e.altKey,
						e.nativeEvent.isComposing,
						p.queue,
					);
					if (action !== "newline") {
						e.preventDefault();
						p.send(action === "queue");
					}
				}}
			/>
			<div className="actions">
				<Dropdown
					disabled={p.busy}
					trigger={["click"]}
					placement="topLeft"
					menu={{
						items: [
							{ key: "upload", label: "上传 EPUB", icon: <Upload size={16} /> },
							{ key: "choose", label: "引用书籍", icon: <Library size={16} /> },
						],
						onClick: ({ key }) => (key === "choose" ? choose() : setPanel(key)),
					}}
				>
					<button type="button" aria-label="添加书籍">
						<Plus size={19} />
					</button>
				</Dropdown>
				{p.active && (
					<Select
						size="small"
						disabled={p.publishing}
						value={p.queue ? "queue" : "steer"}
						options={[
							{ value: "steer", label: "引导当前任务" },
							{ value: "queue", label: "完成后发送" },
						]}
						onChange={(v) => p.later(v === "queue")}
					/>
				)}
				{(!p.active || p.queue) && (
					<>
						<Dropdown
							trigger={["click"]}
							placement="topLeft"
							menu={{
								items: modes.map(([key, label, note]) => ({
									key,
									label: (
										<div>
											{label}
											<br />
											<small>{note}</small>
										</div>
									),
									icon: key === p.mode ? <Check size={14} /> : undefined,
								})),
								onClick: ({ key }) => p.change(key),
							}}
						>
							<button type="button">
								{modes.find((m) => m[0] === p.mode)?.[1]}
								<ChevronDown size={13} />
							</button>
						</Dropdown>
						<button
							type="button"
							aria-pressed={!p.repair}
							title="仅检查时禁止保存书籍修改"
							onClick={() => p.permit(!p.repair)}
						>
							<FileCheck2 size={15} />
							{p.repair ? "允许修复" : "仅检查"}
						</button>
					</>
				)}
				<Button
					type="primary"
					aria-label="发送"
					shape="circle"
					disabled={!p.text.trim() || p.busy}
					onClick={() => p.send(p.queue)}
				>
					<ArrowUp size={17} />
				</Button>
			</div>
			<UploadBook
				open={panel === "upload"}
				close={() => setPanel("")}
				done={(keys) => {
					p.select([...new Set([...p.ids, ...keys])]);
					setPanel("");
				}}
			/>
			<Modal
				title="引用书籍"
				open={panel === "choose"}
				onCancel={() => setPanel("")}
				okText="确认引用"
				cancelText="取消"
				onOk={() => {
					p.select(pending);
					setPanel("");
				}}
			>
				<Input
					placeholder="搜索书名或作者"
					value={query}
					onChange={(e) => setQuery(e.target.value)}
				/>
				<Space style={{ marginBlock: 10 }}>
					<Button
						size="small"
						onClick={() =>
							setPending([
								...new Set([...pending, ...rows.map((b) => b.book_id)]),
							])
						}
					>
						全部
					</Button>
					<Button size="small" onClick={() => setPending([])}>
						清空
					</Button>
					已选 {pending.length} 本
				</Space>
				<div className="pickbooks">
					{rows.map((b) => (
						<Checkbox
							key={b.book_id}
							checked={pending.includes(b.book_id)}
							onChange={(e) =>
								setPending(
									e.target.checked
										? [...pending, b.book_id]
										: pending.filter((k) => k !== b.book_id),
								)
							}
						>
							{b.title}　{b.author} · {b.book_id.slice(0, 6)}
						</Checkbox>
					))}
				</div>
				{!rows.length && (
					<p>
						{books.isError
							? "加载失败"
							: books.isPending
								? "正在加载…"
								: "没有匹配的书籍"}
					</p>
				)}
			</Modal>
		</div>
	);
}
