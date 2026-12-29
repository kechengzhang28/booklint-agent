import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ConfigProvider, Dropdown, Input, Modal, theme } from "antd";
import {
	ChartNoAxesColumn,
	Ellipsis,
	Library,
	Menu,
	Pencil,
	Pin,
	PinOff,
	Search,
	SquarePen,
	Terminal,
	Trash2,
} from "lucide-react";
import { useRef, useState } from "react";
import { Conversation } from "./AgentPanel";
import { Composer } from "./Composer";
import { checkHealth } from "./health";
import { PreferencesButton } from "./PersonalSettings";
import { drafts, modelOptions, usePreferences } from "./preferences";
import { Shelf } from "./Shelf";
import { Usage } from "./Usage";
import { api, type Session } from "./useSession";
import "./product.css";
import "./library.css";
import "./panels.css";
import "./night.css";

function Welcome({
	initial,
	created,
}: {
	initial: string[];
	created: (id: string) => void;
}) {
	const [ids, setIds] = useState(initial);
	const [text, write] = useState(() => drafts.get("welcome") ?? "");
	function setText(value: string) {
		drafts.set("welcome", value);
		write(value);
	}
	const prefs = usePreferences((s) => s.values);
	const [choice, setMode] = useState<string>();
	const mode = choice ?? prefs.mode;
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
					...modelOptions(prefs),
					prompt: text,
					book_ids: ids,
					autonomy: mode,
					mode: repair ? "repair" : "report",
				},
				"POST",
			);
			drafts.delete("welcome");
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
function ThreadMenu({
	session,
	refresh,
	remove,
}: {
	session: Session;
	refresh: () => void;
	remove: () => void;
}) {
	const [dialog, setDialog] = useState("");
	const [title, setTitle] = useState(session.title);
	const [error, setError] = useState("");
	async function update(body: object) {
		try {
			await api(`/${session.id}`, body, "PATCH");
			refresh();
			setDialog("");
		} catch (e) {
			setError(String(e));
			setDialog("error");
		}
	}
	return (
		<>
			<Dropdown
				trigger={["click"]}
				menu={{
					items: [
						{
							key: "pin",
							label: session.pinned ? "取消置顶" : "置顶",
							icon: session.pinned ? <PinOff size={15} /> : <Pin size={15} />,
						},
						{ key: "rename", label: "重命名", icon: <Pencil size={15} /> },
						{
							key: "delete",
							label: "删除对话",
							danger: true,
							icon: <Trash2 size={15} />,
						},
					],
					onClick: ({ key }) => {
						setTitle(session.title);
						if (key === "pin") void update({ pinned: !session.pinned });
						else setDialog(key);
					},
				}}
			>
				<button
					className="deleteThread"
					type="button"
					aria-label="更多对话操作"
				>
					<Ellipsis />
				</button>
			</Dropdown>
			<Modal
				open={!!dialog}
				title={
					dialog === "rename"
						? "重命名对话"
						: dialog === "delete"
							? "删除对话及其任务记录？"
							: "操作失败"
				}
				onCancel={() => setDialog("")}
				okText={dialog === "delete" ? "删除" : "确认"}
				okButtonProps={{
					danger: dialog === "delete",
					disabled: dialog === "rename" && !title.trim(),
				}}
				cancelText="取消"
				onOk={() => {
					if (dialog === "rename") return update({ title });
					if (dialog === "delete") remove();
					setDialog("");
				}}
			>
				{dialog === "rename" ? (
					<Input
						aria-label="对话标题"
						maxLength={160}
						value={title}
						onChange={(e) => setTitle(e.target.value)}
					/>
				) : dialog === "delete" ? (
					"已保存的书籍版本会保留。"
				) : (
					error
				)}
			</Modal>
		</>
	);
}
const statusText: Record<string, string> = {
	completed: "已完成",
	running: "进行中",
	waiting: "等待答复",
	paused: "已暂停",
	cancelled: "已取消",
	queued: "排队中",
};
export function Product() {
	const dark = usePreferences((s) => (s.preview ?? s.values.theme) === "dark");
	const client = useQueryClient();
	const [page, setPage] = useState("");
	const [generation, setGeneration] = useState(0);
	const [initial, setInitial] = useState<string[]>([]);
	const [nav, setNav] = useState(false);
	const [query, setQuery] = useState("");
	const [error, setError] = useState("");
	const sessions = useQuery({
		queryKey: ["sessions", query],
		queryFn: () => api<Session[]>(`?query=${encodeURIComponent(query.trim())}`),
		refetchInterval: (q) =>
			q.state.data?.some(
				(s) => s.status && ["running", "waiting", "queued"].includes(s.status),
			)
				? 5000
				: false,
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
	function start(ids: string[] = []) {
		if (ids.length || !page) drafts.delete("welcome");
		setInitial(ids);
		setGeneration((n) => n + 1);
		go("");
	}
	async function remove(id: string) {
		try {
			await api(`/${id}`, undefined, "DELETE");
			drafts.delete(id);
			if (id === page) start();
			await sessions.refetch();
		} catch (e) {
			setError(String(e));
		}
	}
	return (
		<ConfigProvider
			theme={{
				algorithm: dark ? theme.darkAlgorithm : theme.defaultAlgorithm,
				token: {
					colorPrimary: dark ? "#dedede" : "#171717",
					colorTextLightSolid: dark ? "#171717" : "#fff",
				},
			}}
		>
			<div
				className={`product${nav ? " expanded" : ""}${dark ? " night" : ""}`}
			>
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
						{sessions.data?.map((s) => (
							<div key={s.id} className={s.id === page ? "chosen" : ""}>
								<button
									className="threadName"
									type="button"
									title={s.title}
									onClick={() => go(s.id)}
								>
									{s.pinned && <Pin size={12} />} {s.title}
								</button>
								{s.status && (
									<span
										title={statusText[s.status] ?? s.status}
										role="img"
										aria-label={statusText[s.status] ?? s.status}
										className={`threadStatus ${s.status}`}
									/>
								)}
								<ThreadMenu
									session={s}
									remove={() => void remove(s.id)}
									refresh={() =>
										void client.invalidateQueries({ queryKey: ["sessions"] })
									}
								/>
							</div>
						))}
						{sessions.isError && <p role="alert">{sessions.error.message}</p>}
					</nav>
					<button
						type="button"
						className={page === "usage" ? "chosen" : ""}
						onClick={() => go("usage")}
					>
						<ChartNoAxesColumn />
						使用情况
					</button>
					<PreferencesButton />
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
							{page === "usage"
								? "使用情况"
								: shelf
									? "书籍管理"
									: sessions.data?.find((s) => s.id === page)?.title ||
										"新对话"}
						</strong>
					</div>
					{error && <p role="alert">{error}</p>}
					{page === "usage" ? (
						<Usage go={go} />
					) : shelf ? (
						<Shelf start={start} />
					) : page ? (
						<Conversation key={page} id={page} product />
					) : (
						<Welcome
							key={generation}
							initial={initial}
							created={(id) => {
								go(id);
								setQuery("");
								void client.invalidateQueries({ queryKey: ["sessions"] });
							}}
						/>
					)}
				</section>
			</div>
		</ConfigProvider>
	);
}
