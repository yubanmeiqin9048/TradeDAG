/**
 * 写请求的执行状态。useAction 用于非交易写请求，不带命令身份；
 * useCommand 用于交易命令：一次用户意图对应一个命令身份，首次执行生成键；结果未知（网络中断、commit_unknown、5xx）时
 * 重试复用同一键，成功或被后端明确拒绝（4xx，未落库）后换新键，避免修改输入后用旧键提交不同请求体。
 */
import { useCallback, useRef, useState } from "react";

import { ApiError, newCommandKey } from "@/api/client";

export interface Command<A extends unknown[], T> {
  run: (...args: A) => Promise<T | undefined>;
  pending: boolean;
  error: ApiError | undefined;
  /** 上次失败结果未知：交易命令下次执行沿用原身份，非交易写请求应先重新读取核对。 */
  uncertain: boolean;
  reset: () => void;
}

/** 是否可能已落库：未收到回应、后端声明结果未知或服务端错误。 */
export function isUncertain(error: ApiError): boolean {
  return error.status === 0 || error.status >= 500 || error.problem.code === "commit_unknown";
}

function toApiError(e: unknown): ApiError {
  return e instanceof ApiError ? e : new ApiError(0, { code: "commit_unknown", message: "结果未知" });
}

/** 执行非交易写请求，记录进行中与失败状态；失败时 run 返回 undefined。 */
export function useAction<A extends unknown[], T>(action: (...args: A) => Promise<T>): Command<A, T> {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<ApiError>();

  const run = useCallback(
    async (...args: A) => {
      setPending(true);
      setError(undefined);
      try {
        return await action(...args);
      } catch (e) {
        setError(toApiError(e));
        return undefined;
      } finally {
        setPending(false);
      }
    },
    [action],
  );

  const reset = useCallback(() => setError(undefined), []);

  return { run, pending, error, uncertain: !!error && isUncertain(error), reset };
}

/** 执行交易命令，按上述规则管理 Idempotency-Key。 */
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

  const command = useAction(keyed);
  const resetAction = command.reset;
  const reset = useCallback(() => {
    key.current = null;
    resetAction();
  }, [resetAction]);

  return { ...command, reset };
}
