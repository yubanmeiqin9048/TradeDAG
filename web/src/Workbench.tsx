import { useEffect, useState } from "react";

import FormulaLibrary from "./FormulaLibrary";
import TradingUnits from "./TradingUnits";
import UnitFeeSettings from "./UnitFeeSettings";

type Workflow = {
  workflow_id: string;
  name: string;
  revision: number;
  paused: boolean;
  submission_enabled: boolean;
};

type WorkflowPage = { items: Workflow[]; total: number; updated_at: string };
type Status = { connections: Record<string, { state: string; message: string }> };

async function request<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const value = await response.json();
  if (!response.ok) throw new Error(value.detail || "请求失败，请重新加载。");
  return value as T;
}

export default function Workbench() {
  const [section, setSection] = useState("workflows");
  const [page, setPage] = useState<WorkflowPage>();
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<Workflow>();
  const [name, setName] = useState("");
  const [renamed, setRenamed] = useState("");
  const [status, setStatus] = useState<Status>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<{ name: string; request_id: string }>();
  const limit = 20;

  async function reload(start = offset) {
    setError("");
    try {
      const result = await request<WorkflowPage>(`/api/workflows?offset=${start}&limit=${limit}`);
      setPage(result);
      setOffset(start);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "读取失败。");
    }
  }

  useEffect(() => { void reload(0); }, []);

  useEffect(() => {
    if (section === "settings") {
      request<Status>("/api/status").then(setStatus).catch(() => setError("连接状态读取失败，请重试。"));
    }
  }, [section]);

  function select(workflow: Workflow) {
    setSelected(workflow);
    setRenamed(workflow.name);
  }

  async function create() {
    setBusy(true);
    setError("");
    const command = pending?.name === name.trim() ? pending : { name: name.trim(), request_id: crypto.randomUUID() };
    setPending(command);
    try {
      const workflow = await request<Workflow>("/api/workflows", "POST", command);
      setPending(undefined);
      setName("");
      select(workflow);
      await reload(0);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "创建失败，请用相同名称重试。");
    } finally {
      setBusy(false);
    }
  }

  async function rename() {
    if (!selected) return;
    setBusy(true);
    setError("");
    try {
      const workflow = await request<Workflow>(`/api/workflows/${selected.workflow_id}`, "PATCH", { name: renamed.trim(), expected_revision: selected.revision });
      select(workflow);
      await reload();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "保存失败，请重新加载。");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="min-h-screen bg-ground text-ink">
      <header className="border-b border-rule bg-panel p-5">
        <h1 className="text-xl font-semibold">交易工作流工作台</h1>
        <nav aria-label="主导航" className="mt-4 flex gap-4">
          <button onClick={() => setSection("workflows")}>工作流</button>
          <button onClick={() => setSection("formulas")}>公式库</button>
          <button onClick={() => setSection("settings")}>设置与状态</button>
          <button onClick={() => setSection("units")}>交易单元与持仓</button>
        </nav>
      </header>
      <main className="mx-auto max-w-6xl p-6">
        <p className="mb-5 text-sm text-muted">当前阶段支持工作流创建与命名，运行与交易能力将在后续阶段接入。</p>
        {error && <p role="alert" className="mb-4 text-red">{error}</p>}
        {section === "units" ? <TradingUnits /> : section === "formulas" ? <FormulaLibrary /> : section === "settings" ? (
          <section className="sheet p-5">
            <h2 className="text-lg font-semibold">连接状态</h2>
            {!status && <p role="status">正在读取连接状态…</p>}
            {status && Object.entries({ source: "gushi 选股来源", market: "eltdx 行情", terminal: "xiadan 交易终端" }).map(([key, label]) => (
              <div key={key} className="my-4"><h3>{label}</h3><p className="text-sm text-muted">{status.connections[key]?.message ?? "状态未知"}</p></div>
            ))}
            <p>账户状态未知；空库不表示账户为空。</p>
            <UnitFeeSettings />
          </section>
        ) : (
          <>
            <form className="sheet mb-5 flex flex-wrap items-end gap-3 p-4" onSubmit={(event) => { event.preventDefault(); void create(); }}>
              <label className="grid gap-1">工作流名称<input className="border border-rule p-2" value={name} onChange={(event) => setName(event.target.value)} maxLength={100} required /></label>
              <button className="border border-rule px-4 py-2" disabled={busy || !name.trim()}>新建工作流</button>
            </form>
            <div className="grid gap-5 md:grid-cols-[1fr_2fr]">
              <section className="sheet p-4" aria-label="工作流列表">
                <div className="mb-3 flex justify-between"><h2>工作流（{page?.total ?? "—"}）</h2><button disabled={busy} onClick={() => void reload()}>刷新列表</button></div>
                {!page && !error && <p role="status">正在加载工作流…</p>}
                {page?.total === 0 && <p>尚无工作流</p>}
                {page?.items.map((workflow) => <button key={workflow.workflow_id} className="mb-2 block w-full border border-rule p-3 text-left" onClick={() => select(workflow)}>{workflow.name}</button>)}
                {page && <><p className="my-3 text-xs text-muted">更新时间：{new Date(page.updated_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })}（北京时间）</p><button disabled={busy || offset === 0} onClick={() => void reload(Math.max(0, offset - limit))}>上一页</button><button className="ml-4" disabled={busy || offset + limit >= page.total} onClick={() => void reload(offset + limit)}>下一页</button></>}
              </section>
              <section className="sheet p-5" aria-label="工作流详情">
                {selected ? <><h2 className="text-lg">{selected.name}</h2><p className="my-3">{selected.paused ? "暂停" : "运行"} · 提交授权{selected.submission_enabled ? "开启" : "关闭"}</p><p className="mb-3 text-sm text-muted">已保存修订 {selected.revision}</p><form onSubmit={(event) => { event.preventDefault(); void rename(); }}><label className="grid gap-1">重命名<input className="border border-rule p-2" value={renamed} onChange={(event) => setRenamed(event.target.value)} maxLength={100} required /></label><button className="mt-3 border border-rule px-4 py-2" disabled={busy || !renamed.trim()}>保存名称</button></form></> : <p>选择或新建一个工作流。</p>}
              </section>
            </div>
          </>
        )}
      </main>
    </div>
  );
}
