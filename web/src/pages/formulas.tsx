/**
 * 公式库：列表；编辑名称、文本、参数与输出，校验后保存；试算单只证券；参数预设；被引用位置；归档。
 * 内置公式（builtin- 前缀）只读，可复制为新公式后修改。
 */
import { Copy, Plus, X } from "lucide-react";
import { useCallback, useRef, useState, type ReactNode } from "react";

import { FormulaEditor } from "@/components/formula-editor";
import { analyzeFormula } from "@/lib/formula-language";

import { newCommandKey, type ApiError } from "@/api/client";
import { api, type Definition, type EntryImpact, type InputSpec, type TrialValue } from "@/api/workbench";
import { EntryImpactPreview, EntryImpactSummary } from "@/components/entry-impact";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { NumberInput } from "@/components/ui/number-input";
import { useCommand } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { shortId } from "@/lib/format";
import { cn } from "@/lib/utils";

type Param = Definition["parameters"][number];
type Out = Definition["outputs"][number];

const PERIOD: Record<InputSpec["period"], string> = {
  day: "日线",
  "1m": "1 分钟",
  "5m": "5 分钟",
  "15m": "15 分钟",
  "30m": "30 分钟",
  "60m": "60 分钟",
};
const ADJUST: Record<InputSpec["adjustment"], string> = { none: "不复权", forward: "前复权", backward: "后复权" };

/** 输出类型说明：在类型徽标和下拉框上以悬停提示呈现，不再占一行正文。 */
const KIND_HINT: Record<Out["kind"], string> = {
  signal: "信号只取 0 或 1，可用于筛选",
  number: "数值可排序，也可用于比较阈值",
};

const isBuiltin = (d: Definition) => d.formula_id.startsWith("builtin-");

/** 新建公式的示例：示范输出、参数、引用前文输出与信号输出，可直接改写。 */
const SAMPLE = "{示例：均线金叉，可直接改写}\n快线:MA(C,FAST);\n慢线:MA(C,SLOW);\n金叉:CROSS(快线,慢线);";

function blank(): Definition {
  return {
    formula_id: newCommandKey(),
    name: "",
    text: SAMPLE,
    parameters: [
      { name: "FAST", kind: "integer", default: 5, minimum: 1, maximum: 250 },
      { name: "SLOW", kind: "integer", default: 20, minimum: 1, maximum: 250 },
    ],
    outputs: [
      { name: "快线", kind: "number" },
      { name: "慢线", kind: "number" },
      { name: "金叉", kind: "signal" },
    ],
    archived: false,
  };
}

const NEW_PARAM: Omit<Param, "name"> = { kind: "integer", default: 1, minimum: 1, maximum: 10000 };
/** 单表达式公式（末尾未命名表达式）在没有可沿用的输出名时使用的名称 */
const BARE_OUTPUT = "结果";

/**
 * 参数表跟随文本：仍被引用的保留设置，不再引用的移除，新出现的取曾用设置或默认整数参数。
 *
 * :param remembered: 按大写名索引的曾用设置，输入中途名称暂时消失后再出现时据此恢复
 * :return: 按文本首次出现顺序排列的参数表
 */
export function syncParameters(text: string, current: readonly Param[], remembered: Map<string, Param>): Param[] {
  for (const p of current) if (p.name.trim()) remembered.set(p.name.trim().toUpperCase(), p);
  return analyzeFormula(text).parameters.map((name) => {
    const old = remembered.get(name.toUpperCase());
    return old ? { ...old, name } : { name, ...NEW_PARAM };
  });
}

/**
 * 输出表跟随文本中的 `名称:` 声明：已有输出保留类型，新声明默认为数值。
 * 文本只有末尾未命名表达式时按单表达式公式处理：沿用唯一的已有输出名，否则命名为「结果」。
 *
 * :param remembered: 按大写名索引的曾用设置
 * :return: 按声明顺序排列的输出表
 */
