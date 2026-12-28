import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ConfigProvider } from "antd";
import { lazy, Suspense } from "react";
import { createRoot } from "react-dom/client";
import "./style.css";
import { Product } from "./Product";

const client = new QueryClient();
const dev = location.pathname.replace(/\/$/, "") === "/dev";
const Playground = lazy(() =>
	import("./Playground").then((m) => ({ default: m.Playground })),
);
const root = document.getElementById("root");
if (root)
	createRoot(root).render(
		<ConfigProvider
			theme={{
				token: { colorPrimary: dev ? "#166454" : "#171717", borderRadius: 8 },
			}}
		>
			<QueryClientProvider client={client}>
				{dev ? (
					<Suspense fallback="正在加载…">
						<Playground />
					</Suspense>
				) : (
					<Product />
				)}
			</QueryClientProvider>
		</ConfigProvider>,
	);
