import { execFileSync } from "node:child_process";
import { expect, it } from "vitest";
import { operations } from "./contract.generated";
import { python, root } from "./test-contract";
it("57 个公开路径与 68 个操作、请求/响应类型及可编辑模型均来自当前 P01 合同", () => {
  const input = python(["-m", "management.workbench_api"]);
  const doc = JSON.parse(input);
  expect(Object.keys(doc.paths)).toHaveLength(57);
  expect(Object.keys(operations)).toHaveLength(68);
  execFileSync(process.execPath, ["web/scripts/contract.mjs", "--check"], { cwd: root, input });
});
