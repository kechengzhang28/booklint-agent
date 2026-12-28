import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Modal, Popconfirm, Select, Space } from "antd";
import { History, Download as Icon } from "lucide-react";
import { useState } from "react";

type Version = {
	version: string;
	parent_version?: string;
	kind: string;
	current: boolean;
};
type Props = { book: string; base?: string; target?: string };
type Difference = {
	path: string;
	line?: number;
	paragraph?: number;
	start: number;
	original: string;
	replacement: string;
	context?: string;
	truncated?: boolean;
	warning?: string;
	status?: string;
};
type Page = {
	result: { items: Difference[]; total: number; next_offset: number | null };
};
async function request(book: string, path: string, data?: object) {
	const response = await fetch(
		`/api/books/${encodeURIComponent(book)}${path}`,
		data
			? {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify(data),
				}
			: {},
	);
	if (!response.ok) {
		const info = await response.json().catch(() => null);
		throw Error(
			typeof info?.detail === "string" ? info.detail : "操作失败，请刷新后重试",
		);
	}
	return response;
}

export function Download({ book, version }: { book: string; version: string }) {
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState("");
	async function save() {
		setBusy(true);
		setError("");
		try {
			const file = await request(book, `/download?version=${version}`);
			const link = document.createElement("a");
			link.href = URL.createObjectURL(await file.blob());
			link.download = `booklint-${version.slice(0, 10)}.epub`;
			link.click();
			setTimeout(() => URL.revokeObjectURL(link.href), 30000);
		} catch (e) {
			setError(String(e));
		} finally {
			setBusy(false);
		}
	}
	return (
		<>
			<Button icon={<Icon size={14} />} loading={busy} onClick={save}>
				下载 EPUB
			</Button>
			{error && <div role="alert">{error}</div>}
		</>
	);
}

function Versions({ book, base, target }: Props) {
	const history = useQuery<Version[]>({
		queryKey: ["versions", book],
		queryFn: async () => (await request(book, "/versions")).json(),
		retry: false,
	});
	const versions = history.data ?? [];
	const current = versions.find((v) => v.current)?.version;
	const [from, setFrom] = useState(base);
	const [to, setTo] = useState(target);
	const [view, setView] = useState("source");
	const [offset, setOffset] = useState(0);
	const [notice, setNotice] = useState("");
	const [saving, setSaving] = useState(false);
	const right = to ?? current;
	const left =
		from ??
		versions.find((v) => v.version === right)?.parent_version ??
		versions[0]?.version;
	const options = versions.map((v, i) => ({
		value: v.version,
		label:
			(i ? `修订 ${i}` : "原书") +
			" · " +
			v.version.slice(0, 9) +
			(v.current ? " · 当前" : ""),
	}));
	const diff = useQuery<Page>({
		queryKey: ["compare", book, left, right, view, offset],
		enabled: !!left && !!right && left !== right,
		retry: false,
		queryFn: async () =>
			(
				await request(book, "/tools/diff", {
					base: left,
					target: right,
					view,
					offset,
				})
			).json(),
	});
	async function restore(version: string) {
		setSaving(true);
		setNotice("");
		try {
			await request(book, "/restore", { version, expected_version: current });
			setNotice(`已恢复至 ${version.slice(0, 9)}，其他版本仍可查看。`);
		} catch (e) {
			setNotice(String(e));
		} finally {
			await history.refetch();
			setSaving(false);
		}
	}
	const page = diff.data?.result;
	return (
		<div className="revisions">
			{history.isError && <Alert type="error" title={history.error.message} />}
			{history.isPending && "正在读取版本…"}
			<Space wrap>
				<Select
					aria-label="基准版本"
					options={options}
					value={left}
					onChange={(v) => {
						setFrom(v);
						setOffset(0);
					}}
				/>
				<span>→</span>
				<Select
					aria-label="目标版本"
					options={options}
					value={right}
					onChange={(v) => {
						setTo(v);
						setFrom(left);
						setOffset(0);
					}}
				/>
				<Select
					aria-label="对比内容"
					options={[
						{ value: "source", label: "源码差异" },
						{ value: "patch", label: "正文片段" },
						{ value: "resource", label: "文件变动" },
					]}
					value={view}
					onChange={(v) => {
						setView(v);
						setOffset(0);
					}}
				/>
			</Space>
			{notice && <p role="status">{notice}</p>}
			{diff.isError && <Alert type="error" title={diff.error.message} />}
			{diff.isFetching && "正在比较…"}
			{left === right && left && <p>两个版本相同。</p>}
			{left !== right && page && (
				<>
					<div>共 {page.total} 项差异</div>
					{page.items.map((d) => (
						<div
							className="delta"
							key={[d.path, d.line, d.paragraph, d.start].join("/")}
						>
							<strong>{d.path}</strong>{" "}
							{d.line
								? `第 ${d.line} 行`
								: d.paragraph
									? `第 ${d.paragraph} 段`
									: ""}
							{d.status === "added"
								? " 新增"
								: d.status === "removed"
									? " 移除"
									: d.status === "modified"
										? " 修改"
										: ""}
							{d.warning ||
								(d.start !== undefined && (
									<>
										<small> · 字符偏移 {d.start}</small>
										<del>
											− {d.context}
											{d.original}
										</del>
										<ins>
											+ {d.context}
											{d.replacement}
										</ins>
										{d.truncated && "片段已截断，请切换至源码差异。"}
									</>
								))}
						</div>
					))}
					{page.total > 20 && (
						<Space>
							<Button disabled={!offset} onClick={() => setOffset(offset - 20)}>
								上一页
							</Button>
							<Button
								disabled={page.next_offset === null}
								onClick={() => setOffset(page.next_offset ?? 0)}
							>
								下一页
							</Button>
						</Space>
					)}
				</>
			)}
			<Space wrap>
				{right && <Download book={book} version={right} />}
				{current && right && left && left !== right && (
					<Popconfirm
						title="确认切换当前版本？"
						description="原书及其他修订版将保留。"
						okText="确认恢复"
						cancelText="取消"
						onConfirm={() => restore(current === right ? left : right)}
					>
						<Button disabled={saving || history.isFetching}>
							{current === right ? "恢复到基准版本" : "恢复到目标版本"}
						</Button>
					</Popconfirm>
				)}
			</Space>
		</div>
	);
}

export function HistoryButton(props: Props & { dismiss?: () => void }) {
	const [open, setOpen] = useState(!!props.dismiss);
	return (
		<>
			{!props.dismiss && (
				<Button icon={<History size={15} />} onClick={() => setOpen(true)}>
					{props.target && props.base !== props.target
						? "查看修改"
						: "版本历史"}
				</Button>
			)}
			<Modal
				width={790}
				title="版本历史与比较"
				footer={null}
				open={open}
				onCancel={() => {
					setOpen(false);
					props.dismiss?.();
				}}
				destroyOnHidden
			>
				{open && <Versions {...props} />}
			</Modal>
		</>
	);
}
