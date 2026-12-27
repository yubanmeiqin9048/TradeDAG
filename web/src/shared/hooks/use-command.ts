/**
 * 写请求的执行状态。useAction 用于不带命令身份的写请求，只记录进行中与失败状态；
 * useCommand 用于带 Idempotency-Key 的命令：一次用户意图对应一个命令身份，首次执行生成键；结果未知（网络中断、commit_unknown、5xx）时
 * 重试复用同一键，成功或被后端明确拒绝（4xx，未落库）后换新键，避免修改输入后用旧键提交不同请求体。
 */
import { useCallback, useRef, useState } from "react";

import { ApiError, newCommandKey } from "@/shared/api/client";

export interface Action<A extends unknown[], T> {
  run: (...args: A) => Promise<T | undefined>;
  pending: boolean;
  error: ApiError | undefined;
  reset: () => void;
}

export interface Command<A extends unknown[], T> extends Action<A, T> {
  /** 上次失败结果未知：下次执行沿用原请求身份。 */
  uncertain: boolean;
}

/** 是否可能已落库：未收到回应、后端声明结果未知或服务端错误。 */
export function isUncertain(error: ApiError): boolean {
  return error.status === 0 || error.status >= 500 || error.problem.code === "commit_unknown";
}

function toApiError(e: unknown): ApiError {
  return e instanceof ApiError ? e : new ApiError(0, { code: "read_failed", message: "请求未完成" });
}

/** 执行不带命令身份的写请求，记录进行中与失败状态；失败时 run 返回 undefined。 */
export function useAction<A extends unknown[], T>(
  action: (...args: A) => Promise<T>,
  onUncertain?: () => void,
): Action<A, T> {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<ApiError>();

  const run = useCallback(
    async (...args: A) => {
      setPending(true);
      setError(undefined);
      try {
        return await action(...args);
      } catch (e) {
        const error = toApiError(e);
        setError(error);
        if (isUncertain(error)) onUncertain?.();
        return undefined;
      } finally {
        setPending(false);
      }
    },
    [action, onUncertain],
  );

  const reset = useCallback(() => setError(undefined), []);

  return { run, pending, error, reset };
}

/** 执行带 Idempotency-Key 的命令，按上述规则管理请求身份。 */
export function useCommand<A extends unknown[], T>(
  action: (key: string, ...args: A) => Promise<T>,
): Command<A, T> {
  const key = useRef<string | null>(null);

  const keyed = useCallback(
    async (...args: A) => {
      key.current ??= newCommandKey();
      try {
        const result = await action(key.current, ...args);
        key.current = null;
        return result;
      } catch (e) {
        if (!isUncertain(toApiError(e))) key.current = null;
        throw e;
      }
    },
    [action],
  );

  const state = useAction(keyed);
  const resetAction = state.reset;
  const reset = useCallback(() => {
    key.current = null;
    resetAction();
  }, [resetAction]);

  return { ...state, uncertain: !!state.error && isUncertain(state.error), reset };
}
