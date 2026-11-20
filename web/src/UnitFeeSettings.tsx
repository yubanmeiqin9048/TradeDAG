import { useEffect, useState } from "react";

import { unitRequest } from "./trading-unit-api";

const labels = { commission_rate: "佣金费率", minimum_commission: "最低佣金（元）", transfer_rate_sh: "沪市过户费率", transfer_rate_sz: "深市过户费率", buy_tax_rate: "买入税费率", sell_tax_rate: "卖出税费率" };
type Parameters = Record<keyof typeof labels, string>;
type FeeRule = Parameters & { rule_id: string; revision: number };
const empty: Parameters = { commission_rate: "", minimum_commission: "", transfer_rate_sh: "0", transfer_rate_sz: "0", buy_tax_rate: "0", sell_tax_rate: "0" };

export default function UnitFeeSettings() {
  const [saved, setSaved] = useState<FeeRule | null>();
  const [values, setValues] = useState<Parameters>(empty);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function reload() {
    setBusy(true); setError("");
    try { const rule = await unitRequest<FeeRule | null>("/api/fee-rules"); setSaved(rule); setValues(rule ?? empty); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "费用读取失败。"); }
    finally { setBusy(false); }
  }
  useEffect(() => { void reload(); }, []);
  async function save() {
    setBusy(true); setError("");
    try {
      const parameters = Object.fromEntries(Object.keys(labels).map((key) => [key, values[key as keyof Parameters]]));
      const rule = await unitRequest<FeeRule>("/api/fee-rules", "PUT", { ...parameters, expected_revision: saved?.revision ?? 0 });
      setSaved(rule); setValues(rule);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "费用保存失败，请重新读取。"); }
    finally { setBusy(false); }
  }
  return <section className="sheet mt-5 grid gap-3 p-5" aria-label="账户费用规则">
    <h2 className="text-lg">账户费用规则</h2>
    <p>按配置规则计费，不代表券商对账费用。费率填写小数比例，如 0.0003 为万分之三；请明确填写账户适用费用。</p>
    <p>同原单累计金额计算，最低佣金只计一次；各项费用四舍五入到分后相加。修改只影响新计划，旧计划继续使用固定规则。</p>
    {error && <p role="alert">{error}</p>}
    {saved === undefined ? <p role="status">正在读取费用规则…</p> : <p>{saved ? `当前费用设置修订 ${saved.revision}` : "尚未配置费用规则"}</p>}
    <form className="grid gap-3 md:grid-cols-2" onSubmit={(event) => { event.preventDefault(); void save(); }}>
      {(Object.keys(labels) as (keyof Parameters)[]).map((key) => <label key={key} className="grid gap-1">{labels[key]}<input className="border border-rule p-2" type="number" min="0" max={key === "minimum_commission" ? undefined : "1"} step={key === "minimum_commission" ? "0.01" : "any"} required value={values[key]} onChange={(event) => setValues({ ...values, [key]: event.target.value })} /></label>)}
      <button disabled={busy || saved === undefined}>保存费用规则</button><button type="button" disabled={busy} onClick={() => void reload()}>重新读取费用</button>
    </form>
  </section>;
}
