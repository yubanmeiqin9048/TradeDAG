import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: { outDir: "../backend/trading/static", emptyOutDir: true },
  server: { host: "127.0.0.1", proxy: { "/api": "http://127.0.0.1:8765" } },
  test: { environment: "jsdom", environmentOptions: { jsdom: { url: "http://127.0.0.1:8765" } }, setupFiles: ["./src/test-setup.ts"] },
});
