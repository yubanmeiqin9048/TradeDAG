import { useMemo, useState } from "react";

import { ApiError, api, jsonHeaders, type FactorDefinition, type FactorLibrary, type FactorPresetView, type PoolDetail, type PoolListing } from "../api";
import { useResource } from "../data";
import { factorLabel, time } from "../format";
import { Link } from "../router";
import { Empty, ErrorBanner, Field, Icon, Loading, Notice, PageHeader, StatusMark } from "../ui";

interface Editor {
  factorId: string;
  presetId: string | null;
  name: string;
  note: string;
  parameters: Record<string, string>;
}

function schemaChips(factor: FactorDefinition): { key: string; label: string; required: boolean }[] {
  const properties = factor.parameters.properties ?? {};
  const required = new Set(factor.parameters.required ?? []);
  return Object.entries(properties).map(([key, value]) => ({
    key,
    label: value.title ?? key,
    required: required.has(key),
  }));
}

function blankParameters(factor: FactorDefinition): Record<string, string> {
  return Object.fromEntries(Object.keys(factor.parameters.properties ?? {}).map((key) => [key, ""]));
}

function presetParameterText(preset: FactorPresetView): string {
  const entries = Object.entries(preset.parameters);
  return entries.length ? entries.map(([key, value]) => `${key} ${value}`).join(" · ") : "无参数";
}

function usesConfiguredPlan(pool: PoolDetail): boolean {
  const config = pool.configuration;
  if (config.combinations && config.combinations.length > 0) {
    return config.combinations.some((item) => (item.selection_plan ?? "configured") === "configured");
  }
  return (config.selection_plan ?? "configured") === "configured";
}

