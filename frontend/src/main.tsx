import {
	QueryClient,
	QueryClientProvider,
	useQuery,
} from "@tanstack/react-query";
import { Button, ConfigProvider } from "antd";
import { createRoot } from "react-dom/client";
import { create } from "zustand";
import { checkHealth } from "./health";
import { Playground } from "./Playground";
import { Reader } from "./Reader";
import "./style.css";

const client = new QueryClient();
const usePanel = create<{ open: boolean; toggle: () => void }>((set) => ({
	open: false,
	toggle: () => set((s) => ({ open: !s.open })),
}));
function App() {
	const q = useQuery({ queryKey: ["health"], queryFn: checkHealth, retry: 1 });
	const { open, toggle } = usePanel();
	return (
		<main>
			<header>
				BookLint <span>Agent</span>
			</header>
			<a href="/dev">开发者工作台 ↗</a>
			<Reader />
			<article>
				<small>01　/　LOCAL SERVICE</small>
				<h1>本地服务</h1>
				<p role="status">
					<i className={q.isFetching ? "busy" : q.isSuccess ? "ok" : "error"} />
					{q.isFetching
						? "正在检查连接…"
						: q.isSuccess
							? "已连接到 BookLint 后端"
							: "连接失败，请检查后端是否已启动。"}
				</p>
				<Button
					type="primary"
					loading={q.isFetching}
					onClick={() => q.refetch()}
				>
					重新检查
				</Button>
				<Button type="text" aria-expanded={open} onClick={toggle}>
					{open ? "收起详情" : "连接详情"}
				</Button>
				{open && (
					<pre>
						GET /api/health ·{" "}
						{q.isFetching ? "…" : q.isSuccess ? q.data : "不可用"}
					</pre>
				)}
			</article>
			<footer>开发预览版　/　只读预览 · Agent 对话请前往开发者工作台</footer>
		</main>
	);
}
const root = document.getElementById("root");
if (root)
	createRoot(root).render(
		<ConfigProvider theme={{ token: { colorPrimary: "#166454" } }}>
			<QueryClientProvider client={client}>
				{location.pathname.replace(/\/$/, "") === "/dev" ? (
					<Playground />
				) : (
					<App />
				)}
			</QueryClientProvider>
		</ConfigProvider>,
	);