export function syncOutputs(text: string, current: readonly Out[], remembered: Map<string, Out>): Out[] {
  for (const o of current) if (o.name.trim()) remembered.set(o.name.trim().toUpperCase(), o);
  const { outputs, bareExpression } = analyzeFormula(text);
  const only = current.length === 1 ? current[0]!.name.trim() : "";
  const names = outputs.length ? outputs : bareExpression ? [only || BARE_OUTPUT] : [];
  return names.map((name) => {
    const old = remembered.get(name.toUpperCase());
    return old ? { ...old, name } : { name, kind: "number" };
  });
}

export function FormulasPage() {
  const formulas = usePoll((s) => api.formulas({ limit: 500 }, s), []);
  const [selected, setSelected] = useState<string>();
  const [draft, setDraft] = useState<Definition>();
  const [lastSaved, setLastSaved] = useState<Definition>();
  const [query, setQuery] = useState("");
  const [showArchived, setShowArchived] = useState(false);
  const all = formulas.data?.items ?? [];
  const list = all.filter((d) => (showArchived || !d.archived) && (!query || d.name.includes(query.trim())));
  const current = draft ?? all.find((d) => d.formula_id === selected)
    ?? (lastSaved?.formula_id === selected ? lastSaved : undefined) ?? list[0];

  const open = (d: Definition) => (setDraft(undefined), setSelected(d.formula_id));
  const startNew = (from?: Definition) =>
    setDraft(from ? { ...from, formula_id: newCommandKey(), name: `${from.name} 副本`, archived: false } : blank());

  return (
    <div className="grid grid-cols-[300px_minmax(0,1fr)] items-start gap-4 px-6 py-5">
      {/* 导航栏吸顶、最多一屏高：内容少时按内容收缩，多时在栏内滚动。 */}
      <aside className="sticky top-5 flex max-h-[calc(100vh-100px)] flex-col">
      <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
        <CardHeader
          title={
            <>
              公式
              <span className="inline-grid h-[17px] min-w-[18px] place-items-center rounded-[5px] border bg-overlay/5 px-1.5 text-2xs font-medium text-muted-foreground">
                {list.length}
              </span>
            </>
          }
          hint="筛选与排序节点按输出引用公式"
          aside={
            <Button size="sm" onClick={() => startNew()}>
              <Plus />
              新建
            </Button>
          }
        />
        <div className="border-b p-2">
          <Input placeholder="按名称搜索" value={query} onChange={(e) => setQuery(e.target.value)} />
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto">
        <ul>
          {draft && (
            <li className="border-b border-border-soft bg-primary/7 px-4 py-2.5 shadow-[inset_2px_0_0_var(--primary)]">
              <span className="text-xs font-semibold">{draft.name || "未命名公式"}</span>
              <Badge tone="warn" className="ml-2">未保存</Badge>
            </li>
          )}
          {list.map((d) => {
            const on = !draft && current?.formula_id === d.formula_id;
            return (
              <li key={d.formula_id}>
                <button
                  onClick={() => open(d)}
                  aria-current={on || undefined}
                  className={cn(
                    "block w-full border-b border-border-soft px-4 py-2.5 text-left hover:bg-overlay/[.02]",
                    on && "bg-primary/7 shadow-[inset_2px_0_0_var(--primary)]",
                  )}
                >
                  <div className="flex items-center gap-1.5">
                    <span className="min-w-0 truncate text-xs font-semibold">{d.name}</span>
                    <span className="ml-auto flex gap-1">
                      {isBuiltin(d) && <Badge>内置</Badge>}
                      {d.archived && <Badge>已归档</Badge>}
                    </span>
                  </div>
                  <p className="mt-0.5 truncate text-2xs text-faint">
                    输出 {d.outputs.map((o) => o.name).join("、")}
                    {d.parameters.length ? ` · 参数 ${d.parameters.map((p) => p.name).join("、")}` : ""}
                  </p>
                </button>
              </li>
            );
          })}
        </ul>
        <Status poll={formulas} empty={query ? "没有匹配的公式" : "尚无公式"} count={list.length + (draft ? 1 : 0)} />
        </div>
        {all.some((d) => d.archived) && (
          <label className="flex flex-none items-center gap-2 border-t px-4 py-2.5 text-2xs text-faint">
            <input type="checkbox" checked={showArchived} onChange={(e) => setShowArchived(e.target.checked)} />
            显示已归档公式
          </label>
        )}
      </Card>
      </aside>

      {current ? (
        <FormulaDetail
          key={current.formula_id}
          def={current}
          isNew={!!draft}
          onCopy={() => startNew(current)}
          onCancelNew={() => setDraft(undefined)}
          onSaved={(d) => (setLastSaved(d), setDraft(undefined), setSelected(d.formula_id), formulas.refresh())}
          onArchived={formulas.refresh}
        />
      ) : (
        <Card className="grid h-64 place-items-center text-xs text-faint">{formulas.loading ? "读取中…" : "新建公式后在这里编辑与试算"}</Card>
      )}
    </div>
  );
}

