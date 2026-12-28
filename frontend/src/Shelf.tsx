import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Checkbox, Dropdown, Input, Modal, Select } from "antd";
import {
	BookOpen,
	Download as DownloadIcon,
	Ellipsis,
	History,
	Info,
	LayoutGrid,
	List,
	MessageCircle,
	Search,
	Trash2,
	Upload,
} from "lucide-react";
import { useState } from "react";
import { type Book, catalog } from "./AgentBooks";
import { UploadBook } from "./Composer";
import { Download, HistoryButton } from "./History";
import { usePreferences } from "./preferences";

function Details({ book, close }: { book: Book; close: () => void }) {
	const meta = useQuery({
		queryKey: ["inspect", book.book_id],

		queryFn: async () => {
			const res = await fetch(`/api/books/${book.book_id}/tools/inspect`, {
				method: "POST",
				headers: { "Content-Type": "application/json" },
				body: "{}",
			});
			if (!res.ok) throw Error("无法读取书籍详情");
			return (await res.json()).result as {
				title: string;
				author: string;
				language: string;
				epub_version: string;
				version: string;
				characters?: number;
				spine?: { total: number; failed: number };
			};
		},
	});
	const data = meta.data;
	return (
		<Modal title="书籍详情" open onCancel={close} footer={null}>
			{meta.isError ? (
				meta.error.message
			) : data ? (
				<div className="revisions">
					<h2>{data.title || book.title}</h2>
					<div>作者　{data.author || "未知"}</div>
					<div>
						语言　{data.language || "未知"}　 ·　EPUB{" "}
						{data.epub_version || "未知"}
					</div>
					<div>
						章节　{data.spine?.total ?? "未知"}　 ·　字符　
						{data.characters?.toLocaleString() ?? "未知"}
					</div>
					<div>当前版本　{data.version.slice(0, 12)}</div>
					<Download book={book.book_id} version={data.version} />
				</div>
			) : (
				"正在读取…"
			)}
		</Modal>
	);
}
function Cover({ book, start }: { book: Book; start: () => void }) {
	const [fallback, setFallback] = useState(false);
	return (
		<button
			className="cover"
			type="button"
			aria-label={`引用 ${book.title}`}
			onClick={start}
		>
			{fallback ? (
				<span>{book.title}</span>
			) : (
				<img
					loading="lazy"
					alt={book.title}
					src={`/api/books/${book.book_id}/cover?v=${book.current_version}`}
					onError={() => setFallback(true)}
				/>
			)}
		</button>
	);
}

