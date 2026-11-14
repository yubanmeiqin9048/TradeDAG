import { useEffect } from "react";
import { type AcceptanceView } from "./api";
import { Freshness, time, useResource } from "./ui-state";

export default function Acceptance() {
  const resource = useResource<AcceptanceView>("/api/acceptance");
  useEffect(() => { void resource.refresh(); }, [resource.refresh]);
  return <section className="section"><h2>来源、市场与 Windows 验收</h2><p className="section-description">分别记录真实在线或 Windows 实机证据。离线测试通过不开放真实交易；未验收市场仍展示持仓。</p><Freshness lastSuccess={resource.lastSuccess} error={resource.error} />
    {resource.data?.sources && (["sources", "markets", "terminals"] as const).map(group => <div key={group}><h3>{group === "sources" ? "来源在线验收" : group === "markets" ? "四板块交易准入" : "Windows 实机待验收"}</h3>{resource.data![group].map(entry => <details key={entry.key}><summary>{entry.name} · {entry.available ? "证据覆盖已通过" : "待验收，能力未开放"}</summary><div className="row-list">{entry.items.map(item => <div className="status-row" key={item.item}><span>{item.label}</span><span className={`state ${item.state === "passed" ? "positive" : "warning"}`}>{item.state === "passed" ? "通过" : "待验收"}</span><div>{item.evidence ? <><p>{item.evidence.notes}</p><p>证据：{item.evidence.reference}</p><p>{item.evidence.version} · {time(item.evidence.verified_at)}</p></> : <p>需要{item.required_verification === "windows" ? "Windows 实机" : "真实在线"}证据。</p>}</div></div>)}</div></details>)}</div>)}
  </section>;
}
