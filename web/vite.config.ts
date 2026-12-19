import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { availableParallelism } from "node:os";
import path from "node:path";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

import { themeBootstrapScript } from "./src/lib/theme";

const backendOrigin = process.env.WORKBENCH_API ?? "http://127.0.0.1:8765";
const vitestDisablesCssProcessing = Boolean(process.env.VITEST);

function syncGeneratedThemeBootstrap(): void {
  const target = path.resolve(__dirname, "public/theme-init.js");
  const source = themeBootstrapScript();
  if (!existsSync(target) || readFileSync(target, "utf8") !== source) {
    writeFileSync(target, source);
  }
}

function rewriteOriginForSameOriginBackend(request: { setHeader(name: string, value: string): void }): void {
  request.setHeader("origin", backendOrigin);
}

syncGeneratedThemeBootstrap();

export default defineConfig({
  plugins: vitestDisablesCssProcessing ? [react()] : [react(), tailwindcss()],
  base: "/",
  resolve: {
    alias: { "@": path.resolve(__dirname, "src") },
  },
  build: {
    outDir: "static",
    emptyOutDir: true,
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("node_modules")) {
            if (id.includes("lucide-react")) return "icons";
            if (id.includes("@base-ui") || id.includes("@floating-ui")) return "base-ui";
            if (id.includes("react-dom") || id.includes("/react/") || id.includes("\\react\\")) return "react";
          }
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: backendOrigin,
        changeOrigin: true,
        configure(proxy) {
          proxy.on("proxyReq", rewriteOriginForSameOriginBackend);
        },
      },
    },
  },
  test: {
    minWorkers: 1,
    maxWorkers: Math.max(1, Math.floor(availableParallelism() / 2)),
    environment: "jsdom",
    globals: true,
    setupFiles: "./src/test/setup.ts",
    css: false,
    restoreMocks: true,
  },
});
