import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { Refusal, request, type Params, type Operation } from "./api";
import type { Results } from "./contract.generated";
import { label, timeText } from "./labels";

export const Navigation = createContext({ go: (_: Params) => {}, route: {} as Params, guard: { current: false } });
export const useNav = () => useContext(Navigation);
export function useDraftGuard(dirty: boolean) {
  const { guard } = useNav();
  useEffect(() => {
    guard.current = dirty;
    const stop = (e: BeforeUnloadEvent) => {
      if (dirty) {
        e.preventDefault();
        e.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", stop);
    return () => {
      guard.current = false;
      window.removeEventListener("beforeunload", stop);
    };
  }, [guard, dirty]);
}
export function Facts({ value, field = "" }: { value: unknown; field?: string }) {
  if (value == null) return <span>未提供</span>;
  if (Array.isArray(value))
    return value.length ? (
      <ol>
        {value.map((v, i) => (
          <li key={i}>
            <Facts value={v} field={field} />
          </li>
        ))}
      </ol>
    ) : (
      <span>无</span>
    );
  if (typeof value === "object")
    return (
      <dl>
        {Object.entries(value).map(([k, v]) => (
          <div key={k}>
            <dt>{label(k)}</dt>
            <dd>
              <Facts value={v} field={k} />
            </dd>
          </div>
        ))}
      </dl>
    );
  const enumFields = [
    "status",
    "kind",
    "side",
    "operation",
    "method",
    "confirmation",
    "mode",
    "direction",
    "combine",
    "allocation",
    "reconciliation",
    "send_state",
    "acceptance",
    "termination",
    "cancel_state",
    "fact",
    "state",
    "adjustment",
    "period",
    "operator",
  ];
  const text =
    typeof value === "boolean"
      ? value
        ? "是"
        : "否"
      : typeof value === "string" &&
          [
            "received_at",
            "started_at",
            "ended_at",
            "deadline",
            "source_time",
            "observed_at",
            "checked_at",
            "refreshed_at",
          ].includes(field)
        ? timeText(value)
        : field === "termination" && value === "open"
          ? "未终结"
          : field === "state" && value === "open"
            ? "开市"
            : enumFields.includes(field)
              ? label(String(value))
              : String(value);
  return <span>{text}</span>;
}
export function Failure({ error }: { error: unknown }) {
  return (
    <div role="alert">
      {error instanceof Refusal ? (
        <>
          <b>请求被拒绝 · HTTP {error.status}</b>
          <Facts value={Object.fromEntries(Object.entries(error.problem).filter(([, v]) => v != null))} />
        </>
      ) : error instanceof Error ? (
        error.message
      ) : (
        "读取失败，请重试。"
      )}
    </div>
  );
}
export function Action({
  children,
  run,
  disabled = false,
  warn,
  identity = "",
  onError,
}: {
  children: ReactNode;
  run: (key: string) => Promise<unknown>;
  disabled?: boolean;
  warn?: string;
  identity?: string;
  onError?: (error: unknown) => void;
}) {
  const [busy, setBusy] = useState(false),
    [error, setError] = useState<unknown>(),
    [ok, setOk] = useState(false);
  const pending = useRef(false),
    retry = useRef<{ identity: string; key: string } | null>(null);
  async function act() {
    if (pending.current || (warn && !window.confirm(warn))) return;
    const key = retry.current?.identity === identity ? retry.current.key : crypto.randomUUID();
    pending.current = true;
    setBusy(true);
    setError(undefined);
    setOk(false);
    try {
      await run(key);
      retry.current = null;
      setOk(true);
    } catch (e) {
      retry.current = e instanceof Refusal && e.status < 500 ? null : { identity, key };
      setError(e);
      onError?.(e);
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }
  return (
    <span className="command">
      <button disabled={disabled || busy} onClick={act}>
        {children}
      </button>
      {busy && <small role="status">处理中…</small>}
      {ok && <small role="status">已完成</small>}
      {error != null && <Failure error={error} />}
    </span>
  );
}
function useRead<K extends Operation>(op: K, ids: Params, query: Params, version: number) {
  const token = JSON.stringify([op, ids, query, version]);
  const [state, set] = useState<{ token: string; data?: Results[K]; error?: unknown }>();
  useEffect(() => {
    let live = true;
    request(op, ids, undefined, query).then(
      (data) => live && set({ token, data }),
      (error) => live && set({ token, error }),
    );
    return () => {
      live = false;
    };
  }, [token]);
  return state?.token === token ? state : undefined;
}
export function Resource<K extends Operation>({
  op,
  ids = {},
  query = {},
  version = 0,
  children,
}: {
  op: K;
  ids?: Params;
  query?: Params;
  version?: number;
  children: (value: Results[K]) => ReactNode;
}) {
  const [retry, setRetry] = useState(0);
  const state = useRead(op, ids, query, version + retry);
  if (!state) return <p role="status">读取中…</p>;
  if (state.error || state.data === undefined)
    return (
      <>
        <Failure error={state.error} />
        <button onClick={() => setRetry((n) => n + 1)}>重试读取</button>
      </>
    );
  return children(state.data);
}
type PageShape = { items: unknown[]; total: number; refreshed_at: string };
type Paged = { [K in Operation]: Results[K] extends PageShape ? K : never }[Operation];
export function List<K extends Paged>({
  op,
  title,
  ids = {},
  query = {},
  version = 0,
  children,
}: {
  op: K;
  title: string;
  ids?: Params;
  query?: Params;
  version?: number;
  children: (items: Results[K]["items"]) => ReactNode;
}) {
  const scope = JSON.stringify([op, ids, query]);
  const [cursor, setCursor] = useState({ scope, offset: 0 }),
    [refresh, setRefresh] = useState(0);
  const offset = cursor.scope === scope ? cursor.offset : 0,
    limit = 50;
  return (
    <section aria-label={title}>
      <h3>{title}</h3>
      <Resource
        op={op}
        ids={ids}
        query={{ ...query, offset: String(offset), limit: String(limit) }}
        version={version + refresh}
      >
        {(page) => (
          <>
            <div className="paging">
              <span>
                共 {page.total} 项 ·{" "}
                {page.items.length ? `${offset + 1}–${offset + page.items.length}` : "本页无记录"} ·{" "}
                {timeText(page.refreshed_at)}
              </span>
              <button disabled={!offset} onClick={() => setCursor({ scope, offset: Math.max(0, offset - limit) })}>
                上一页
              </button>
              <button
                disabled={offset + limit >= page.total}
                onClick={() => setCursor({ scope, offset: offset + limit })}
              >
                下一页
              </button>
              <button onClick={() => setRefresh((n) => n + 1)}>刷新</button>
            </div>
            {children(page.items)}
          </>
        )}
      </Resource>
    </section>
  );
}
export function Rows({ items }: { items: unknown[] }) {
  return (
    <>
      {items.map((row, i) => (
        <article key={i}>
          <Facts value={row} />
        </article>
      ))}
    </>
  );
}
export function Jump({ to, children }: { to: Params; children: ReactNode }) {
  const { go } = useNav();
  return (
    <a
      href={"?" + new URLSearchParams(to)}
      onClick={(e) => {
        if (!e.ctrlKey && !e.metaKey) {
          e.preventDefault();
          go(to);
        }
      }}
    >
      {children}
    </a>
  );
}
