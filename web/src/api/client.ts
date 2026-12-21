/**
 * 工作台 HTTP 客户端：只有需要按收据去重的命令（查询/撤单、补录证据、手动触发）携带 Idempotency-Key，
 * 其余写请求直接发送；错误一律抛出 ApiError(Problem)。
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

/** 生成一次命令身份或客户端资源 id；同一次用户意图重试时必须复用同一个键。 */
export function newCommandKey(): string {
  return crypto.randomUUID();
}

type Method = "POST" | "PUT" | "PATCH" | "DELETE";

/**
 * 发送不带命令身份的写请求；后端直接写入或按资源标识去重。
 * 网络中断时抛出 read_failed，调用方按需核对或重试。
 */
export function write<T>(method: Method, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  return send<T>(method, path, null, body, signal);
}

/**
 * 发送带请求身份的命令。key 由调用方为“一次用户意图”生成并在重试时复用，后端按命令收据去重。
 * 网络中断时结果未知，抛出 commit_unknown，调用方应按原身份重试而非换键重发。
 */
export function command<T>(method: Method, path: string, key: string, body?: unknown): Promise<T> {
  return send<T>(method, path, key, body);
}

async function send<T>(
  method: Method,
  path: string,
  key: string | null,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (key !== null) headers["Idempotency-Key"] = key;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response: Response;
  try {
    response = await fetch(url(path), {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    if (key !== null) {
      throw new ApiError(0, { code: "commit_unknown", message: "请求已发出但未收到回应，请按原身份重新核对" });
    }
    throw new ApiError(0, { code: "read_failed", message: "无法连接本机工作台，请检查后重试" });
  }
  return parse<T>(response);
}
