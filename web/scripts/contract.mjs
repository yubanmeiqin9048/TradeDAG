// 从标准输入读取 python -m management.workbench_api 的输出，不启动服务。
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
const doc = JSON.parse(readFileSync(0, "utf8"));
const file = fileURLToPath(new URL("../src/contract.generated.ts", import.meta.url));
const name = (s) => s.replace(/-/g, "_");
const ref = (s) => s.$ref.split("/").pop();
function type(s) {
  if (s.$ref) return name(ref(s));
  if (s.const !== undefined) return JSON.stringify(s.const);
  if (s.enum) return s.enum.map((v) => JSON.stringify(v)).join(" | ");
  if (s.anyOf) return s.anyOf.map(type).join(" | ");
  if (s.type === "array") return `Array<${type(s.items)}>`;
  if (s.properties)
    return (
      "{ " +
      Object.entries(s.properties)
        .map(([k, v]) => `${k}${s.required?.includes(k) ? "" : "?"}: ${type(v)}`)
        .join("; ") +
      " }"
    );
  if (s.additionalProperties) return `Record<string, ${type(s.additionalProperties)}>`;
  return s.type === "integer" ? "number" : s.type;
}
const schemas = doc.components.schemas;
const lines = ["// 由 web/scripts/contract.mjs 生成；请修改共享合同而不是手工改动。"];
for (const [key, s] of Object.entries(schemas)) lines.push(`export type ${name(key)} = ${type(s)};`);
const ops = [],
  bodies = [],
  results = [];
for (const [path, methods] of Object.entries(doc.paths))
  for (const [method, op] of Object.entries(methods)) {
    const id = op.operationId;
    ops.push(`  ${id}: [${JSON.stringify(method.toUpperCase())}, ${JSON.stringify(path)}],`);
    bodies.push(
      `  ${id}: ${op.requestBody ? type(op.requestBody.content["application/json"].schema) : "undefined"};`,
    );
    results.push(`  ${id}: ${type(op.responses["200"].content["application/json"].schema)};`);
  }
lines.push(
  "export const operations = {",
  ...ops,
  "} as const;",
  "export type Bodies = {",
  ...bodies,
  "};",
  "export type Results = {",
  ...results,
  "};",
);
// 仅将可编辑表单所需的约束编入静态资源；响应模型只生成类型。
const editable = {};
function include(key) {
  if (editable[key]) return;
  editable[key] = schemas[key];
  JSON.stringify(schemas[key], (k, v) => {
    if (k === "$ref") include(v.split("/").pop());
    return v;
  });
}
for (const methods of Object.values(doc.paths))
  for (const op of Object.values(methods))
    if (op.requestBody) include(ref(op.requestBody.content["application/json"].schema));
lines.push(
  "export const formSchemas = " +
    JSON.stringify(editable, (k, v) => (["title", "description"].includes(k) ? undefined : v), 2) +
    ";",
);
const output = lines.join("\n") + "\n";
if (process.argv.includes("--check")) {
  if (readFileSync(file, "utf8").replaceAll("\r\n", "\n") !== output)
    throw Error("前端类型、表单或操作与管理合同不一致，请重新生成。");
} else writeFileSync(file, output);
