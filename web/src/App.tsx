import { useEffect, useRef, useState } from "react";
import type { Params } from "./api";
import { Workflows } from "./Workflow";
import { Formulas } from "./Formulas";
import { Ledger } from "./Ledger";
import { Execution } from "./Execution";
import { Settings, Status } from "./Settings";
import { Navigation } from "./shared";
const areas = {
  workflows: ["工作流", Workflows],
  formulas: ["公式库", Formulas],
  units: ["交易单元与持仓", Ledger],
  execution: ["计划与原单", Execution],
  settings: ["设置", Settings],
  status: ["系统状态", Status],
} as const;
const discard = "离开会放弃未保存草稿，继续？";
export default function App() {
  const [search, setSearch] = useState(location.search),
    guard = useRef(false),
    current = useRef(search);
  function move(next: string) {
    current.current = next;
    setSearch(next);
  }
  function go(params: Params) {
    const next = "?" + new URLSearchParams(params);
    if (next === current.current || (guard.current && !window.confirm(discard))) return;
    history.pushState(null, "", next);
    move(next);
  }
  useEffect(() => {
    const pop = () => {
      if (guard.current && !window.confirm(discard)) {
        history.pushState(null, "", location.pathname + current.current);
        return;
      }
      move(location.search);
    };
    addEventListener("popstate", pop);
    return () => removeEventListener("popstate", pop);
  }, []);
  const route = Object.fromEntries(new URLSearchParams(search)),
    area = route.area ?? "workflows",
    Page = Object.hasOwn(areas, area) ? areas[area as keyof typeof areas][1] : null;
  return (
    <Navigation.Provider value={{ route, go, guard }}>
      <a className="skip" href="#main">
        跳至主要内容
      </a>
      <header>
        <strong>本机交易管理</strong>
        <nav aria-label="主导航">
          {Object.entries(areas).map(([id, [name]]) => (
            <a
              key={id}
              href={"?area=" + id}
              aria-current={area === id ? "page" : undefined}
              onClick={(e) => {
                if (!e.ctrlKey && !e.metaKey) {
                  e.preventDefault();
                  go({ area: id });
                }
              }}
            >
              {name}
            </a>
          ))}
        </nav>
      </header>
      <main id="main" tabIndex={-1}>
        {Page ? <Page key={search} /> : <h1>工作区不存在</h1>}
      </main>
      <footer>轻量交易系统 · 时间按北京时间显示</footer>
    </Navigation.Provider>
  );
}
