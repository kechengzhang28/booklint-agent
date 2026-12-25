import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
export default defineConfig({
	plugins: [react()],
	server: { host: "127.0.0.1", proxy: { "/api": "http://127.0.0.1:8000" } },
	build: { outDir: "../backend/src/booklint/static", emptyOutDir: true },
});
