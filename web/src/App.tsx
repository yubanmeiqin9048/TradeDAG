import { useEffect } from "react";
import { AREAS, areaLabel, go, useRoute } from "./lib/route";
import { useAsync, useNow } from "./lib/useAsync";
import { formatClock, formatDate, formatWeekday, sessionLabel } from "./lib/format";
import { api } from "./api/client";
import type { ServiceName, ServiceStatus } from "./api/types";
import { usePendingNavigation } from "./lib/guard";
import {
  SERVICE_LABELS,
  SERVICE_ORDER,
  SERVICE_STATE_LABELS,
  SERVICE_TONES,
  serviceTitle,
} from "./lib/services";
import { Icon, type IconName } from "./components/Icon";
import { Button, ConfirmDialog, IconButton, Notice, Page as PageFrame, StateDot, ToastProvider, cx } from "./components/ui";
import { WorkbenchPage } from "./pages/Workbench";
import { FormulasPage } from "./pages/Formulas";
import { UnitsPage } from "./pages/Units";
import { ExecutionPage } from "./pages/Execution";
import { SettingsPage } from "./pages/Settings";
import { StatusPage } from "./pages/StatusPage";

const AREA_ICONS: Record<(typeof AREAS)[number]["id"], IconName> = {
  workflows: "workflow",
  formulas: "formula",
  units: "ledger",
  execution: "execution",
  settings: "settings",
  status: "status",
};

function Page({ area }: { area: string }) {
  switch (area) {
    case "formulas":
      return <FormulasPage />;
    case "units":
      return <UnitsPage />;
    case "execution":
      return <ExecutionPage />;
    case "settings":
      return <SettingsPage />;
    case "status":
      return <StatusPage />;
    default:
      return <WorkbenchPage />;
  }
}

