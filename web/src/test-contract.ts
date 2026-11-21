import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, resolve } from "node:path";

export const root = resolve(process.cwd(), "..");
function interpreter() {
  if (process.env.WORKBENCH_PYTHON) return process.env.WORKBENCH_PYTHON;
  const bin = process.platform === "win32" ? "Scripts/python.exe" : "bin/python";
  const local = resolve(root, ".venv", bin);
  if (existsSync(local)) return local;
  if (existsSync(resolve(root, ".git"))) {
    const git = execFileSync("git", ["rev-parse", "--git-common-dir"], { cwd: root, encoding: "utf8" }).trim();
    const shared = resolve(root, dirname(git), ".venv", bin);
    if (existsSync(shared)) return shared;
  }
  return "python";
}
export function python(args: string[], input = "") {
  return execFileSync(interpreter(), args, {
    cwd: root,
    input,
    encoding: "utf8",
    env: { ...process.env, PYTHONIOENCODING: "utf-8" },
    maxBuffer: 8 * 1024 * 1024,
  });
}
// 使用发布方的模型检查交互替身的真实请求与响应，不从前端类型推导期望。
export function verifyExchanges(rows: unknown[]) {
  if (!rows.length) return;
  python(
    [
      "-c",
      `import json,re,sys
from pydantic import TypeAdapter
from management.workbench_api import OPERATIONS, Problem
for row in json.load(sys.stdin):
 method,path,status=row['method'].lower(),row['path'],row['status']
 matches=[op for op in OPERATIONS if op.method==method and re.fullmatch(re.sub(r'{\\w+}',r'[^/]+',op.path),path)]
 op=min(matches,key=lambda op:op.path.count('{'))
 try:
  assert set(row['query']) <= set(op.filters) | ({'limit','offset'} if op.paged else set())
  assert ('body' in row)==(op.body is not None)
  if op.body: TypeAdapter(op.body).validate_json(json.dumps(row['body']))
  assert status in (200,404,409,422,503)
  TypeAdapter(op.response if status==200 else Problem).validate_json(json.dumps(row['response']))
 except Exception as e: raise RuntimeError(f'{op.name}: 替身与合同不一致') from e`,
    ],
    JSON.stringify(rows),
  );
}
