/**
 * 工作台 HTTP 客户端：直接消费 OpenAPI 生成的 paths / operations 合同，
 * 在编译期校验路径、方法、路径参数、查询参数（含数组序列化）、请求体、响应类型以及
 * Idempotency-Key 必传约束；金额与价格 Decimal 字段保持十进制字符串，错误统一抛出 ApiError(Problem)。
 */
import type { components, operations, paths } from "./schema";

type ProblemSchema = components["schemas"]["Problem-Output"];
export type PlanCancellationConflict = components["schemas"]["PlanCancellationConflict"];

/** 序列化合同列出全部定位字段；客户端构造的 Problem 只保证 code 与 message。 */
export type Problem = Pick<ProblemSchema, "code" | "message"> & Partial<Omit<ProblemSchema, "code" | "message">>;

/** 判定 409 冲突响应是否为带原单进度的计划取消冲突。 */
export function isPlanCancellationConflict(problem: Problem | undefined): problem is PlanCancellationConflict {
  return Boolean(problem && "order" in problem && (problem as { order?: unknown }).order !== undefined);
}

/** 工作台 HTTP 根路径；SSE 事件流使用同一前缀下的 /events。 */
export const API_BASE = "/api/workbench";

export class ApiError extends Error {
  readonly status: number;
  readonly problem: Problem;

  constructor(status: number, problem: Problem | PlanCancellationConflict) {
    super(problem.message);
    this.status = status;
    this.problem = problem;
  }
}

function isProblem(value: unknown): value is Problem {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as { code?: unknown }).code === "string" &&
    typeof (value as { message?: unknown }).message === "string"
  );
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

type QueryPrimitive = string | number | boolean | undefined | null;
export type Query = Record<string, QueryPrimitive | readonly QueryPrimitive[]>;

function appendQuery(params: URLSearchParams, key: string, value: QueryPrimitive | readonly QueryPrimitive[]): void {
  if (Array.isArray(value)) {
    for (const item of value) {
      if (item !== undefined && item !== null && item !== "") params.append(key, String(item));
    }
    return;
  }
  if (value !== undefined && value !== null && value !== "") params.set(key, String(value));
}

function buildUrl(fullPath: string, query?: Query): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) {
    appendQuery(params, key, value);
  }
  const qs = params.toString();
  return `${fullPath}${qs ? `?${qs}` : ""}`;
}

function url(path: string, query?: Query): string {
  const normalized = path.startsWith(API_BASE) ? path : `${API_BASE}${path}`;
  return buildUrl(normalized, query);
}

function fillPathParams(template: string, params?: Record<string, string | number>): string {
  if (!params) return template;
  return template.replace(/\{([^}]+)\}/g, (_match, key: string) => encodeURIComponent(String(params[key] ?? "")));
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

type WriteMethod = "POST" | "PUT" | "PATCH" | "DELETE";

/**
 * 发送不带命令身份的写请求；后端直接写入或按资源标识去重。
 * 网络中断时抛出 read_failed，调用方按需核对或重试。
 */
export function write<T>(method: WriteMethod, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  return send<T>(method, path, null, body, undefined, signal);
}

/**
 * 发送带请求身份的命令。key 由调用方为“一次用户意图”生成并在重试时复用，后端按命令收据去重。
 * 网络中断时结果未知，抛出 commit_unknown，调用方应按原身份重试而非换键重发。
 */
export function command<T>(method: WriteMethod, path: string, key: string, body?: unknown): Promise<T> {
  return send<T>(method, path, key, body);
}

async function send<T>(
  method: WriteMethod,
  path: string,
  key: string | null,
  body?: unknown,
  query?: Query,
  signal?: AbortSignal,
): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (key !== null) headers["Idempotency-Key"] = key;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response: Response;
  try {
    response = await fetch(url(path, query), {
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

type UpperMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
type PathsForMethod<M extends UpperMethod> = {
  [P in keyof paths]: paths[P][Lowercase<M>] extends never | undefined ? never : P;
}[keyof paths];

type OperationOf<P extends keyof paths, M extends UpperMethod> = Exclude<
  paths[P][Lowercase<M>],
  undefined | never
>;
type PathParamsOf<Op> = Op extends { parameters: { path: infer P } }
  ? [NonNullable<P>] extends [never]
    ? never
    : NonNullable<P>
  : never;
type QueryParamsOf<Op> = Op extends { parameters: { query?: infer Q } }
  ? [NonNullable<Q>] extends [never]
    ? never
    : NonNullable<Q>
  : never;
type BodyOf<Op> = Op extends { requestBody: { content: { "application/json": infer B } } }
  ? B
  : Op extends { requestBody?: infer RB }
    ? [NonNullable<RB>] extends [never]
      ? never
      : NonNullable<RB> extends { content: { "application/json": infer B } }
        ? B | undefined
        : never
    : never;
type RequiresKey<Op> = Op extends { parameters: { header: { "Idempotency-Key": string } } } ? true : false;
type SuccessResponseOf<Op> = Op extends { responses: { 200: { content: { "application/json": infer R } } } }
  ? R
  : Op extends { responses: { 204: unknown } }
    ? void
    : unknown;

type CallOptions<Op> = ([PathParamsOf<Op>] extends [never] ? { path?: never } : { path: PathParamsOf<Op> }) &
  ([QueryParamsOf<Op>] extends [never] ? { query?: never } : { query?: QueryParamsOf<Op> }) &
  ([BodyOf<Op>] extends [never] ? { body?: never } : undefined extends BodyOf<Op> ? { body?: BodyOf<Op> } : { body: BodyOf<Op> }) &
  (RequiresKey<Op> extends true ? { key: string } : { key?: never }) & {
    signal?: AbortSignal;
  };

/** 从指定 operationId 直接提取 OpenAPI 查询参数类型，消除前端手写联合类型重复。 */
export type OperationQuery<OpId extends keyof operations> = NonNullable<
  operations[OpId]["parameters"]["query"]
>;

/**
 * 基于 OpenAPI paths/operations 的零依赖类型化请求适配器：
 * 编译期强制核对路径、HTTP 方法、路径参数、查询参数、请求体与 Idempotency-Key 要求。
 */
export function openapiCall<M extends UpperMethod, P extends PathsForMethod<M>>(
  method: M,
  path: P,
  ...[options]: {} extends CallOptions<OperationOf<P, M>>
    ? [options?: CallOptions<OperationOf<P, M>>]
    : [options: CallOptions<OperationOf<P, M>>]
): Promise<SuccessResponseOf<OperationOf<P, M>>> {
  const opts = (options ?? {}) as {
    path?: Record<string, string | number>;
    query?: Query;
    body?: unknown;
    key?: string;
    signal?: AbortSignal;
  };
  const resolvedPath = fillPathParams(String(path), opts.path);
  if (method === "GET") {
    return get<SuccessResponseOf<OperationOf<P, M>>>(resolvedPath, opts.query, opts.signal);
  }
  return send<SuccessResponseOf<OperationOf<P, M>>>(
    method as WriteMethod,
    resolvedPath,
    opts.key ?? null,
    opts.body,
    opts.query,
    opts.signal,
  );
}