function FormulaDetail({
  def,
  isNew,
  onCopy,
  onCancelNew,
  onSaved,
  onArchived,
}: {
  def: Definition;
  isNew: boolean;
  onCopy: () => void;
  onCancelNew: () => void;
  onSaved: (d: Definition) => void;
  onArchived: () => void;
}) {
  const readOnly = !isNew && (isBuiltin(def) || !!def.archived);
  const [d, setD] = useState<Definition>(def);
  const [validated, setValidated] = useState<string>();
  const [receipt, setReceipt] = useState<{ draft: string; entries: EntryImpact[] }>();
  const preview = useCallback(() => api.formulaImpact(def.formula_id), [def.formula_id]);
  const remembered = useRef({ params: new Map<string, Param>(), outs: new Map<string, Out>() });
  const save = useCommand(api.saveFormula);
  const validate = useCommand(api.validateFormula);
  const archive = useCommand(api.archiveFormula);
  // 只有指向公式文本的问题才在编辑器中定位；参数或字段问题的行列恒为 1:1，定位会误导。
  const problem = (validate.error ?? save.error)?.problem;
  const textProblem = problem && !problem.parameter && !problem.field ? problem : null;
  const snapshot = JSON.stringify(d);
  const savedDraft = receipt?.draft === snapshot;
  const dirty = !savedDraft && (isNew || snapshot !== JSON.stringify(def));
  const names = [...d.parameters.map((p) => p.name), ...d.outputs.map((o) => o.name)].map((n) => n.trim());
  const complete =
    d.name.trim() !== "" &&
    d.text.trim() !== "" &&
    d.outputs.length > 0 &&
    names.every((n) => n !== "") &&
    new Set(names).size === names.length &&
    d.parameters.every((p) => p.minimum <= p.default && p.default <= p.maximum);
  const set = (patch: Partial<Definition>) => (setD({ ...d, ...patch }), setValidated(undefined));
  const setParam = (i: number, patch: Partial<Param>) => set({ parameters: d.parameters.map((p, j) => (j === i ? { ...p, ...patch } : p)) });
  const setOut = (i: number, patch: Partial<Out>) => set({ outputs: d.outputs.map((o, j) => (j === i ? { ...o, ...patch } : o)) });

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <Card>
        <div className="flex items-start gap-4 px-[18px] pt-4 pb-3.5">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              {readOnly ? (
                <h2 className="truncate text-lg font-semibold">{d.name}</h2>
              ) : (
                <Input
                  aria-label="公式名称"
                  className="h-9 max-w-md text-[15px] font-semibold"
                  placeholder="公式名称，如 行情技术 · 放量"
                  value={d.name}
                  onChange={(e) => set({ name: e.target.value })}
                />
              )}
              {isBuiltin(def) && !isNew && <Badge>内置 · 只读</Badge>}
              {def.archived && <Badge>已归档</Badge>}
              {isNew && <Badge tone="warn">未保存</Badge>}
            </div>
            <p className="mt-1 font-mono text-2xs text-faint" title={d.formula_id}>
              {isBuiltin(d) ? d.formula_id : shortId(d.formula_id, "F-")}
            </p>
          </div>
          <div className="flex flex-none gap-1.5">
            {!isNew && (
              <Button size="sm" onClick={onCopy}>
                <Copy />
                复制为新公式
              </Button>
            )}
            {!isNew && !readOnly && (
              <Button
                size="sm"
                variant="ghost"
                disabled={archive.pending}
                onClick={async () => {
                  if (!window.confirm(`归档「${def.name}」？已引用它的修订不受影响，新修订不能再引用。`)) return;
                  if (await archive.run(def.formula_id)) onArchived();
                }}
              >
                归档
              </Button>
            )}
          </div>
        </div>

        <div className="border-t px-[18px] py-3">
          <Label>公式文本</Label>
          <FormulaEditor
            value={d.text}
            onChange={(text) =>
              set({
                text,
                parameters: syncParameters(text, d.parameters, remembered.current.params),
                outputs: syncOutputs(text, d.outputs, remembered.current.outs),
              })
            }
            readOnly={readOnly}
            problem={textProblem}
            placeholder={"均线:MA(C,N);\n放量:V>MA(V,N)*K;"}
          />
          {!readOnly && (
            <p className="mt-1.5 text-2xs text-faint">
              名称:表达式; 为输出，名称:=表达式; 为中间变量，{"{…}"} 为注释；未声明的名称自动成为参数。
            </p>
          )}
        </div>

        <div className="grid grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)] gap-4 border-t px-[18px] py-3">
          <div>
            <div className="flex items-center justify-between">
              <Label>参数</Label>
              <span className="text-2xs text-faint">由文本自动识别</span>
            </div>
            {d.parameters.length ? (
              // 表头与数据行共用一套栅格（subgrid），数值右对齐；名称列不给 1fr，整块靠左收拢。
              <div className="mt-2 grid grid-cols-[132px_56px_64px_64px_64px] items-center gap-x-2">
                <div className="col-span-full grid grid-cols-subgrid border-b border-border pb-1 text-2xs text-faint">
                  <span>名称</span>
                  <span>类型</span>
                  <span className="text-right">默认</span>
                  <span className="text-right">最小</span>
                  <span className="text-right">最大</span>
                </div>
                {d.parameters.map((p, i) => (
                  <div key={p.name.toUpperCase()} className="col-span-full grid grid-cols-subgrid items-center border-b border-border-soft">
                    <ParamRow p={p} readOnly={readOnly} onChange={(patch) => setParam(i, patch)} />
                  </div>
                ))}
              </div>
            ) : (
              <p className="mt-2 text-2xs text-faint">文本未引用参数</p>
            )}
          </div>
          <div>
            <div className="flex items-center justify-between">
              <Label>输出</Label>
              <span className="text-2xs text-faint">由文本自动识别</span>
            </div>
            {d.outputs.length ? (
              <div className="mt-2 grid grid-cols-[160px_64px] items-center gap-x-2">
                <div className="col-span-full grid grid-cols-subgrid border-b border-border pb-1 text-2xs text-faint">
                  <span>名称</span>
                  <span>类型</span>
                </div>
                {d.outputs.map((o, i) => (
                  <div key={o.name.toUpperCase()} className="col-span-full grid grid-cols-subgrid items-center border-b border-border-soft">
                    <OutRow o={o} readOnly={readOnly} onChange={(patch) => setOut(i, patch)} />
                  </div>
                ))}
              </div>
            ) : (
              <p className="mt-2 text-2xs text-warn-fg">至少需要一个输出：写成 名称:表达式; 或在末尾写一个未命名表达式</p>
            )}
          </div>
        </div>

        {!readOnly && (
          <div className="flex items-center gap-2 border-t px-[18px] py-3">
            {validated === snapshot && <Badge tone="ok">校验通过</Badge>}
            {!complete && <span className="text-2xs text-warn-fg">需要公式名称、文本和至少一个输出，参数默认值需在范围内</span>}
            <ErrorLine error={validate.error ?? save.error} className="min-w-0 flex-1" />
            <div className="ml-auto flex gap-2">
              {isNew ? (
                <Button variant="ghost" onClick={onCancelNew}>
                  放弃
                </Button>
              ) : (
                <Button variant="ghost" disabled={!dirty} onClick={() => (setD(def), setValidated(undefined))}>
                  还原
                </Button>
              )}
              <Button
                disabled={!complete || validate.pending}
                onClick={async () => {
                  const r = await validate.run(d);
                  if (r?.valid) setValidated(snapshot);
                }}
              >
                {validate.pending ? "校验中…" : "校验"}
              </Button>
              <Button
                variant="primary"
                disabled={!complete || !dirty || save.pending}
                onClick={async () => {
                  const saved = await save.run(d);
                  if (saved) {
                    setReceipt({ draft: snapshot, entries: saved.affected_entries });
                    onSaved(saved.definition);
                  }
                }}
              >
                {save.pending ? "保存中…" : save.uncertain ? "按原身份重试" : "保存公式"}
              </Button>
            </div>
          </div>
        )}
        {savedDraft && receipt && <EntryImpactSummary entries={receipt.entries} saved />}
        {dirty && !isNew && !readOnly && <EntryImpactPreview load={preview} />}
      </Card>

      <TrialCard def={d} />

      {/* 预设与引用上下排列、各占整宽：两者高度无关，并排只会留出参差空白。 */}
      {!isNew && (
        <>
          <PresetsCard def={def} readOnly={!!def.archived} />
          <ReferencesCard formulaId={def.formula_id} />
        </>
      )}
    </div>
  );
}

