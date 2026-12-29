import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ConfigProvider } from "antd";
import { createRoot } from "react-dom/client";
import { Product } from "./Product";

const client = new QueryClient();
const root = document.getElementById("root");
if (root)
	createRoot(root).render(
		<ConfigProvider
			theme={{
				token: { colorPrimary: "#171717", borderRadius: 8 },
			}}
		>
			<QueryClientProvider client={client}>
				<Product />
			</QueryClientProvider>
		</ConfigProvider>,
	);
