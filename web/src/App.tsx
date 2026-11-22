import { useEffect, useState } from "react";
import { AREAS, areaLabel, go, useRoute } from "./lib/route";
import { useAsync, useNow } from "./lib/useAsync";
import { formatClock, formatDate, formatWeekday, sessionLabel } from "./lib/format";
import { api } from "./api/client";
import type { ServiceName, ServiceStatus } from "./api/types";
import { useUnsavedState } from "./lib/guard";
import {
  SERVICE_LABELS,
  SERVICE_ORDER,
  SERVICE_STATE_LABELS,
  SERVICE_TONES,
  serviceTitle,
} from "./lib/services";
import { Icon, type IconName } from "./components/Icon";
import { Button, ConfirmDialog, IconButton, StateDot, ToastProvider } from "./components/ui";
import { WorkbenchPage } from "./pages/Workbench";
import { FormulasPage } from "./pages/Formulas";
import { UnitsPage } from "./pages/Units";
import { ExecutionPage } from "./pages/Execution";
import { SettingsPage } from "./pages/Settings";
import { StatusPage } from "./pages/StatusPage";
import "./styles.css";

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
  const guard = useUnsavedState();
  const [pendingNav, setPendingNav] = useState<{ run: () => void } | null>(null);
  const status = useAsync(() => api.admin.status(), []);

  const navigate = (action: () => void) => {
    if (guard.dirty) {
      setPendingNav({ run: action });
      return;
    }
    action();
  };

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
      <div className="app">
        <header className="topbar">
          <div className="brand">
            <strong>交易工作台</strong>
            <span className="brand-sub">本机 · 127.0.0.1</span>
          </div>
          <div className="topbar-time">
            <span>
              {formatDate(now.toISOString())} {formatWeekday(now)}
            </span>
            <span className="session-chip">
              <StateDot tone={calendar === "closed" ? "neutral" : "info"} />
              {session}
            </span>
            <b>{formatClock(now)}</b>
          </div>
          <div className="service-strip" aria-label="服务状态">
            {SERVICE_ORDER.map((name) => {
              const entry = byService.get(name);
              return (
                <button
                  key={name}
                  type="button"
                  className="service"
                  title={serviceTitle(entry)}
                  onClick={() => navigate(() => go({ area: "status" }))}
                >
                  <span className="service-name">
                    <StateDot tone={entry ? SERVICE_TONES[entry.state] : "unknown"} />
                    {SERVICE_LABELS[name]}
                  </span>
                  <span className="service-state">{entry ? SERVICE_STATE_LABELS[entry.state] : "未读取"}</span>
                </button>
              );
            })}
          </div>
          <div className="topbar-actions">
            <IconButton
              icon="refresh"
              label="刷新服务状态"
              onClick={() => status.reload()}
              disabled={status.status === "loading" && !status.data}
            />
            <IconButton icon="settings" label="连接与设置" onClick={() => navigate(() => go({ area: "settings" }))} />
          </div>
        </header>

        <div className="shell">
          <nav className="rail" aria-label="主导航">
            {AREAS.map((area) => (
              <button
                key={area.id}
                type="button"
                aria-label={area.label}
                aria-current={route.area === area.id ? "page" : undefined}
                className={`rail-item${route.area === area.id ? " active" : ""}`}
                onClick={() => navigate(() => go({ area: area.id }))}
              >
                <Icon name={AREA_ICONS[area.id]} />
                <span>{area.label}</span>
              </button>
            ))}
            <div className="rail-foot">
              <Icon name="shield" size={14} title="仅本机回环访问" />
            </div>
          </nav>

          <main className="workspace" aria-label={areaLabel(route.area)}>
            {status.error && !status.data ? (
              <div className="page">
                <div className="notice notice-warning">
                  <Icon name="alertCircle" size={16} className="notice-icon" />
                  <div className="notice-body">
                    <strong>服务状态暂未读取</strong>
                    <div>页面其余部分仍可使用；状态不影响已保存的本地事实。</div>
                    <div className="notice-actions">
                      <Button size="sm" onClick={() => status.reload()}>
                        重新读取
                      </Button>
                    </div>
                  </div>
                </div>
              </div>
            ) : null}
            <Page area={route.area} />
          </main>
        </div>
      </div>

      <div className="desktop-gate" role="note" aria-label="桌面窗口要求">
        <div className="desktop-gate-card">
          <h1>需要更宽的桌面窗口</h1>
          <p>
            运行台、画布与证据坞按 1280–1600 的桌面密度设计。请将窗口宽度调整到 1280px
            以上，再继续触发、确认与核对。
          </p>
          <div className="desktop-gate-meta">本机 · 仅回环访问 · 当前窗口过窄</div>
        </div>
      </div>

      <ConfirmDialog
        open={pendingNav !== null}
        title="离开当前页面？"
        description={guard.message || "当前页面有未保存修改；离开会丢失。"}
        confirmLabel="放弃并离开"
        tone="danger"
        onConfirm={() => {
          const action = pendingNav?.run;
          setPendingNav(null);
          action?.();
        }}
        onCancel={() => setPendingNav(null)}
      />
    </ToastProvider>
  );
}