function ParamRow({ p, readOnly, onChange }: { p: Param; readOnly: boolean; onChange: (patch: Partial<Param>) => void }) {
  // 只读时显示纯文本：禁用态输入框透明度过低，读不清。
  if (readOnly)
    return (
      <>
        <span className="flex h-8 items-center font-mono text-xs text-body">{p.name}</span>
        <span className="flex h-8 items-center text-xs text-body">{p.kind === "integer" ? "整数" : "小数"}</span>
        <span className="flex h-8 items-center justify-end font-mono text-xs text-body tabular-nums">{p.default}</span>
        <span className="flex h-8 items-center justify-end font-mono text-xs text-body tabular-nums">{p.minimum}</span>
        <span className="flex h-8 items-center justify-end font-mono text-xs text-body tabular-nums">{p.maximum}</span>
      </>
    );
  const num = (k: "default" | "minimum" | "maximum") => (
    <NumberInput aria-label={k} className="text-right" value={p[k]} integer={p.kind === "integer"} onChange={(v) => onChange({ [k]: v })} />
  );
  return (
    <>
      <span className="flex h-8 items-center truncate font-mono text-xs text-syntax-parameter" title={p.name}>
        {p.name}
      </span>
      <select
        aria-label="参数类型"
        disabled={readOnly}
        className="h-8 rounded-md border border-input bg-inset px-1.5 text-xs disabled:opacity-45"
        value={p.kind}
        onChange={(e) => onChange({ kind: e.target.value as Param["kind"] })}
      >
        <option value="integer">整数</option>
        <option value="number">小数</option>
      </select>
      {num("default")}
      {num("minimum")}
      {num("maximum")}
    </>
  );
}

