import { useQuery } from "@tanstack/react-query";
import { Button, Input, Modal, Popconfirm } from "antd";
import {
	BookOpen,
	Info,
	LayoutGrid,
	Library,
	List,
	Menu,
	MessageCircle,
	Search,
	SquarePen,
	Terminal,
	Trash2,
	Upload,
} from "lucide-react";
import { useRef, useState } from "react";
import { type Book, catalog } from "./AgentBooks";
import { api, Conversation, type Session } from "./AgentPanel";
import { Composer, UploadBook } from "./Composer";
import { Download, HistoryButton } from "./History";
import { checkHealth } from "./health";
import "./product.css";

function Details({ book }: { book: Book }) {
	const [open, setOpen] = useState(false);
	const meta = useQuery({
		queryKey: ["inspect", book.book_id],
		enabled: open,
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
		<>
			<Button
				aria-label="查看详情"
				icon={<Info size={16} />}
				onClick={() => setOpen(true)}
			/>
			<Modal
				title="书籍详情"
				open={open}
				onCancel={() => setOpen(false)}
				footer={null}
			>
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
		</>
	);
}
function Shelf({ start }: { start: (id: string) => void }) {
	const [query, setQuery] = useState("");
	const [grid, setGrid] = useState(false);
	const [upload, setUpload] = useState(false);
	const library = useQuery({
		queryKey: ["catalog"],
		queryFn: catalog,
		retry: false,
	});
	const rows = library.data?.filter((b) =>
		[b.title, b.author]
			.join(" ")
			.toLowerCase()
			.includes(query.trim().toLowerCase()),
	);
	return (
		<section className="shelf4">
			<div className="toolbar">
				<Input
					style={{ maxWidth: 280 }}
					prefix={<Search size={15} />}
					aria-label="搜索书籍"
					placeholder="搜索书名或作者"
					value={query}
					onChange={(e) => setQuery(e.target.value)}
				/>
				<Button
					aria-label={grid ? "列表视图" : "书架视图"}
					icon={grid ? <List size={16} /> : <LayoutGrid size={16} />}
					onClick={() => setGrid(!grid)}
				/>
				<Button
					type="primary"
					icon={<Upload size={15} />}
					onClick={() => setUpload(true)}
				>
					上传 EPUB
				</Button>
			</div>
			<UploadBook
				open={upload}
				close={() => setUpload(false)}
				done={() => setUpload(false)}
			/>
			{library.isError ? (
				<p role="alert">
					书库暂不可用 <Button onClick={() => library.refetch()}>重试</Button>
				</p>
			) : library.isPending ? (
				"正在加载…"
			) : !rows?.length ? (
				<div className="blank">
					<BookOpen />
					<h3>{query ? "没有匹配的书籍" : "书库还是空的"}</h3>
					{!query && "上传 EPUB 后即可开始校对。"}
				</div>
			) : null}
			<div className={grid ? "shelves" : "bookrows"}>
				{rows?.map((b) => (
					<div className="bookitem" key={b.book_id}>
						<button
							type="button"
							className="cover"
							onClick={() => start(b.book_id)}
						>
							<span>{b.title}</span>
						</button>
						<div className="bookname">
							<strong>{b.title}</strong>
							<small>
								{b.author || "未知作者"} · {b.language || "未知语言"} ·{" "}
								{b.book_id.slice(0, 6)}
							</small>
						</div>
						<div className="bktools">
							<Details book={b} />
							<HistoryButton book={b.book_id} />
							<Button
								icon={<MessageCircle size={14} />}
								onClick={() => start(b.book_id)}
							>
								发起对话
							</Button>
						</div>
					</div>
				))}
			</div>
		</section>
	);
}

function Welcome({
	initial,
	created,
}: {
	initial: string[];
	created: (id: string) => void;
}) {
	const [ids, setIds] = useState(initial);
	const [text, setText] = useState("");
	const [mode, setMode] = useState("standard");
	const [repair, setRepair] = useState(true);
	const [error, setError] = useState("");
	const [busy, setBusy] = useState(false);
	const attempt = useRef({ session: "", request: crypto.randomUUID() });
	async function send() {
		if (!text.trim() || busy) return;
		setBusy(true);
		setError("");
		try {
			if (!attempt.current.session)
				attempt.current.session = (
					await api<Session>(
						"",
						{ title: Array.from(text.trim()).slice(0, 48).join("") },
						"POST",
					)
				).id;
			await api(
				`/${attempt.current.session}/runs`,
				{
					request_id: attempt.current.request,
					prompt: text,
					book_ids: ids,
					autonomy: mode,
					mode: repair ? "repair" : "report",
				},
				"POST",
			);
			created(attempt.current.session);
		} catch (e) {
			setError(String(e));
		} finally {
			setBusy(false);
		}
	}
	return (
		<div className="welcome">
			<div className="orb" />
			<h1>今天想处理哪些书籍？</h1>
			<Composer
				ids={ids}
				select={setIds}
				text={text}
				write={setText}
				mode={mode}
				change={setMode}
				repair={repair}
				permit={setRepair}
				busy={busy}
				send={send}
				active={false}
				queue={false}
				later={() => {}}
			/>
			<div className="hint">
				{repair
					? "修复会保存为新版本，原书始终保留。"
					: "仅检查，不保存书籍修改。"}
			</div>
			{error && <p role="alert">{error}</p>}
		</div>
	);
}
export function Product() {
	const [page, setPage] = useState("");
	const [generation, setGeneration] = useState(0);
	const [initial, setInitial] = useState<string[]>([]);
	const [nav, setNav] = useState(false);
	const [query, setQuery] = useState("");
	const [error, setError] = useState("");
	const sessions = useQuery({
		queryKey: ["sessions"],
		queryFn: () => api<Session[]>(""),
		retry: false,
	});
	const health = useQuery({
		queryKey: ["health"],
		queryFn: checkHealth,
		retry: 1,
	});
	const shelf = page === "shelf";
	function go(id: string) {
		setPage(id);
		setNav(false);
		setError("");
	}
	function start(book?: string) {
		setInitial(book ? [book] : []);
		setGeneration((n) => n + 1);
		go("");
	}
	async function remove(id: string) {
		try {
			await api(`/${id}`, undefined, "DELETE");
			if (id === page) start();
			await sessions.refetch();
		} catch (e) {
			setError(String(e));
		}
	}
	return (
		<div className={`product${nav ? " expanded" : ""}`}>
			{nav && (
				<button
					type="button"
					aria-label="关闭导航"
					className="shade"
					onClick={() => setNav(false)}
				/>
			)}
			<aside>
				<div className="brand">
					<svg aria-hidden="true" width="27" height="27" viewBox="0 0 32 32">
						<path d="M1 4l13 5v20L1 24zM17 9l14-6-4 13-10 5zM17 24l10-5v5l-10 5z" />
					</svg>
					Booklint
				</div>
				<button
					type="button"
					className={!page ? "chosen" : ""}
					onClick={() => start()}
				>
					<SquarePen />
					新对话
				</button>
				<button
					type="button"
					className={shelf ? "chosen" : ""}
					onClick={() => go("shelf")}
				>
					<Library />
					书籍管理
				</button>
				<Input
					variant="borderless"
					prefix={<Search size={15} />}
					aria-label="搜索对话"
					placeholder="搜索对话"
					value={query}
					onChange={(e) => setQuery(e.target.value)}
				/>
				<nav>
					{sessions.data
						?.filter((s) =>
							s.title.toLowerCase().includes(query.trim().toLowerCase()),
						)
						.map((s) => (
							<div key={s.id} className={s.id === page ? "chosen" : ""}>
								<button
									className="threadName"
									type="button"
									title={s.title}
									onClick={() => go(s.id)}
								>
									{s.title}
								</button>
								<Popconfirm
									title="删除对话及其任务记录？"
									description="已保存的书籍版本会保留。"
									okText="删除"
									cancelText="取消"
									onConfirm={() => remove(s.id)}
								>
									<button
										className="deleteThread"
										type="button"
										aria-label="删除对话"
									>
										<Trash2 />
									</button>
								</Popconfirm>
							</div>
						))}
					{sessions.isError && <p role="alert">{sessions.error.message}</p>}
				</nav>
				<a href="/dev">
					<Terminal />
					开发者工作台{" "}
					<span
						className={health.isSuccess ? "connected" : ""}
						title={health.isSuccess ? "服务已连接" : "检查服务连接"}
					/>
				</a>
			</aside>
			<section className="workspace">
				<div className="top">
					<button
						type="button"
						className="mobileNav"
						aria-label="打开导航"
						onClick={() => setNav(true)}
					>
						<Menu size={18} />
					</button>
					<strong>
						{shelf
							? "书籍管理"
							: sessions.data?.find((s) => s.id === page)?.title || "新对话"}
					</strong>
				</div>
				{error && <p role="alert">{error}</p>}
				{shelf ? (
					<Shelf start={start} />
				) : page ? (
					<Conversation key={page} id={page} product />
				) : (
					<Welcome
						key={generation}
						initial={initial}
						created={(id) => {
							go(id);
							void sessions.refetch();
						}}
					/>
				)}
			</section>
		</div>
	);
}
