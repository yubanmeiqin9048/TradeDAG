import { useCallback, useEffect, useRef, useState } from "react";

export type AsyncState<T> = {
  status: "loading" | "ready" | "error";
  data?: T;
  error?: unknown;
  refreshing: boolean;
};

export type AsyncResult<T> = AsyncState<T> & { reload: () => void };

/**
 * 读取一个 API 资源；重载时保留旧数据并标记 refreshing，避免面板闪回骨架。
 */
export function useAsync<T>(load: (signal: AbortSignal) => Promise<T>, deps: readonly unknown[]): AsyncResult<T> {
  const loadRef = useRef(load);
  loadRef.current = load;
  const [version, setVersion] = useState(0);
  const [state, setState] = useState<AsyncState<T>>({ status: "loading", refreshing: false });

  useEffect(() => {
    const controller = new AbortController();
    let alive = true;
    setState((previous) =>
      previous.data === undefined
        ? { status: "loading", refreshing: false }
        : { status: "ready", data: previous.data, refreshing: true, error: undefined },
    );
    loadRef
      .current(controller.signal)
      .then((data) => {
        if (alive) setState({ status: "ready", data, refreshing: false });
      })
      .catch((error: unknown) => {
        if (!alive || controller.signal.aborted) return;
        setState((previous) =>
          previous.data === undefined
            ? { status: "error", error, refreshing: false }
            : { status: "ready", data: previous.data, error, refreshing: false },
        );
      });
    return () => {
      alive = false;
      controller.abort();
    };
    // 依赖由调用方显式给出；load 通过 ref 读取，避免内联函数触发重复请求。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, version]);

  const reload = useCallback(() => setVersion((value) => value + 1), []);
  return { ...state, reload };
}

export function useNow(intervalMs = 1000): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), intervalMs);
    return () => window.clearInterval(timer);
  }, [intervalMs]);
  return now;
}

export function useDebouncedValue<T>(value: T, delayMs = 250): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delayMs);
    return () => window.clearTimeout(timer);
  }, [value, delayMs]);
  return debounced;
}

export type CommandResult<T> = { ok: true; value: T } | { ok: false; error: unknown };

/**
 * 执行一次写命令；错误留在本地状态，不自动重试，也不吞掉未知提交的语义。
 */
export function useCommand() {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const run = useCallback(async <T,>(action: () => Promise<T>): Promise<CommandResult<T>> => {
    setPending(true);
    setError(null);
    try {
      const value = await action();
      if (mounted.current) setPending(false);
      return { ok: true, value };
    } catch (caught) {
      if (mounted.current) {
        setError(caught);
        setPending(false);
      }
      return { ok: false, error: caught };
    }
  }, []);

  const clear = useCallback(() => setError(null), []);
  return { pending, error, run, clear };
}