function OutRow({ o, readOnly, onChange }: { o: Out; readOnly: boolean; onChange: (patch: Partial<Out>) => void }) {
  if (readOnly)
    return (
      <>
        {/* 名称与类型各占一列，和表头共用栅格，避免徽标紧跟名称导致与「类型」列错位。 */}
        <span className="flex h-8 items-center truncate font-mono text-xs text-body" title={o.name}>
          {o.name}
        </span>
        <span className="flex h-8 items-center" title={KIND_HINT[o.kind]}>
          <Badge tone={o.kind === "signal" ? "live" : "mute"}>{o.kind === "signal" ? "信号" : "数值"}</Badge>
        </span>
      </>
    );
  return (
    <>
      <span className="flex h-8 items-center truncate font-mono text-xs font-semibold text-syntax-output" title={o.name}>
        {o.name}
      </span>
      <select
        aria-label="输出类型"
        title={KIND_HINT[o.kind]}
        disabled={readOnly}
        className="h-8 rounded-md border border-input bg-inset px-1.5 text-xs disabled:opacity-45"
        value={o.kind}
        onChange={(e) => onChange({ kind: e.target.value as Out["kind"] })}
      >
        <option value="number">数值</option>
        <option value="signal">信号</option>
      </select>
    </>
  );
}