export function Shelf({ start }: { start: (ids: string[]) => void }) {
	const client = useQueryClient();
	const [query, setQuery] = useState("");
	const [grid, setGrid] = useState(usePreferences.getState().values.grid);
	const [upload, setUpload] = useState(false);
	const [selected, setSelected] = useState<string[]>([]);
	const [deleting, setDeleting] = useState<string[]>([]);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState("");
	const [sort, setSort] = useState("导入时间");
	const [details, setDetails] = useState<Book>();
	const [history, setHistory] = useState<Book>();
	const library = useQuery({
		queryKey: ["catalog"],
		queryFn: catalog,
		retry: false,
	});
	const rows = (library.data ?? []).filter((b) =>
		[b.title, b.author]
			.join(" ")
			.toLowerCase()
			.includes(query.trim().toLowerCase()),
	);
	if (sort === "书名")
		rows.sort((a, b) => a.title.localeCompare(b.title, "zh"));
	if (sort === "大小") rows.sort((a, b) => b.size_bytes - a.size_bytes);
	if (sort === "最近使用")
		rows.sort((a, b) => (b.last_used ?? "").localeCompare(a.last_used ?? ""));
	const all =
		rows.length > 0 && rows.every((b) => selected.includes(b.book_id));
	function toggle(ids: string[], enabled: boolean) {
		setSelected(
			enabled
				? [...new Set([...selected, ...ids])]
				: selected.filter((id) => !ids.includes(id)),
		);
	}
	async function perform(action: string, ids: string[]) {
		if (busy) return;
		setBusy(true);
		setError("");
		try {
			const response = await fetch(`/api/books/${action}`, {
				method: "POST",
				headers: { "Content-Type": "application/json" },
				body: JSON.stringify({ book_ids: ids }),
			});
			if (!response.ok) {
				const data = await response.json();
				throw Error(
					typeof data.detail === "string"
						? data.detail
						: "操作失败，请检查书籍状态",
				);
			}
			if (action === "export") {
				const link = document.createElement("a");
				link.href = URL.createObjectURL(await response.blob());
				link.download = ids.length === 1 ? "booklint.epub" : "books.zip";
				link.click();
				setTimeout(() => URL.revokeObjectURL(link.href), 30000);
			} else {
				toggle(ids, false);
				await client.invalidateQueries({ queryKey: ["catalog"] });
				client.removeQueries({ queryKey: ["session"], type: "inactive" });
			}
		} catch (e) {
			setError(String(e));
		} finally {
			setBusy(false);
			setDeleting([]);
		}
	}
	return (
		<section className="shelf4">
			<div className="toolbar">
				<Input
					style={{ maxWidth: 260 }}
					prefix={<Search size={15} />}
					placeholder="搜索书名或作者"
					aria-label="搜索书籍"
					value={query}
					onChange={(e) => setQuery(e.target.value)}
				/>
				<Select
					aria-label="排序"
					options={["导入时间", "最近使用", "书名", "大小"].map((value) => ({
						value,
						label: value,
					}))}
					value={sort}
					onChange={setSort}
				/>
				{selected.length > 0 && (
					<Button
						danger
						aria-label="批量删除"
						disabled={busy}
						icon={<Trash2 size={15} />}
						onClick={() => setDeleting(selected)}
					/>
				)}
				<Button
					aria-label={grid ? "列表视图" : "书架视图"}
					icon={grid ? <List size={16} /> : <LayoutGrid size={16} />}
					onClick={() => setGrid(!grid)}
				/>
				{selected.length ? (
					<>
						<Button
							disabled={busy}
							icon={<DownloadIcon size={15} />}
							onClick={() => perform("export", selected)}
						>
							导出
						</Button>
						<Button type="primary" onClick={() => start(selected)}>
							发起对话
						</Button>
					</>
				) : (
					<Button
						type="primary"
						icon={<Upload size={15} />}
						onClick={() => setUpload(true)}
					>
						上传 EPUB
					</Button>
				)}
			</div>
			<div className="selection">
				<Checkbox
					checked={all}
					disabled={!rows.length}
					indeterminate={!all && rows.some((b) => selected.includes(b.book_id))}
					onChange={(e) =>
						toggle(
							rows.map((b) => b.book_id),
							e.target.checked,
						)
					}
				>
					全选当前结果
				</Checkbox>
				{selected.length ? (
					<>
						<small>已选 {selected.length} 本</small>
						<Button type="link" onClick={() => setSelected([])}>
							清空选择
						</Button>
					</>
				) : (
					<small>{rows.length} 本</small>
				)}
			</div>
			<UploadBook
				open={upload}
				close={() => setUpload(false)}
				done={() => setUpload(false)}
			/>
			{details && (
				<Details book={details} close={() => setDetails(undefined)} />
			)}
			{history && (
				<HistoryButton
					book={history.book_id}
					dismiss={() => setHistory(undefined)}
				/>
			)}
			<Modal
				title={`永久删除 ${deleting.length} 本书？`}
				open={!!deleting.length}
				okText="永久删除"
				cancelText="取消"
				okButtonProps={{ danger: true }}
				confirmLoading={busy}
				onCancel={() => setDeleting([])}
				onOk={() => perform("delete", deleting)}
			>
				<p>
					书库中的原书、修订版本和便签将被删除，无法恢复。历史对话仍会保留。共享存储中的未引用数据由离线清理回收。
				</p>
			</Modal>
			{error && <p role="alert">{error}</p>}
			{library.isError ? (
				<p role="alert">
					书库暂不可用 <Button onClick={() => library.refetch()}>重试</Button>
				</p>
			) : library.isPending ? (
				"正在加载…"
			) : !rows.length ? (
				<div className="blank">
					<BookOpen />
					<h3>{query ? "没有匹配的书籍" : "书库还是空的"}</h3>
					{!query && "上传 EPUB 后即可开始校对。"}
				</div>
			) : null}
			<div className={grid ? "shelves" : "bookrows"}>
				{rows.map((b) => {
					const id = b.book_id;
					return (
						<div
							key={id}
							className={`bookitem${selected.includes(id) ? " picked" : ""}`}
						>
							<Checkbox
								aria-label={`选择 ${b.title}`}
								checked={selected.includes(id)}
								onChange={(e) => toggle([id], e.target.checked)}
							/>
							<Cover
								key={b.current_version}
								book={b}
								start={() => start([id])}
							/>
							<div className="bookname">
								<strong>{b.title}</strong>
								<small>
									{b.author || "未知作者"} · {b.language || "未知语言"} ·{" "}
									{Math.ceil(b.size_bytes / 1024)} KB
								</small>
							</div>
							<div className="bktools">
								<Button
									type="text"
									aria-label="查看详情"
									icon={<Info size={16} />}
									onClick={() => setDetails(b)}
								/>
								<Button
									type="text"
									aria-label="发起对话"
									icon={<MessageCircle size={16} />}
									onClick={() => start([id])}
								/>
								<Dropdown
									trigger={["click"]}
									menu={{
										items: [
											{
												key: "details",
												label: "查看详情",
												icon: <Info size={15} />,
											},
											{
												key: "chat",
												label: "发起对话",
												icon: <MessageCircle size={15} />,
											},
											{
												key: "history",
												label: "版本历史",
												icon: <History size={15} />,
											},
											{
												key: "export",
												label: "导出 EPUB",
												icon: <DownloadIcon size={15} />,
											},
											{ type: "divider" },
											{
												key: "delete",
												label: "删除书籍",
												danger: true,
												icon: <Trash2 size={15} />,
											},
										],
										onClick: ({ key }) => {
											if (key === "details") setDetails(b);
											if (key === "chat") start([id]);
											if (key === "history") setHistory(b);
											if (key === "export") void perform(key, [id]);
											if (key === "delete") setDeleting([id]);
										},
									}}
								>
									<Button
										type="text"
										aria-label="更多书籍操作"
										icon={<Ellipsis size={17} />}
									/>
								</Dropdown>
							</div>
						</div>
					);
				})}
			</div>
		</section>
	);
}
