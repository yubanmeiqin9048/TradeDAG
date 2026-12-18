import { availableParallelism } from "node:os";
import path from "node:path";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const backend = process.env.WORKBENCH_API ?? "http://127.0.0.1:8765";

const isVitest = Boolean(process.env.VITEST);

export default defineConfig({
  // Vitest 已关闭 css 解析，测试期间跳过 tailwindcss 插件以降低收集与转换开销。
  plugins: isVitest ? [react()] : [react(), tailwindcss()],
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
          if (id.includes("/src/pages/workflows") || id.includes("\\src\\pages\\workflows") || id.includes("graph-editor")) {
            return "workflows";
          }
          if (id.includes("/src/pages/formulas") || id.includes("\\src\\pages\\formulas")) {
            return "formulas";
          }
          if (id.includes("/src/pages/units") || id.includes("\\src\\pages\\units")) {
            return "units";
          }
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: backend,
        changeOrigin: true,
        configure(proxy) {
          // 后端只接受同源写操作；开发代理改写 Origin 为后端地址。
          proxy.on("proxyReq", (request) => {
            request.setHeader("origin", backend);
          });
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
