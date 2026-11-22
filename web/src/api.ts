import { operations, type Bodies, type Problem, type Results } from "./contract.generated";

export type Operation = keyof Results;
export type Params = Record<string, string>;
export class Refusal extends Error {
  constructor(
    readonly status: number,
    readonly problem: Problem,
  ) {
    super(problem.message);
  }
}

export async function request<K extends Operation>(
  operation: K,
  ids: Params = {},
  body?: Bodies[K],
  query: Params = {},
  key?: string,
): Promise<Results[K]> {
  const [method, template] = operations[operation];
  const path = template.replace(/\{(\w+)\}/g, (_, id: string) => {
    if (!ids[id]) throw Error("缺少资源身份，无法请求。");
    return encodeURIComponent(ids[id]);
  });
  const search = new URLSearchParams(Object.entries(query).filter(([, v]) => v !== "")).toString();
  const headers = new Headers({ Accept: "application/json" });
  if (method !== "GET") headers.set("Idempotency-Key", key ?? crypto.randomUUID());
  if (body !== undefined) headers.set("Content-Type", "application/json");
  const response = await fetch(path + (search ? "?" + search : ""), {
    method,
    headers,
    body: JSON.stringify(body),
    cache: "no-store",
  });
  if (!response.ok) {
    const problem = await response.json().catch(() => null);
    if (operation === "set_credential" || operation === "configure_connection")
      throw Error(`连接设置未保存（HTTP ${response.status}）。请核对输入。`);
    if (problem?.message && problem?.code) throw new Refusal(response.status, problem);
    throw Error(`请求失败（HTTP ${response.status}）。请检查本机服务。`);
  }
  return await response.json();
}
