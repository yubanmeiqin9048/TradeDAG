import type { ReactNode } from "react";

import { markClass, statusText, trackModel, trackPosition, trackValueText } from "./format";

type IconName =
  | "activity"
  | "pool"
  | "factor"
  | "flow"
  | "holdings"
  | "orders"
  | "status"
  | "settings"
  | "refresh"
  | "arrow"
  | "alert"
  | "check"
  | "x"
  | "chevron"
  | "play"
  | "search"
  | "backup"
  | "restore"
  | "menu";

const paths: Record<IconName, ReactNode> = {
  activity: (
    <>
      <path d="M3 12h4l3-8 4 16 3-8h4" />
    </>
  ),
  pool: (
    <>
      <path d="M12 3 3 8l9 5 9-5-9-5Z" />
      <path d="m3 13 9 5 9-5" />
    </>
  ),
  factor: (
    <>
      <path d="M9 3h6" />
      <path d="M10 3v6l-5 9a2 2 0 0 0 1.7 3h10.6a2 2 0 0 0 1.7-3l-5-9V3" />
      <path d="M7.5 15h9" />
    </>
  ),
  flow: (
    <>
      <path d="M3 4h18l-7 8v6l-4 2v-8L3 4Z" />
    </>
  ),
  holdings: (
    <>
      <path d="M3 7h18v12H3z" />
      <path d="M8 7V5h8v2" />
      <path d="M3 12h18" />
    </>
  ),
  orders: (
    <>
      <path d="M6 3h12v18l-3-2-3 2-3-2-3 2V3Z" />
      <path d="M9 7h6" />
      <path d="M9 11h6" />
    </>
  ),
  status: (
    <>
      <path d="M12 14l3-3" />
      <path d="M4 18a8 8 0 1 1 16 0" />
      <path d="M12 10v4" />
    </>
  ),
  settings: (
    <>
      <path d="M4 7h10" />
      <path d="M18 7h2" />
      <path d="M4 17h4" />
      <path d="M12 17h8" />
      <circle cx="16" cy="7" r="2" />
      <circle cx="10" cy="17" r="2" />
    </>
  ),
  refresh: (
    <>
      <path d="M20 11a8 8 0 1 0-2.3 5.7" />
      <path d="M20 5v6h-6" />
    </>
  ),
  arrow: (
    <>
      <path d="M5 12h14" />
      <path d="m13 6 6 6-6 6" />
    </>
  ),
  alert: (
    <>
      <path d="M12 3 2 21h20L12 3Z" />
      <path d="M12 9v5" />
      <path d="M12 17h.01" />
    </>
  ),
  check: (
    <>
      <path d="m4 12 5 5L20 6" />
    </>
  ),
  x: (
    <>
      <path d="M6 6l12 12" />
      <path d="M18 6 6 18" />
    </>
  ),
  chevron: (
    <>
      <path d="m9 6 6 6-6 6" />
    </>
  ),
  play: (
    <>
      <path d="m8 5 11 7-11 7V5Z" />
    </>
  ),
  search: (
    <>
      <circle cx="11" cy="11" r="7" />
      <path d="m16 16 5 5" />
    </>
  ),
  backup: (
    <>
      <path d="M12 3v12" />
      <path d="m7 10 5 5 5-5" />
      <path d="M5 21h14" />
    </>
  ),
  restore: (
    <>
      <path d="M4 12a8 8 0 1 0 8-8" />
      <path d="M4 4v6h6" />
      <path d="M12 8v4l3 2" />
    </>
  ),
  menu: (
    <>
      <path d="M4 7h16" />
      <path d="M4 12h16" />
      <path d="M4 17h16" />
    </>
  ),
};

export function Icon({ name, size = 16, className = "" }: { name: IconName; size?: number; className?: string }) {
  return (
    <svg
      aria-hidden="true"
      className={className}
      fill="none"
      height={size}
      stroke="currentColor"
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth="1.5"
      viewBox="0 0 24 24"
      width={size}
    >
      {paths[name]}
    </svg>
  );
}

