import { useEffect, useState } from "react";

import { formulaRequest, type Formula, type FormulaDefinition, type FormulaPage, type FormulaParameter, type FormulaPreset, type FormulaReference, type FormulaResult } from "./formulas";

const emptyDefinition = (): FormulaDefinition => ({ name: "", source: "", parameters: [], outputs: [{ name: "结果", kind: "number" }] });
const inputClass = "border border-rule bg-panel p-2";

export default function FormulaLibrary() {
  const [page, setPage] = useState<FormulaPage>();
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<Formula>();
  const [formulaId, setFormulaId] = useState<string>(() => crypto.randomUUID());
  const [definition, setDefinition] = useState<FormulaDefinition>(emptyDefinition);
  const [output, setOutput] = useState("结果");
  const [parameters, setParameters] = useState<Record<string, number>>({});
  const [result, setResult] = useState<FormulaResult>();
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [archived, setArchived] = useState(false);
  const [presets, setPresets] = useState<FormulaPreset[]>([]);
  const [presetName, setPresetName] = useState("");
  const [references, setReferences] = useState<FormulaReference[]>();
  const dirty = !selected || JSON.stringify(selected.definition) !== JSON.stringify(definition);

  async function act(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    setMessage("");
    try { await action(); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "操作失败，请重试。"); }
    finally { setBusy(false); }
  }

  async function reload(start = offset, archiveFilter = archived) {
    const value = await formulaRequest<FormulaPage>(`?offset=${start}&limit=20&archived=${archiveFilter}`);
    setPage(value);
    setOffset(start);
  }

  useEffect(() => { void act(() => reload(0)); }, []);

  useEffect(() => {
    if (!selected) return;
    let current = true;
    formulaRequest<FormulaPreset[]>(`/${selected.formula_id}/presets`).then(value => { if (current) setPresets(value); }).catch(reason => { if (current) setError(reason instanceof Error ? reason.message : "预设读取失败。"); });
    return () => { current = false; };
  }, [selected?.formula_id]);

  function edit(next: FormulaDefinition) {
    setDefinition(next);
    setResult(undefined);
    setMessage("");
  }

  function select(formula?: Formula) {
    const next = formula?.definition ?? emptyDefinition();
    setSelected(formula);
    setFormulaId(formula?.formula_id ?? crypto.randomUUID());
    setDefinition(next);
    setParameters({});
    setOutput(next.outputs[0]?.name ?? "");
    setResult(undefined);
    setMessage("");
    setError("");
    setPresets([]);
    setReferences(undefined);
    setPresetName("");
  }

  function changeParameter(index: number, change: Partial<FormulaParameter>) {
    edit({ ...definition, parameters: definition.parameters.map((parameter, i) => i === index ? { ...parameter, ...change } : parameter) });
    setParameters({});
  }

  async function save() {
    const formula = await formulaRequest<Formula>(`/${formulaId}`, "PUT", definition);
    setSelected(formula);
    setMessage("当前定义已保存。");
    await reload();
  }

  async function trial() {
    setResult(undefined);
    setResult(await formulaRequest<FormulaResult>("/trial", "POST", { definition, output, parameters: Object.fromEntries(definition.parameters.map(parameter => [parameter.name, parameters[parameter.name] ?? parameter.default])) }));
  }

  async function importText(file: File) {
    if (file.size > 80000) throw new Error("公式文本过长，最多支持 20000 个字符。");
    const buffer = await new Promise<ArrayBuffer>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => reader.result instanceof ArrayBuffer ? resolve(reader.result) : reject(new Error("文件读取失败。"));
      reader.onerror = () => reject(new Error("文件读取失败。"));
      reader.readAsArrayBuffer(file);
    });
    let source: string;
    try { source = new TextDecoder("utf-8", { fatal: true }).decode(buffer); }
    catch { throw new Error("仅支持可读 UTF-8 公式文本，不支持加密或二进制文件。"); }
    if (/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(source)) throw new Error("仅支持可读公式文本，不支持二进制文件。");
    if (source.length > 20000) throw new Error("公式文本过长，最多支持 20000 个字符。");
    edit({ ...definition, source });
    setMessage("文本已导入草稿，请检查参数和输出后校验。");
  }

  async function savePreset() {
    const actual = Object.fromEntries(definition.parameters.map(parameter => [parameter.name, parameters[parameter.name] ?? parameter.default]));
    await formulaRequest(`/${formulaId}/presets/${encodeURIComponent(presetName.trim())}`, "PUT", { parameters: actual });
    setPresets(await formulaRequest<FormulaPreset[]>(`/${formulaId}/presets`));
    setMessage("预设已保存；已应用的参数副本不受影响。");
  }

  return <section aria-label="公式库" className="grid gap-5 md:grid-cols-[1fr_3fr]">
    <aside className="sheet p-4">
      <h2 className="text-lg">公式库（{page?.total ?? "—"}）</h2>
      <div className="my-3 flex gap-3"><button disabled={busy} onClick={() => select()}>新建公式</button><button disabled={busy} onClick={() => void act(() => reload())}>刷新公式</button></div>
      <label className="block my-3"><input type="checkbox" checked={archived} disabled={busy} onChange={event => { setArchived(event.target.checked); void act(() => reload(0, event.target.checked)); }} />查看已归档公式</label>
      {!page && !error && <p role="status">正在加载公式…</p>}
      {page?.total === 0 && <p>尚无公式</p>}
      {page?.items.map(formula => <button key={formula.formula_id} disabled={busy} className="my-2 block w-full border border-rule p-2 text-left" onClick={() => select(formula)}>{formula.definition.name}</button>)}
      {page && <><p className="my-3 text-xs text-muted">更新时间：{new Date(page.updated_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })}（北京时间）</p><button disabled={busy || offset === 0} onClick={() => void act(() => reload(offset - 20))}>上一页</button><button className="ml-4" disabled={busy || offset + 20 >= page.total} onClick={() => void act(() => reload(offset + 20))}>下一页</button></>}
    </aside>
    <div className="sheet grid gap-4 p-5">
      <h2 className="text-lg">{dirty ? "公式草稿（未保存）" : "当前已保存定义"}</h2>
      <p className="text-sm text-muted">支持中文变量、花括号注释、:= 中间变量、: 命名输出、末尾单表达式、四则运算、比较和 AND / OR / NOT。当前支持常量与参数；行情、持仓输入和函数尚未接入。试算不提交交易。</p>
      {error && <p role="alert" className="text-red">{error}</p>}
      {message && <p role="status">{message}</p>}
      <fieldset disabled={busy} className="grid gap-4">
        <label>导入 UTF-8 文本<input type="file" accept=".txt,.tdx,text/plain" onChange={event => { const file = event.target.files?.[0]; if (file) void act(() => importText(file)); event.target.value = ""; }} /></label>
        <label className="grid gap-1">公式名称<input className={inputClass} value={definition.name} maxLength={100} onChange={event => edit({ ...definition, name: event.target.value })} /></label>
        <label className="grid gap-1">公式文本<textarea className={`${inputClass} min-h-40 font-mono`} value={definition.source} maxLength={20000} onChange={event => edit({ ...definition, source: event.target.value })} /></label>
        <section aria-label="参数声明" className="grid gap-2">
          <h3>参数声明（上下界均包含等号）</h3>
          {definition.parameters.map((parameter, index) => <div key={index} className="flex flex-wrap gap-2">
            <label>名称<input aria-label={`参数名 ${index + 1}`} className={`${inputClass} w-24`} value={parameter.name} onChange={event => changeParameter(index, { name: event.target.value })} /></label>
            <label>类型<select aria-label={`参数类型 ${index + 1}`} className={inputClass} value={parameter.type} onChange={event => changeParameter(index, { type: event.target.value as FormulaParameter["type"] })}><option value="integer">整数</option><option value="number">数值</option></select></label>
            {(["default", "minimum", "maximum"] as const).map((key, i) => <label key={key}>{["默认值", "最小值", "最大值"][i]}<input aria-label={`${["默认值", "最小值", "最大值"][i]} ${index + 1}`} className={`${inputClass} w-24`} type="number" step="any" value={parameter[key]} onChange={event => changeParameter(index, { [key]: Number(event.target.value) })} /></label>)}
            <button onClick={() => { edit({ ...definition, parameters: definition.parameters.filter((_, i) => i !== index) }); setParameters({}); }}>移除参数 {index + 1}</button>
          </div>)}
          <button className="justify-self-start" onClick={() => edit({ ...definition, parameters: [...definition.parameters, { name: "", type: "integer", default: 1, minimum: 1, maximum: 100 }] })}>添加参数</button>
        </section>
        <section aria-label="输出声明" className="grid gap-2">
          <h3>输出声明</h3>
          {definition.outputs.map((item, index) => <div key={index} className="flex flex-wrap gap-2">
            <label>名称<input aria-label={`输出名 ${index + 1}`} className={inputClass} value={item.name} onChange={event => { edit({ ...definition, outputs: definition.outputs.map((existing, i) => i === index ? { ...existing, name: event.target.value } : existing) }); if (output === item.name) setOutput(event.target.value); }} /></label>
            <label>类型<select aria-label={`输出类型 ${index + 1}`} className={inputClass} value={item.kind} onChange={event => edit({ ...definition, outputs: definition.outputs.map((existing, i) => i === index ? { ...existing, kind: event.target.value as "number" | "signal" } : existing) })}><option value="number">数值</option><option value="signal">信号（0/1）</option></select></label>
            <button onClick={() => { edit({ ...definition, outputs: definition.outputs.filter((_, i) => i !== index) }); if (output === item.name) setOutput(""); }}>移除输出 {index + 1}</button>
          </div>)}
          <button className="justify-self-start" onClick={() => edit({ ...definition, outputs: [...definition.outputs, { name: "", kind: "number" }] })}>添加输出</button>
        </section>
        <div className="flex gap-4"><button onClick={() => void act(async () => { await formulaRequest("/validate", "POST", definition); setMessage("整份公式校验通过。"); })}>校验草稿</button><button disabled={!definition.name.trim() || !definition.source.trim()} onClick={() => void act(save)}>保存当前定义</button></div>
        <section aria-label="公式试算" className="grid gap-3 border-t border-rule pt-4">
          <h3>单对象常量试算</h3>
          <label>试算输出<select className={`${inputClass} ml-2`} value={output} onChange={event => { setOutput(event.target.value); setResult(undefined); }}><option value="">请选择一个输出</option>{definition.outputs.filter(item => item.name).map((item, index) => <option key={index} value={item.name}>{item.name}（{item.kind === "signal" ? "信号" : "数值"}）</option>)}</select></label>
          {definition.parameters.filter(parameter => parameter.name).map((parameter, index) => <label key={index}>{parameter.name}<input aria-label={`实际参数 ${parameter.name}`} className={`${inputClass} ml-2`} type="number" step={parameter.type === "integer" ? 1 : "any"} value={parameters[parameter.name] ?? parameter.default} onChange={event => { setParameters({ ...parameters, [parameter.name]: Number(event.target.value) }); setResult(undefined); }} /></label>)}
          <button className="justify-self-start" disabled={!output} onClick={() => void act(trial)}>试算草稿</button>
          {result && <div role="status"><p>{result.kind === "signal" ? "信号" : "数值"}：{result.value}</p><p className="text-sm">输出：{result.output} · 实际参数：{JSON.stringify(result.parameters)}</p></div>}
        </section>
        {selected && <section aria-label="公式预设与引用" className="grid gap-3 border-t border-rule pt-4">
          <h3>参数预设</h3><p className="text-sm text-muted">预设保存当前实际参数；应用时复制，后续修改不回写节点。先保存当前定义才能管理预设。</p>
          {presets.map(preset => <div key={preset.name}><span>{preset.name}：{JSON.stringify(preset.parameters)}</span><button className="ml-3" disabled={dirty} onClick={() => void act(async () => { setParameters(await formulaRequest<Record<string, number>>(`/${formulaId}/presets/${encodeURIComponent(preset.name)}/parameters`)); setResult(undefined); setMessage("预设参数已复制。"); })}>应用预设 {preset.name}</button></div>)}
          {presets.length === 0 && <p>暂无参数预设。</p>}
          <label>预设名称<input className={`${inputClass} ml-2`} value={presetName} maxLength={100} onChange={event => setPresetName(event.target.value)} /></label>
          <button className="justify-self-start" disabled={dirty || !presetName.trim()} onClick={() => void act(savePreset)}>保存预设</button>
          <button className="justify-self-start" onClick={() => void act(async () => setReferences(await formulaRequest<FormulaReference[]>(`/${formulaId}/references`)))}>查询引用位置</button>
          {references?.length === 0 && <p>暂无已保存工作流引用。</p>}
          {references?.map((reference, index) => <p key={index}>工作流 {reference.workflow_id} · 节点 {reference.node_id} · {reference.field}</p>)}
          <p className="text-sm text-muted">归档保留定义、参数预设及引用身份，可随时恢复。</p>
          <button className="justify-self-start" disabled={dirty} onClick={() => void act(async () => { setSelected(await formulaRequest<Formula>(`/${formulaId}`, "PATCH", { archived: !selected.archived })); await reload(); })}>{selected.archived ? "恢复公式" : "归档公式"}</button>
        </section>}
      </fieldset>
    </div>
  </section>;
}