/** 数字输入：编辑中保留原文，失焦或合法时才写回，避免输入“1.”时被吞掉。 */
function TrialCard({ def }: { def: Definition }) {
  const [output, setOutput] = useState(def.outputs[0]?.name ?? "");
  const [market, setMarket] = useState<"SH" | "SZ">("SH");
  const [code, setCode] = useState("");
  const [inputs, setInputs] = useState<InputSpec>({ period: "day", adjustment: "none", include_in_progress: false, window: 120 });
  const [params, setParams] = useState<Record<string, number>>({});
  const [result, setResult] = useState<TrialValue>();
  const trial = useCommand(api.trialFormula);
  const outName = def.outputs.some((o) => o.name === output) ? output : def.outputs[0]?.name ?? "";
  const valid = /^\d{6}$/.test(code) && outName !== "" && inputs.window >= 1;
  const kind = def.outputs.find((o) => o.name === outName)?.kind;

  const sel = "h-8 rounded-md border border-input bg-inset px-1.5 text-xs";
  return (
    <Card>
      <CardHeader title="试算" hint="用当前编辑内容（未保存也可）对一只证券算一次，不影响任何工作流" />
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          const parameters = Object.fromEntries(def.parameters.map((p) => [p.name, params[p.name] ?? p.default]));
          const r = await trial.run({
            definition: def,
            use: { formula_id: def.formula_id, outputs: [outName], parameters, inputs },
            subject: { market, code },
          });
          if (r) setResult(r);
        }}
      >
        <div className="flex flex-col gap-3 px-4 py-3">
        {/* 输入框按内容定宽、可换行；不让某一列吃掉整行剩余宽度。 */}
        <div className="flex flex-wrap items-end gap-x-3 gap-y-2.5">
          <Field label="证券">
            <span className="flex w-40">
              <select className={cn(sel, "w-[58px] flex-none rounded-r-none border-r-0")} value={market} onChange={(e) => setMarket(e.target.value as "SH" | "SZ")}>
                <option value="SH">SH</option>
                <option value="SZ">SZ</option>
              </select>
              <Input className="min-w-0 flex-1 rounded-l-none font-mono" placeholder="600519" value={code} onChange={(e) => setCode(e.target.value.trim())} />
            </span>
          </Field>
          <Field label="输出">
            <select className={cn(sel, "w-40")} value={outName} onChange={(e) => setOutput(e.target.value)}>
              {def.outputs.map((o) => (
                <option key={o.name} value={o.name}>
                  {o.name || "（未命名）"} · {o.kind === "signal" ? "信号" : "数值"}
                </option>
              ))}
            </select>
          </Field>
          <Field label="周期">
            <select className={cn(sel, "w-24")} value={inputs.period} onChange={(e) => setInputs({ ...inputs, period: e.target.value as InputSpec["period"] })}>
              {(Object.keys(PERIOD) as InputSpec["period"][]).map((k) => (
                <option key={k} value={k}>
                  {PERIOD[k]}
                </option>
              ))}
            </select>
          </Field>
          <Field label="复权">
            <select className={cn(sel, "w-24")} value={inputs.adjustment} onChange={(e) => setInputs({ ...inputs, adjustment: e.target.value as InputSpec["adjustment"] })}>
              {(Object.keys(ADJUST) as InputSpec["adjustment"][]).map((k) => (
                <option key={k} value={k}>
                  {ADJUST[k]}
                </option>
              ))}
            </select>
          </Field>
          <Field label="窗口（根）">
            <span className="w-20">
              <NumberInput integer value={inputs.window} onChange={(v) => setInputs({ ...inputs, window: v })} />
            </span>
          </Field>
          <label className="flex h-8 items-center gap-2 text-2xs text-faint">
            <input type="checkbox" checked={inputs.include_in_progress} onChange={(e) => setInputs({ ...inputs, include_in_progress: e.target.checked })} />
            含未完成的当前 K 线
          </label>
        </div>
        {/* 参数与上方同为「标签在上」，范围并入标签，避免两种排版混排。 */}
        {!!def.parameters.length && (
          <div className="flex flex-wrap items-end gap-x-3 gap-y-2.5 border-t border-border-soft pt-3">
            {def.parameters.map((p) => (
              <Field
                key={p.name}
                label={
                  <>
                    <span className="font-mono text-body">{p.name || "?"}</span>
                    <span className="ml-1.5">
                      {p.minimum}–{p.maximum}
                    </span>
                  </>
                }
              >
                <span className="w-24">
                  <NumberInput integer={p.kind === "integer"} value={params[p.name] ?? p.default} onChange={(v) => setParams({ ...params, [p.name]: v })} />
                </span>
              </Field>
            ))}
          </div>
        )}
        </div>
        {/* 固定结果栏：左侧结果/错误/提示，右侧按钮，与详情卡底栏同构。 */}
        <div className="flex min-h-[52px] items-center gap-3 border-t px-4 py-2.5">
          {trial.error ? (
            <ErrorLine error={trial.error} className="min-w-0 flex-1" />
          ) : !result ? (
            <span className="min-w-0 flex-1 text-2xs text-faint">{valid ? "点击试算查看结果" : "填写 6 位证券代码后试算"}</span>
          ) : (
            <div className="flex min-w-0 flex-1 items-baseline gap-2">
              <span className="text-2xs text-faint">
                {market}
                {code} · {outName}
              </span>
              <b className="font-mono text-[17px] font-semibold">
                {kind === "signal" ? (result.outputs[result.use.outputs[0]] ? "1 · 触发" : "0 · 未触发") : result.outputs[result.use.outputs[0]]}
              </b>
              <span className="truncate text-2xs text-faint">
                输入 {result.inputs.map((s) => `${s.source} ${s.trading_date}`).join("；") || "—"}
              </span>
            </div>
          )}
          <Button type="submit" variant="primary" className="flex-none" disabled={!valid || trial.pending}>
            {trial.pending ? "试算中…" : "试算"}
          </Button>
        </div>
      </form>
    </Card>
  );
}