export function PageHeader({
  title,
  meta,
  actions,
}: {
  title: string;
  meta?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <header className="mb-4 flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0">
        <h1 className="text-[26px] leading-tight font-semibold tracking-[-0.02em]">{title}</h1>
        {meta ? <div className="mt-1 text-[11px] text-muted">{meta}</div> : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </header>
  );
}

export function StatusMark({ status, label }: { status: string; label?: string }) {
  return <span className={markClass(status)}>{label ?? statusText(status)}</span>;
}

export function RefTrack({
  value,
  condition,
  status,
}: {
  value: string | null;
  condition: string;
  status: string;
}) {
  const model = trackModel(value, condition);
  if (!model) {
    return <span className="mono text-[10px] text-muted">{condition || "无参考区间"}</span>;
  }
  const span = model.upper - model.lower;
  const zoneLeft = span > 0 ? Math.min(100, Math.max(0, ((model.zoneStart - model.lower) / span) * 100)) : 0;
  const zoneRight = span > 0 ? Math.min(100, Math.max(0, ((model.zoneEnd - model.lower) / span) * 100)) : 100;
  const pinClass =
    model.missing ? "ref-track__pin ref-track__pin--miss" : status === "rejected" ? "ref-track__pin ref-track__pin--fail" : "ref-track__pin";
  return (
    <div className="flex w-full items-center gap-2">
      <div className="ref-track flex-1" aria-hidden="true">
        <div className="ref-track__baseline" />
        {model.missing ? (
          <div className="ref-track__missing" />
        ) : (
          <>
            <div
              className="ref-track__zone"
              style={{ left: `${zoneLeft}%`, width: `${Math.max(0, zoneRight - zoneLeft)}%` }}
            />
            {model.ticks.map((tick, index) => (
              <div key={`${tick}-${index}`} className="ref-track__tick" style={{ left: `${trackPosition(tick, model)}%` }} />
            ))}
            <div
              className={pinClass}
              style={{ left: `${trackPosition(model.value ?? model.lower, model)}%` }}
            />
          </>
        )}
      </div>
      <span className="mono w-20 text-right text-[10px] text-muted">{trackValueText(model, value)}</span>
    </div>
  );
}

export function Notice({
  tone = "info",
  title,
  children,
}: {
  tone?: "info" | "warn" | "error";
  title?: string;
  children: ReactNode;
}) {
  return (
    <div className={`notice ${tone === "warn" ? "notice--warn" : tone === "error" ? "notice--error" : ""}`} role={tone === "error" ? "alert" : undefined}>
      <Icon name={tone === "info" ? "check" : "alert"} className="mt-0.5 shrink-0" size={15} />
      <div className="min-w-0">
        {title ? <div className="mb-1 font-medium">{title}</div> : null}
        <div>{children}</div>
      </div>
    </div>
  );
}

export function ErrorBanner({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="notice notice--error mb-4" role="alert">
      <Icon name="alert" className="mt-0.5 shrink-0" size={15} />
      <div className="min-w-0 flex-1">{message}</div>
      {onRetry ? (
        <button className="btn btn--quiet" type="button" onClick={onRetry}>
          重试
        </button>
      ) : null}
    </div>
  );
}

export function Loading({ label = "正在读取本机记录" }: { label?: string }) {
  return (
    <div aria-busy="true" aria-label={label} className="sheet p-4">
      <div className="space-y-2">
        {[76, 92, 64, 88, 52].map((width, index) => (
          <div key={index} className="h-3 bg-hair" style={{ width: `${width}%` }} />
        ))}
      </div>
    </div>
  );
}

export function Empty({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-start gap-2 px-4 py-8">
      <p className="text-[13px] font-medium">{title}</p>
      {children ? <p className="max-w-[60ch] text-[11px] text-muted">{children}</p> : null}
      {action ? <div className="pt-1">{action}</div> : null}
    </div>
  );
}

export function Field({
  label,
  children,
  hint,
}: {
  label: string;
  children: ReactNode;
  hint?: ReactNode;
}) {
  return (
    <label className="field">
      <span className="label">{label}</span>
      {children}
      {hint ? <span className="text-[10px] text-muted">{hint}</span> : null}
    </label>
  );
}

export function Freshness({ lastSuccess }: { lastSuccess: Date | null }) {
  return (
    <span className="mono text-[9px] tracking-[0.06em] text-muted">
      {lastSuccess ? `读取于 ${lastSuccess.toLocaleTimeString("zh-CN", { hour12: false })}` : "尚未成功读取"}
    </span>
  );
}