export default function Factors() {
  const library = useResource<FactorLibrary>("/api/factors", { intervalMs: 30000 });
  const pools = useResource<PoolListing>("/api/pools", { intervalMs: 30000 });
  const [editor, setEditor] = useState<Editor | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [applyTargets, setApplyTargets] = useState<Record<string, string>>({});
  const [pendingApply, setPendingApply] = useState<{ preset: FactorPresetView; pool: PoolDetail } | null>(null);

  const data = library.data;
  const poolList = pools.data?.pools ?? [];
  const presetsByFactor = useMemo(() => {
    const map = new Map<string, FactorPresetView[]>();
    for (const preset of data?.presets ?? []) {
      const list = map.get(preset.factor_id) ?? [];
      list.push(preset);
      map.set(preset.factor_id, list);
    }
    return map;
  }, [data?.presets]);

  const failureCount = data?.factor_failures.length ?? 0;
  const usageCount = data?.presets.reduce((total, preset) => total + preset.usage.length, 0) ?? 0;

  function openNew(factor: FactorDefinition) {
    setError("");
    setFeedback("");
    setEditor({ factorId: factor.factor_id, presetId: null, name: "", note: "", parameters: blankParameters(factor) });
  }

  function openEdit(factor: FactorDefinition, preset: FactorPresetView) {
    setError("");
    setFeedback("");
    setEditor({
      factorId: factor.factor_id,
      presetId: preset.preset_id,
      name: preset.name,
      note: preset.note,
      parameters: { ...blankParameters(factor), ...preset.parameters },
    });
  }

  async function save(factor: FactorDefinition) {
    if (!editor) return;
    setBusy("save");
    setError("");
    setFeedback("");
    const parameters = Object.fromEntries(
      Object.entries(editor.parameters).filter(([, value]) => value.trim() !== "").map(([key, value]) => [key, value.trim()]),
    );
    try {
      const path = editor.presetId ? `/api/factors/presets/${encodeURIComponent(editor.presetId)}` : "/api/factors/presets";
      await api<FactorLibrary>(path, {
        method: editor.presetId ? "PUT" : "POST",
        headers: jsonHeaders,
        body: JSON.stringify({ name: editor.name, factor_id: factor.factor_id, parameters, note: editor.note }),
      });
      await library.refresh();
      setEditor(null);
      setFeedback(editor.presetId ? "预设已保存。" : "预设已创建。");
    } catch (reason) {
      setError(reason instanceof ApiError ? reason.message : reason instanceof Error ? reason.message : "预设未保存。");
    } finally {
      setBusy(null);
    }
  }

  async function remove(preset: FactorPresetView) {
    if (!window.confirm(`删除预设「${preset.name}」？已应用到股池的显式参数不会随之改变。`)) return;
    setBusy(`delete-${preset.preset_id}`);
    setError("");
    setFeedback("");
    try {
      await api<FactorLibrary>(`/api/factors/presets/${encodeURIComponent(preset.preset_id)}`, { method: "DELETE" });
      await library.refresh();
      setFeedback("预设已删除。");
      setPendingApply(null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "预设未删除。");
    } finally {
      setBusy(null);
    }
  }

  function chooseApply(preset: FactorPresetView, poolId: string) {
    const pool = poolList.find((item) => item.pool_id === poolId);
    if (!pool) return;
    setError("");
    setFeedback("");
    setPendingApply({ preset, pool });
  }

  async function confirmApply() {
    if (!pendingApply) return;
    const { preset, pool } = pendingApply;
    setBusy("apply");
    setError("");
    try {
      const existing = (pool.configuration.factors ?? []).findIndex((item) => item.factor_id === preset.factor_id);
      const next = {
        factor_id: preset.factor_id,
        enabled: true,
        parameters: preset.parameters,
      };
      const factors = [...(pool.configuration.factors ?? [])];
      if (existing >= 0) factors[existing] = next;
      else factors.push(next);
      await api<PoolDetail>(`/api/pools/${encodeURIComponent(pool.pool_id)}`, {
        method: "PUT",
        headers: { ...jsonHeaders, "If-Match": String(pool.version) },
        body: JSON.stringify({ ...pool.configuration, factors }),
      });
      await Promise.all([library.refresh(), pools.refresh()]);
      setFeedback(`预设「${preset.name}」已写入股池「${pool.configuration.name}」；后续接收的轮次生效，原任务快照不变。`);
      setPendingApply(null);
    } catch (reason) {
      setError(
        reason instanceof ApiError && reason.status === 409
          ? "股池配置已被其他操作更新，请刷新后再应用预设。"
          : reason instanceof Error
            ? reason.message
            : "预设未应用。",
      );
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <PageHeader
        title="因子库"
        meta={
          <>
            {data ? `${data.factors.length} 项已注册 · ${data.presets.length} 个预设 · ${usageCount} 处当前配置匹配` : "正在读取目录"}
            {failureCount > 0 ? <span className="text-red"> · {failureCount} 项加载失败</span> : null}
          </>
        }
        actions={
          <>
            <button className="btn" disabled={library.loading} onClick={() => void Promise.all([library.refresh(), pools.refresh()])} type="button">
              <Icon name="refresh" size={14} />
              刷新
            </button>
            <button
              className="btn btn--primary"
              disabled={!data || data.factors.length === 0}
              onClick={() => {
                const first = data?.factors[0];
                if (first) openNew(first);
              }}
              type="button"
            >
              <Icon name="factor" size={14} />
              新建预设
            </button>
          </>
        }
      />

      {data?.preset_error ? <ErrorBanner message={data.preset_error} onRetry={() => void library.refresh()} /> : null}
      {library.error ? <ErrorBanner message={library.error} onRetry={() => void library.refresh()} /> : null}
      {error ? <ErrorBanner message={error} /> : null}
      {feedback ? <Notice title="已更新">{feedback}</Notice> : null}
      {data && data.factor_failures.length > 0 ? (
        <div className="mt-3">
          <Notice tone="warn" title="有因子定义未能加载">
            {data.factor_failures.map((failure) => `${failure.file || "本地因子"}：${failure.message}`).join("；")}。加载失败的因子不能新增预设，也不能被股池启用。
          </Notice>
        </div>
      ) : null}
      {library.loading && !data ? <Loading label="正在读取因子目录与预设" /> : null}

      {data ? (
        <div className="mt-3 grid gap-3">
          <section className="sheet">
            <div className="sheet-heading">
              <h2>因子目录</h2>
              <span>按配置顺序执行 · 预设只写入股池配置</span>
            </div>
            {data.factors.length === 0 ? (
              <Empty title="目录中没有可用因子">请检查本机因子目录与加载失败项。</Empty>
            ) : (
              <div>
                {data.factors.map((factor) => {
                  const presets = presetsByFactor.get(factor.factor_id) ?? [];
                  const chips = schemaChips(factor);
                  const isEditor = editor?.factorId === factor.factor_id;
                  return (
                    <article className="border-b border-rule px-4 py-3 last:border-b-0" key={factor.factor_id}>
                      <div className="flex flex-wrap items-start justify-between gap-3">
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <h3 className="text-[13px] font-semibold">{factorLabel(factor.factor_id, factor.name)}</h3>
                            <span className="mono text-[9px] text-muted">{factor.factor_id}</span>
                            {factor.custom ? <span className="border border-rule px-1.5 py-0.5 text-[9px] text-muted">本地</span> : null}
                          </div>
                          <p className="mt-1 max-w-[80ch] text-[10px] text-muted">{factor.name}</p>
                          <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1">
                            {chips.length === 0 ? (
                              <span className="mono text-[9px] text-muted">无参数</span>
                            ) : (
                              chips.map((chip) => (
                                <span className="mono text-[9px] text-muted" key={chip.key}>
                                  {chip.key} · {chip.label}
                                  {chip.required ? " *" : ""}
                                </span>
                              ))
                            )}
                          </div>
                        </div>
                        <button className="btn btn--quiet" onClick={() => openNew(factor)} type="button">
                          新增预设
                        </button>
                      </div>

                      {presets.length > 0 ? (
                        <div className="mt-3 border-t border-hair">
                          {presets.map((preset) => {
                            const target = applyTargets[preset.preset_id] ?? poolList[0]?.pool_id ?? "";
                            const pool = poolList.find((item) => item.pool_id === target);
                            const enabled = pool ? usesConfiguredPlan(pool) : false;
                            return (
                              <div className="grid gap-2 border-b border-hair py-2 last:border-b-0 lg:grid-cols-[minmax(0,1fr)_auto] lg:items-center" key={preset.preset_id}>
                                <div className="min-w-0">
                                  <div className="flex flex-wrap items-center gap-2">
                                    <span className="text-[12px] font-medium">{preset.name}</span>
                                    <span className="mono text-[9px] text-muted">{presetParameterText(preset)}</span>
                                    {preset.usage.length > 0 ? (
                                      <StatusMark status="passed" label={`${preset.usage.length} 处匹配`} />
                                    ) : (
                                      <span className="marker">未匹配</span>
                                    )}
                                  </div>
                                  <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[9px] text-muted">
                                    <span>{preset.note || "无用途说明"}</span>
                                    <span className="mono">{preset.updated_at ? time(preset.updated_at) : "—"}</span>
                                    {preset.usage.length > 0 ? (
                                      <span>
                                        当前配置匹配：
                                        {preset.usage.map((item) => (
                                          <Link className="ml-1" href={`/pools?pool=${encodeURIComponent(item.pool_id)}`} key={item.pool_id}>
                                            {item.pool_name}
                                          </Link>
                                        ))}
                                      </span>
                                    ) : null}
                                  </div>
                                </div>
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <button className="btn btn--quiet" onClick={() => openEdit(factor, preset)} type="button">
                                    编辑
                                  </button>
                                  <button
                                    className="btn btn--quiet text-red"
                                    disabled={busy === `delete-${preset.preset_id}`}
                                    onClick={() => void remove(preset)}
                                    type="button"
                                  >
                                    删除
                                  </button>
                                  <span className="mx-1 h-4 w-px bg-rule" />
                                  <select
                                    aria-label={`应用 ${preset.name} 到股池`}
                                    className="input !h-8 !w-auto min-w-[120px] text-[11px]"
                                    onChange={(event) => setApplyTargets((current) => ({ ...current, [preset.preset_id]: event.target.value }))}
                                    value={target}
                                  >
                                    {poolList.length === 0 ? <option value="">无股池</option> : null}
                                    {poolList.map((item) => (
                                      <option key={item.pool_id} value={item.pool_id}>
                                        {item.configuration.name}
                                      </option>
                                    ))}
                                  </select>
                                  <button
                                    className="btn"
                                    disabled={!pool || !enabled || busy === "apply"}
                                    onClick={() => chooseApply(preset, target)}
                                    title={enabled ? undefined : "该股池使用 Python 选股方案，表单因子不参与筛选"}
                                    type="button"
                                  >
                                    应用
                                  </button>
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      ) : null}

                      {isEditor && editor ? (
                        <form
                          className="mt-3 border-t border-rule bg-[#f8fbf9] px-3 py-3"
                          onSubmit={(event) => {
                            event.preventDefault();
                            void save(factor);
                          }}
                        >
                          <div className="mb-2 flex items-center justify-between">
                            <span className="text-[11px] font-medium">{editor.presetId ? "编辑预设" : "新增预设"}</span>
                            <button className="btn btn--quiet" onClick={() => setEditor(null)} type="button">
                              取消
                            </button>
                          </div>
                          <div className="grid gap-2 sm:grid-cols-2">
                            <Field label="预设名称">
                              <input
                                className="input"
                                maxLength={40}
                                onChange={(event) => setEditor({ ...editor, name: event.target.value })}
                                required
                                value={editor.name}
                              />
                            </Field>
                            {chips.map((chip) => (
                              <Field hint={chip.required ? "必填" : "可选"} key={chip.key} label={`${chip.label}（${chip.key}）`}>
                                <input
                                  className="input mono"
                                  inputMode="decimal"
                                  onChange={(event) => setEditor({ ...editor, parameters: { ...editor.parameters, [chip.key]: event.target.value } })}
                                  placeholder={chip.required ? "显式参数" : "可留空"}
                                  step="any"
                                  type="number"
                                  value={editor.parameters[chip.key] ?? ""}
                                />
                              </Field>
                            ))}
                          </div>
                          <Field label="用途说明">
                            <textarea
                              className="input textarea"
                              maxLength={200}
                              onChange={(event) => setEditor({ ...editor, note: event.target.value })}
                              placeholder="例如：早盘常用量比条件"
                              value={editor.note}
                            />
                          </Field>
                          <div className="mt-2 flex items-center gap-2">
                            <button className="btn btn--primary" disabled={busy === "save" || editor.name.trim() === ""} type="submit">
                              {busy === "save" ? "保存中…" : "保存预设"}
                            </button>
                            <span className="text-[9px] text-muted">参数按显式值保存，不补业务默认值。</span>
                          </div>
                        </form>
                      ) : null}
                    </article>
                  );
                })}
              </div>
            )}
          </section>

          {pendingApply ? (
            <section className="sheet">
              <div className="sheet-heading">
                <h2>确认写入股池配置</h2>
              </div>
              <div className="px-4 py-3">
                <p className="text-[12px]">
                  将「{pendingApply.preset.name}」的显式参数写入「{pendingApply.pool.configuration.name}」，并启用「
                  {factorLabel(pendingApply.preset.factor_id)}」。
                </p>
                <p className="mt-1 text-[10px] text-muted">
                  应用只把当前参数复制到股池并启用该因子；后续修改预设不会反写已写入的股池参数。只影响后续接收的轮次，已接收任务的配置快照不变。使用 Python 选股方案的组合在代码中声明筛选，不会采用该表单因子。
                </p>
                <div className="mt-3 flex gap-2">
                  <button className="btn btn--primary" disabled={busy === "apply"} onClick={() => void confirmApply()} type="button">
                    {busy === "apply" ? "正在写入…" : "确认应用"}
                  </button>
                  <button className="btn" onClick={() => setPendingApply(null)} type="button">
                    取消
                  </button>
                </div>
              </div>
            </section>
          ) : null}

          <section className="sheet p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-[12px] font-semibold">选股方案</h2>
                <p className="mt-1 text-[10px] text-muted">表单因子由「按当前筛选配置」使用；Python 方案在代码中声明筛选与排序。</p>
              </div>
              <div className="flex flex-wrap gap-2">
                {data.selection_plans.length === 0 ? (
                  <span className="mono text-[9px] text-muted">无已注册方案</span>
                ) : (
                  data.selection_plans.map((plan) => (
                    <span className="border border-rule px-2 py-1 text-[10px]" key={plan.plan_id}>
                      {plan.name} <span className="mono text-[9px] text-muted">v{plan.version}</span>
                    </span>
                  ))
                )}
              </div>
            </div>
          </section>
        </div>
      ) : null}
    </>
  );
}