function PresetsCard({ def, readOnly }: { def: Definition; readOnly: boolean }) {
  const presets = usePoll((s) => api.presets(def.formula_id, { limit: 100 }, s), [def.formula_id]);
  const save = useCommand(api.savePreset);
  const remove = useCommand(api.deletePreset);
  const [name, setName] = useState("");
  const [values, setValues] = useState<Record<string, number>>({});
  const list = presets.data?.items ?? [];

  return (
    <Card>
      <CardHeader title="参数预设" hint="节点引用时可直接选用的参数组合" />
      <ul>
        {list.map((p) => (
          <li key={p.preset_id} className="flex items-center gap-2 border-b border-border-soft px-4 py-2">
            <span className="text-xs font-medium">{p.name}</span>
            <span className="min-w-0 flex-1 truncate font-mono text-2xs text-faint">
              {Object.entries(p.parameters as Record<string, unknown>)
                .map(([k, v]) => `${k}=${v}`)
                .join(" ")}
            </span>
            {!readOnly && (
              <RemoveButton
                label="删除预设"
                onClick={async () => {
                  if (window.confirm(`删除预设「${p.name}」？`) && (await remove.run(def.formula_id, p.preset_id))) presets.refresh();
                }}
              />
            )}
          </li>
        ))}
      </ul>
      <Status compact poll={presets} empty={readOnly || !def.parameters.length ? "尚无预设" : "尚无预设 · 在下方填写名称与参数后新增"} count={list.length} />
      {!readOnly && def.parameters.length > 0 && (
        <form
          className="flex flex-wrap items-end gap-2 border-t px-4 py-3"
          onSubmit={async (e) => {
            e.preventDefault();
            const parameters = Object.fromEntries(def.parameters.map((p) => [p.name, values[p.name] ?? p.default]));
            const r = await save.run({ preset_id: newCommandKey(), formula_id: def.formula_id, name: name.trim(), parameters });
            if (r) (setName(""), setValues({}), presets.refresh());
          }}
        >
          <Field label="预设名称">
            <Input className="w-32" value={name} onChange={(e) => setName(e.target.value)} placeholder="如 短线" />
          </Field>
          {def.parameters.map((p) => (
            <Field key={p.name} label={p.name}>
              <span className="w-16">
                <NumberInput integer={p.kind === "integer"} value={values[p.name] ?? p.default} onChange={(v) => setValues({ ...values, [p.name]: v })} />
              </span>
            </Field>
          ))}
          <Button type="submit" disabled={!name.trim() || save.pending}>
            {save.pending ? "保存中…" : "新增预设"}
          </Button>
        </form>
      )}
      <ErrorLine error={save.error ?? remove.error} className="mx-4 mb-3" />
    </Card>
  );
}

