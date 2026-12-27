import { spawnSync } from "node:child_process";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { availableParallelism } from "node:os";
import path from "node:path";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

import { themeBootstrapScript } from "./src/shared/lib/theme";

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

function loadFieldCatalogForVitest(): Record<string, string> {
  if (!vitestDisablesCssProcessing) return {};
  const root = path.resolve(__dirname, "..");
  const venvPython = path.join(root, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
  const python = process.env.WORKBENCH_PYTHON ?? (existsSync(venvPython) ? venvPython : process.platform === "win32" ? "python" : "python3");
  const result = spawnSync(
    python,
    ["-c", "import json; from tradedag.http.openapi import field_catalog_contract; print(json.dumps(field_catalog_contract(), ensure_ascii=False))"],
    { cwd: root, encoding: "utf8", env: { ...process.env, PYTHONUTF8: "1" }, maxBuffer: 10 * 1024 * 1024 },
  );
  if (result.error) throw result.error;
  if (result.status !== 0) {
    throw new Error(`加载后端字段目录失败（${python}）:\n${result.stderr}`);
  }
  JSON.parse(result.stdout);
  return { __TRADEDAG_FIELD_CATALOG__: result.stdout.trim() };
}

syncGeneratedThemeBootstrap();

const cpuWorkers = Math.max(1, Math.floor(availableParallelism() / 2));
const memoryWorkers = Math.max(2, Math.floor(process.availableMemory() / (1024 ** 3)));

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
            if (id.includes("@xyflow")) return "xyflow";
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
    maxWorkers: Math.min(cpuWorkers, memoryWorkers),
    environment: "jsdom",
    globals: true,
    setupFiles: "./src/test/setup.ts",
    css: false,
    restoreMocks: true,
    env: loadFieldCatalogForVitest(),
  },
});
