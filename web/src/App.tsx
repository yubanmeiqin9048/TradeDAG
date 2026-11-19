import { useEffect, useState } from "react";

import { type Overview } from "./api";
import { useResource } from "./data";
import { Link, useLocation } from "./router";
import { Icon } from "./ui";
import Factors from "./pages/Factors";
import Holdings from "./pages/Holdings";
import Orders from "./pages/Orders";
import OverviewPage from "./pages/Overview";
import Pools from "./pages/Pools";
import Screening from "./pages/Screening";
import Settings from "./pages/Settings";
import Status from "./pages/Status";

const navItems = [
  { href: "/", label: "今日", icon: "activity" as const },
  { href: "/pools", label: "股池", icon: "pool" as const },
  { href: "/factors", label: "因子库", icon: "factor" as const },
  { href: "/screen", label: "筛选流程", icon: "flow" as const },
  { href: "/holdings", label: "持仓", icon: "holdings" as const },
  { href: "/orders", label: "委托与成交", icon: "orders" as const },
  { href: "/status", label: "系统状态", icon: "status" as const },
  { href: "/settings", label: "设置", icon: "settings" as const },
];

function Clock() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const date = now.toLocaleDateString("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    weekday: "short",
  });
  const time = now.toLocaleTimeString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false });
  return <span className="mono hidden text-[10px] tracking-[0.04em] text-muted sm:inline">{date} · {time}</span>;
}

function pageFor(path: string) {
  if (path === "/") return <OverviewPage />;
  if (path === "/pools") return <Pools />;
  if (path === "/factors") return <Factors />;
  if (path === "/screen") return <Screening />;
  if (path === "/holdings") return <Holdings />;
  if (path === "/orders") return <Orders />;
  if (path === "/status") return <Status />;
  if (path === "/settings") return <Settings />;
  return (
    <div className="sheet p-6">
      <h1 className="text-[20px] font-semibold">页面不存在</h1>
      <p className="mt-2 text-[12px] text-muted">
        请从<Link href="/">今日指标单</Link>重新进入。
      </p>
    </div>
  );
}

export default function App() {
  const location = useLocation();
  const path = location.split("?")[0];
  const overview = useResource<Overview>("/api/overview", { intervalMs: 10000 });

  useEffect(() => {
    window.scrollTo(0, 0);
    document.getElementById("main")?.focus();
  }, [path]);

  const automation = overview.data?.automation;
  return (
    <div className="min-h-screen bg-ground">
      <a className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-20 focus:bg-panel focus:px-3 focus:py-2" href="#main">
        跳至主要内容
      </a>
      <header className="border-b border-rule bg-panel">
        <div className="mx-auto flex max-w-[1480px] flex-wrap items-center gap-x-5 gap-y-2 px-5 py-2.5 lg:px-6">
          <Link className="flex shrink-0 items-baseline gap-2 no-underline" href="/">
            <span className="text-[17px] font-semibold tracking-[-0.01em] text-ink">轻量交易系统</span>
            <span className="mono text-[9px] tracking-[0.16em] text-muted">本机交易管理</span>
          </Link>
          <nav aria-label="主导航" className="order-3 flex min-w-0 basis-full flex-wrap items-center gap-0 md:order-none md:basis-auto md:flex-1">
            {navItems.map((item) => {
              const active = item.href === "/" ? path === "/" : path === item.href;
              return (
                <Link
                  ariaCurrent={active ? "page" : undefined}
                  className={`flex h-9 shrink-0 items-center gap-1.5 border-b-2 px-2.5 text-[12px] no-underline transition-colors lg:px-3 ${
                    active
                      ? "border-blue font-medium text-ink"
                      : "border-transparent text-muted hover:border-rule hover:text-ink"
                  }`}
                  href={item.href}
                  key={item.href}
                >
                  <Icon name={item.icon} size={14} />
                  {item.label}
                </Link>
              );
            })}
          </nav>
          <div className="ml-auto flex shrink-0 items-center gap-3">
            <Clock />
            <span className="mono hidden text-[9px] tracking-[0.08em] text-muted lg:inline">仅本机</span>
            <span className="text-[10px] text-muted">
              自动买入{" "}
              {automation?.buy === undefined ? (
                <span className="text-muted">—</span>
              ) : automation.buy ? (
                <span className="font-medium text-red">开</span>
              ) : (
                <span className="text-ink">关</span>
              )}
            </span>
          </div>
        </div>
      </header>
      <main className="mx-auto min-h-[calc(100vh-120px)] max-w-[1480px] px-5 py-5 outline-none lg:px-6" id="main" tabIndex={-1}>
        {pageFor(path)}
      </main>
      <footer className="mx-auto flex max-w-[1480px] flex-wrap justify-between gap-2 px-5 py-4 font-mono text-[9px] tracking-[0.04em] text-muted lg:px-6">
        <span>仅本机访问 · 单账户 · 单核心</span>
        <span>
          配置 v{overview.data?.configuration_version ?? "—"} ·{" "}
          {overview.error ? `状态读取失败：${overview.error}` : "页面数值以本机记录为准"}
        </span>
      </footer>
    </div>
  );
}