function ReferencesCard({ formulaId }: { formulaId: string }) {
  const refs = usePoll((s) => api.references(formulaId, { limit: 100 }, s), [formulaId]);
  const workflows = usePoll((s) => api.workflows({ limit: 200 }, s), []);
  const list = refs.data?.items ?? [];
  const wfName = (id: string) => workflows.data?.items.find((w) => w.workflow_id === id)?.name ?? shortId(id, "W-");
  return (
    <Card>
      <CardHeader title="引用" hint="哪些工作流修订的哪个节点在用这个公式" />
      <ul>
        {list.map((r, i) => (
          <li key={i} className="flex items-center gap-2 border-b border-border-soft px-4 py-2 text-xs">
            <a href={`#/workflows/${r.workflow_id}`} className="font-medium text-info hover:underline">
              {wfName(r.workflow_id)}
            </a>
            <span className="font-mono text-2xs text-faint">
              {shortId(r.revision_id, "r-")} · {r.node_id}
            </span>
            <span className="ml-auto text-2xs text-muted-foreground">
              {r.use.outputs.join("、")} · {PERIOD[r.use.inputs.period]} · {r.context === "candidate" ? "候选" : "持仓"}
            </span>
          </li>
        ))}
      </ul>
      <Status compact poll={refs} empty="暂无工作流引用" count={list.length} />
    </Card>
  );
}

function RemoveButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button type="button" aria-label={label} onClick={onClick} className="grid size-6 place-items-center rounded-md text-faint hover:bg-overlay/5 hover:text-foreground">
      <X className="size-3.5" />
    </button>
  );
}

function Label({ children }: { children: ReactNode }) {
  return <span className="text-xs font-semibold text-body">{children}</span>;
}

function Field({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <label className="flex min-w-0 flex-col gap-1">
      <span className="text-2xs text-faint">{label}</span>
      {children}
    </label>
  );
}

function Status({ poll, empty, count, compact }: { poll: { error: ApiError | undefined; loading: boolean }; empty: string; count: number | undefined; compact?: boolean }) {
  if (count) return null;
  const text: ReactNode = poll.loading ? "读取中…" : poll.error ? <span className="text-warn-fg">{poll.error.problem.message}</span> : empty;
  // compact：卡片内的次要空状态，一行靠左，不用大块居中留白撑高卡片。
  return <p className={cn("px-4 text-2xs text-faint", compact ? "py-3" : "py-5 text-center")}>{text}</p>;
}

function ErrorLine({ error, className }: { error: ApiError | undefined; className?: string }) {
  if (!error) return null;
  const where = [error.problem.line && `第 ${error.problem.line} 行`, error.problem.column && `第 ${error.problem.column} 列`].filter(Boolean).join("");
  return (
    <p role="alert" className={cn("rounded-md border border-destructive/35 bg-destructive/12 px-3 py-2 text-2xs text-fail-fg", className)}>
      {error.problem.code === "commit_unknown" ? "未收到回应，结果未知。再次操作会沿用同一身份。" : `${where ? `${where}：` : ""}${error.problem.message}`}
    </p>
  );
}
