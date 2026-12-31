import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
export default defineConfig({
	plugins: [react()],
	server: { host: "127.0.0.1", proxy: { "/api": "http://127.0.0.1:8000" } },
	build: {
		outDir: "../backend/src/booklint/static",
		emptyOutDir: true,
		rolldownOptions: {
			output: {
				codeSplitting: {
					groups: [
						{
							name: "react",
							priority: 2,
							test: /node_modules[\\/](react|react-dom|scheduler)[\\/]/,
						},
						{
							name: "controls",
							test: /node_modules[\\/](@rc-component[\\/]|rc-)/,
							priority: 1,
						},
						{ name: "antd", test: /node_modules[\\/]antd[\\/]/ },
					],
				},
			},
		},
	},
});
