/**
 * 一次用户意图对应一个命令身份：首次执行生成键；结果未知（网络中断、commit_unknown、5xx）时重试复用同一键，
 * 成功或被后端明确拒绝（4xx，未落库）后换新键，避免修改输入后用旧键提交不同请求体。
 */
import { useCallback, useRef, useState } from "react";

import { ApiError, newCommandKey } from "@/api/client";

export interface Command<A extends unknown[], T> {
  run: (...args: A) => Promise<T | undefined>;
  pending: boolean;
  error: ApiError | undefined;
  /** 上次失败结果未知，下次执行沿用原身份。 */
  uncertain: boolean;
  reset: () => void;
}

/** 是否可能已落库：未收到回应、后端声明结果未知或服务端错误。 */
export function isUncertain(error: ApiError): boolean {
  return error.status === 0 || error.status >= 500 || error.problem.code === "commit_unknown";
}

export function useCommand<A extends unknown[], T>(
  action: (key: string, ...args: A) => Promise<T>,
): Command<A, T> {
  const key = useRef<string | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<ApiError>();

  const run = useCallback(
    async (...args: A) => {
      key.current ??= newCommandKey();
      setPending(true);
      setError(undefined);
      try {
        const result = await action(key.current, ...args);
        key.current = null;
        return result;
      } catch (e) {
        const err = e instanceof ApiError ? e : new ApiError(0, { code: "commit_unknown", message: "结果未知" });
        if (!isUncertain(err)) key.current = null;
        setError(err);
        return undefined;
      } finally {
        setPending(false);
      }
    },
    [action],
  );

  const reset = useCallback(() => {
    key.current = null;
    setError(undefined);
  }, []);

  return { run, pending, error, uncertain: !!error && isUncertain(error), reset };
}
