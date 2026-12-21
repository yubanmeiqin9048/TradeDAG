/** 从真实 Python 路由导出 OpenAPI 与字段目录合同，再生成前端类型；不启动工作台。 */
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const web = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const root = path.dirname(web);
const python = process.env.WORKBENCH_PYTHON ?? path.join(root, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
if (!existsSync(python)) throw new Error("请先创建项目虚拟环境，或通过 WORKBENCH_PYTHON 指定 Python。");
const openapiPath = path.join(web, "openapi.json");
const catalogPath = path.join(web, "src", "api", "field-catalog.json");
const result = spawnSync(python, ["-m", "api.application", "--output", openapiPath, "--catalog", catalogPath], {
  cwd: root, encoding: "utf8", env: { ...process.env, PYTHONUTF8: "1" }, maxBuffer: 10 * 1024 * 1024,
});
if (result.error) throw result.error;
if (result.status !== 0) {
  process.stderr.write(result.stderr);
  process.exit(result.status ?? 1);
}
const generated = spawnSync(process.execPath, [path.join(web, "node_modules/openapi-typescript/bin/cli.js"), "openapi.json", "-o", "src/api/schema.ts"], {
  cwd: web, stdio: "inherit",
});
if (generated.error) throw generated.error;
process.exit(generated.status ?? 1);