export default function App() {
  const route = useRoute();
  const now = useNow(1000);
  const pendingNav = usePendingNavigation();
  const status = useAsync(() => api.admin.status(), []);

  useEffect(() => {
    const timer = window.setInterval(() => status.reload(), 30_000);
    return () => window.clearInterval(timer);
  }, [status.reload]);

  const services = status.data ?? [];
  const byService = new Map<ServiceName, ServiceStatus>(services.map((entry) => [entry.service, entry]));
  const calendar = byService.get("calendar")?.state;
  const session = sessionLabel(now, calendar);

  return (
    <ToastProvider>
      {/* 桌面密度布局；窗口窄于 1280px 时整体隐藏，改为显示下方提示。 */}
      <div className="grid h-screen min-w-[1280px] grid-rows-[56px_minmax(0,1fr)] max-[1279px]:hidden">
        <header className="flex min-w-0 items-center gap-4 border-b border-line bg-panel px-4">
          <div className="flex min-w-0 items-baseline gap-2">
            <strong className="whitespace-nowrap text-base font-semibold tracking-[-0.01em] [font-size:16px]">交易工作台</strong>
            <span className="whitespace-nowrap text-micro text-muted">本机 · 127.0.0.1</span>
          </div>
          <div className="flex items-baseline gap-2 whitespace-nowrap text-meta text-muted">
            <span>
              {formatDate(now.toISOString())} {formatWeekday(now)}
            </span>
            <span className="inline-flex h-5 items-center gap-[5px] rounded-full border border-line bg-panel-subtle px-[7px] text-micro text-ink-2">
              <StateDot tone={calendar === "closed" ? "neutral" : "info"} />
              {session}
            </span>
            <b className="font-num text-body font-medium tabular-nums text-ink-2">{formatClock(now)}</b>
          </div>
          <div className="ml-auto flex min-w-0 items-stretch" aria-label="服务状态">
            {SERVICE_ORDER.map((name) => {
              const entry = byService.get(name);
              return (
                <button
                  key={name}
                  type="button"
                  className="flex min-w-[76px] cursor-pointer flex-col justify-center gap-px border-0 border-l border-line bg-transparent px-2.5 py-0.5 text-left text-inherit hover:bg-panel-subtle max-[1439px]:min-w-[68px] max-[1439px]:px-2"
                  title={serviceTitle(entry)}
                  onClick={() => go({ area: "status" })}
                >
                  <span className="flex items-center gap-[5px] whitespace-nowrap text-meta text-ink-2">
                    <StateDot tone={entry ? SERVICE_TONES[entry.state] : "unknown"} />
                    {SERVICE_LABELS[name]}
                  </span>
                  <span className="ml-3 whitespace-nowrap text-micro text-muted">
                    {entry ? SERVICE_STATE_LABELS[entry.state] : "未读取"}
                  </span>
                </button>
              );
            })}
          </div>
          <div className="flex items-center gap-1 pl-2">
            <IconButton
              icon="refresh"
              label="刷新服务状态"
              onClick={() => status.reload()}
              disabled={status.status === "loading" && !status.data}
            />
            <IconButton icon="settings" label="连接与设置" onClick={() => go({ area: "settings" })} />
          </div>
        </header>

        <div className="grid min-h-0 grid-cols-[56px_minmax(0,1fr)]">
          <nav className="flex min-h-0 flex-col gap-1 border-r border-line bg-panel px-1.5 py-2" aria-label="主导航">
            {AREAS.map((area) => {
              const active = route.area === area.id;
              return (
                <button
                  key={area.id}
                  type="button"
                  aria-label={area.label}
                  aria-current={active ? "page" : undefined}
                  className={cx(
                    "flex cursor-pointer flex-col items-center gap-[3px] rounded-md border-0 bg-transparent px-0.5 py-[7px] text-micro leading-[1.2] text-muted [&_svg]:size-5",
                    "hover:bg-hover hover:text-ink active:translate-y-px",
                    active && "bg-primary-soft text-primary-hover hover:bg-primary-soft hover:text-primary-hover",
                  )}
                  onClick={() => go({ area: area.id })}
                >
                  <Icon name={AREA_ICONS[area.id]} />
                  <span>{area.label}</span>
                </button>
              );
            })}
            <div className="mt-auto flex justify-center pt-1.5 pb-0.5 text-muted">
              <Icon name="shield" size={14} title="仅本机回环访问" />
            </div>
          </nav>

          <main className="min-h-0 min-w-0 overflow-hidden" aria-label={areaLabel(route.area)}>
            {status.error && !status.data ? (
              <PageFrame className="h-auto pb-0">
                <Notice
                  tone="warning"
                  title="服务状态暂未读取"
                  actions={
                    <Button size="sm" onClick={() => status.reload()}>
                      重新读取
                    </Button>
                  }
                >
                  页面其余部分仍可使用；状态不影响已保存的本地事实。
                </Notice>
              </PageFrame>
            ) : null}
            <Page area={route.area} />
          </main>
        </div>
      </div>

      <div
        className="hidden min-h-screen items-center justify-center bg-bg p-6 max-[1279px]:flex"
        role="note"
        aria-label="桌面窗口要求"
      >
        <div className="w-full max-w-[440px] rounded-lg border border-line bg-panel p-6">
          <h1 className="mt-1.5 text-[20px] font-semibold tracking-[-0.02em]">需要更宽的桌面窗口</h1>
          <p className="mt-2 text-body leading-[1.65] text-muted">
            运行台、画布与证据坞按 1280–1600 的桌面密度设计。请将窗口宽度调整到 1280px
            以上，再继续触发、确认与核对。
          </p>
          <div className="mt-4 border-t border-line pt-3 text-micro text-muted-strong">
            本机 · 仅回环访问 · 当前窗口过窄
          </div>
        </div>
      </div>

      <ConfirmDialog
        open={pendingNav !== null}
        title="离开当前页面？"
        description={pendingNav?.message || "当前页面有未保存修改；离开会丢失。"}
        confirmLabel="放弃并离开"
        tone="danger"
        onConfirm={() => pendingNav?.confirm()}
        onCancel={() => pendingNav?.cancel()}
      />
    </ToastProvider>
  );
}
