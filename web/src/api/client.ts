/**
 * 工作台 HTTP 客户端：所有写操作携带稳定的 Idempotency-Key，错误一律抛出 ApiError(Problem)。
 * 金额、价格等 Decimal 字段保持后端返回的十进制字符串，不在此转换为浮点。
 */
import type { components } from "./schema";

type ProblemSchema = components["schemas"]["PlanCancellationConflict"];

/** 序列化合同列出全部定位字段；客户端构造的 Problem 只保证 code 与 message。 */
export type Problem = Pick<ProblemSchema, "code" | "message"> & Partial<Omit<ProblemSchema, "code" | "message">>;

/** 工作台 HTTP 根路径；SSE 事件流使用同一前缀下的 /events。 */
export const API_BASE = "/api/workbench";

export class ApiError extends Error {
  readonly status: number;
  readonly problem: Problem;

  constructor(status: number, problem: Problem) {
    super(problem.message);
    this.status = status;
    this.problem = problem;
  }
}

function isProblem(value: unknown): value is Problem {
  return typeof value === "object" && value !== null && "code" in value && "message" in value;
}

async function parse<T>(response: Response): Promise<T> {
  const text = await response.text();
  let body: unknown = undefined;
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = undefined;
    }
  }
  if (!response.ok) {
    // 非 Problem 正文（如代理错误）按读取失败表达，不臆造业务原因。
    const problem: Problem = isProblem(body)
      ? body
      : { code: response.status >= 500 ? "read_failed" : "invalid", message: `请求失败（HTTP ${response.status}）` };
    throw new ApiError(response.status, problem);
  }
  return body as T;
}

type Query = Record<string, string | number | boolean | undefined | null>;

function url(path: string, query?: Query): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value !== undefined && value !== null && value !== "") params.set(key, String(value));
  }
  const qs = params.toString();
  return `${API_BASE}${path}${qs ? `?${qs}` : ""}`;
}

export async function get<T>(path: string, query?: Query, signal?: AbortSignal): Promise<T> {
  let response: Response;
  try {
    response = await fetch(url(path, query), { headers: { Accept: "application/json" }, signal });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(0, { code: "read_failed", message: "无法连接本机工作台" });
  }
  return parse<T>(response);
}

/** 生成一次命令身份；同一次用户意图重试时必须复用同一个键。 */
export function newCommandKey(): string {
  return crypto.randomUUID();
}

/**
 * 发送写命令。key 由调用方为“一次用户意图”生成并在重试时复用，避免重复提交。
 * 网络中断时结果未知，抛出 commit_unknown，调用方应按原身份重新读取而非换键重发。
 */
export async function command<T>(
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  key: string,
  body?: unknown,
): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json", "Idempotency-Key": key };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response: Response;
  try {
    response = await fetch(url(path), {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, { code: "commit_unknown", message: "请求已发出但未收到回应，请按原身份重新核对" });
  }
  return parse<T>(response);
}
