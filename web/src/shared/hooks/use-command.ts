import { useCallback, useRef, useState } from "react";

import { ApiError, newCommandKey } from "@/shared/api/client";

export interface Action<A extends unknown[], T> {
  run: (...args: A) => Promise<T | undefined>;
  pending: boolean;
  error: ApiError | undefined;
  reset: () => void;
}

export interface Command<A extends unknown[], T> extends Action<A, T> {
  uncertain: boolean;
}

export function isUncertain(error: ApiError): boolean {
  return error.status === 0 || error.status >= 500 || error.problem.code === "commit_unknown";
}

function toApiError(e: unknown): ApiError {
  return e instanceof ApiError ? e : new ApiError(0, { code: "read_failed", message: "请求未完成" });
}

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
