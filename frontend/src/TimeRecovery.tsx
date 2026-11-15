import { useState } from "react";
import { Button } from "./components/ui/button";
import { useDurableRequest } from "./durable-request";

export default function TimeRecovery({ scopes }: { scopes: string[] }) {
  const request = useDurableRequest("time-recovery-request");
  const [date, setDate] = useState("");
  const [phase, setPhase] = useState("morning");
  const [source, setSource] = useState("");
  const [scope, setScope] = useState(scopes[0] ?? "clock");
  const [confirmed, setConfirmed] = useState(false);
  if (!scopes.length && !request.pending) return null;
  return <section className="section" aria-label="时间异常明确恢复"><h2>时间异常明确恢复</h2><p>先纠正操作系统时间、核对来源日历覆盖与现行阶段规则。恢复只解除指定时间范围，不开启自动开关，不补跑旧动作。</p><fieldset className="time-recovery-fields" disabled={!!request.pending || request.busy}><label>恢复范围<select value={scope} onChange={event => setScope(event.target.value)}>{scopes.map(value => <option value={value} key={value}>{value === "clock" ? "系统时钟" : "交易日历"}</option>)}</select></label><label>已核对北京时间日期<input type="date" value={date} onChange={event => setDate(event.target.value)} /></label><label>当前已核对阶段<select value={phase} onChange={event => setPhase(event.target.value)}>{Object.entries({ opening_auction: "开盘集合竞价", opening_gap: "09:25间隙", morning: "上午连续竞价", lunch: "午休", afternoon: "下午连续竞价", closing_auction: "收盘集合竞价", closed: "关闭时段" }).map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select></label><label>日期、时钟与规则核对依据<textarea value={source} onChange={event => setSource(event.target.value)} /></label><label><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />已纠正时间并核对上述日期、阶段和来源</label></fieldset><Button disabled={request.busy || (!request.pending && (!confirmed || !date || !source.trim()))} onClick={() => void request.send("/api/recovery/time", { scope, confirmed_date: date, confirmed_phase: phase, source })}>{request.pending ? "查询原时间恢复请求" : "明确恢复此时间范围"}</Button>{request.message && <p role="status">{request.message}</p>}</section>;
}
