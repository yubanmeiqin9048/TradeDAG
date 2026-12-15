/**
 * 公式库工作区：
 * - 左栏公式分类与搜索列表（带驻留反馈的 `RefreshButton` 与未保存切换保护）；
 * - 右栏公式文本编辑器（支持从「语法速查」点击直接插入光标）、参数与输出识别、多输出试算、预设与引用；
 * - 支持 `Ctrl+S` 快捷保存、`Ctrl+Enter` 快捷运行试算。
 */
import {
  Archive,
  BookOpen,
  CheckCircle2,
  Code2,
  Copy,
  FileCode2,
  Info,
  MoreHorizontal,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Sparkles,
  X,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { newCommandKey } from "@/api/client";
import { api, type Definition, type EntryImpact, type Preset } from "@/api/resources";
import { CountBadge } from "@/components/ui/count-badge";
import { EntryImpactPreview, EntryImpactSummary } from "@/components/entry-impact";
import { FormulaEditor, type FormulaEditorHandle } from "@/components/formula-editor";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { CopyableId } from "@/components/ui/copy-button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NumberInput } from "@/components/ui/number-input";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useAction } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { navigateHash, useRoute } from "@/hooks/use-route";
import { useUnsavedGuard } from "@/hooks/use-unsaved-guard";
import { useVisibleOnce } from "@/hooks/use-visible-once";
import { shortId } from "@/lib/format";
import { analyzeFormula } from "@/lib/formula-language";
import { cn } from "@/lib/utils";

import { FormulaErrorBanner, PresetsCard, ReferencesCard } from "./formulas/presets-and-refs";
import { SyntaxReferencePopover } from "./formulas/syntax-popover";
import { TrialCard, type TrialCardHandle } from "./formulas/trial-card";

type Param = Definition["parameters"][number];
type Out = Definition["outputs"][number];
type FilterKey = "active" | "custom" | "builtin" | "archived";

const FILTERS: FilterKey[] = ["active", "custom", "builtin", "archived"];

const FILTER_META: Record<FilterKey, { label: string; icon: LucideIcon; hint: string }> = {
  active: { label: "可用", icon: Code2, hint: "全部可用公式（自定义与内置模板）" },
  custom: { label: "自定义", icon: Sparkles, hint: "可编辑文本、参数与预设" },
  builtin: { label: "内置", icon: BookOpen, hint: "只读模板 · 可复制后改写" },
  archived: { label: "已归档", icon: Archive, hint: "新修订不可再引用" },
};

const KIND_HINT: Record<Out["kind"], string> = {
  signal: "信号只取 0 或 1，可用于筛选节点判断条件",
  number: "数值可用于排序节点，也可用于比较阈值",
};

const KIND_USAGE: Record<Out["kind"], string> = {
  signal: "0 / 1 筛选",
  number: "排序 / 阈值",
};

const isBuiltin = (d: Definition) => d.formula_id.startsWith("builtin-");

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
const BARE_OUTPUT = "结果";

export function syncParameters(text: string, current: readonly Param[], remembered: Map<string, Param>): Param[] {
  for (const p of current) if (p.name.trim()) remembered.set(p.name.trim().toUpperCase(), p);
  return analyzeFormula(text).parameters.map((name) => {
    const old = remembered.get(name.toUpperCase());
    return old ? { ...old, name } : { name, ...NEW_PARAM };
  });
}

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

function validationReason(d: Definition, outputIssue: string | null): string | null {
  if (!d.name.trim()) return "请先填写公式名称";
  if (!d.text.trim()) return "请先填写公式文本";
  if (outputIssue) return outputIssue;
  const names = [...d.parameters.map((p) => p.name), ...d.outputs.map((o) => o.name)].map((n) => n.trim());
  if (names.some((n) => n === "")) return "参数与输出名称不能为空";
  if (new Set(names).size !== names.length) return "参数与输出名称不能重复";
  const badParam = d.parameters.find((p) => p.minimum > p.default || p.default > p.maximum);
  if (badParam) {
    return `参数「${badParam.name}」默认值需在 ${badParam.minimum}–${badParam.maximum} 范围内`;
  }
  return null;
}

function matchesFilter(d: Definition, filter: FilterKey): boolean {
  if (filter === "archived") return !!d.archived;
  if (d.archived) return false;
  if (filter === "custom") return !isBuiltin(d);
  if (filter === "builtin") return isBuiltin(d);
  return true;
}

type PendingLeaveAction =
  | { kind: "open"; def: Definition }
  | { kind: "new"; from?: Definition }
  | { kind: "cancel-new" };

export function FormulasPage({ formulaId }: { formulaId?: string } = {}) {
  const route = useRoute();
  const routedId = formulaId ?? route.formulaId;
  const formulas = usePoll((s) => api.formulas({ limit: 500 }, s), [], { topics: ["formulas"] });
  const [filter, setFilter] = useState<FilterKey>("active");
  const [selected, setSelected] = useState<string | undefined>(routedId);
  const [draft, setDraft] = useState<Definition>();
  const [lastSaved, setLastSaved] = useState<Definition>();
  const [query, setQuery] = useState("");
  const [detailDirty, setDetailDirty] = useState(false);
  const [pendingLeave, setPendingLeave] = useState<PendingLeaveAction | null>(null);
  const [detailEpoch, setDetailEpoch] = useState(0);
  const releaseGuard = useUnsavedGuard(detailDirty, "公式库", () => {
    setDetailDirty(false);
    setDraft(undefined);
    setDetailEpoch((value) => value + 1);
  });

  useEffect(() => {
    setSelected(routedId);
  }, [routedId]);

  const all = formulas.data?.items ?? [];
  const counts = useMemo(() => {
    let active = 0;
    let custom = 0;
    let builtin = 0;
    let archived = 0;
    for (const d of all) {
      if (d.archived) {
        archived += 1;
      } else {
        active += 1;
        if (isBuiltin(d)) builtin += 1;
        else custom += 1;
      }
    }
    return { active, custom, builtin, archived };
  }, [all]);

  const keyword = query.trim().toLowerCase();
  const list = useMemo(
    () =>
      all.filter((d) => {
        if (!matchesFilter(d, filter)) return false;
        if (!keyword) return true;
        const hay = [
          d.name,
          d.formula_id,
          ...d.outputs.map((o) => o.name),
          ...d.parameters.map((p) => p.name),
        ]
          .join(" ")
          .toLowerCase();
        return hay.includes(keyword);
      }),
    [all, filter, keyword],
  );

  const current =
    draft ??
    all.find((d) => d.formula_id === selected) ??
    (lastSaved?.formula_id === selected ? lastSaved : undefined) ??
    list[0];

  const executeLeave = (action: PendingLeaveAction) => {
    releaseGuard();
    setDetailDirty(false);
    if (action.kind === "open") {
      setDraft(undefined);
      setSelected(action.def.formula_id);
      navigateHash(`#/formulas/${encodeURIComponent(action.def.formula_id)}`);
    } else if (action.kind === "new") {
      const from = action.from;
      setDraft(
        from
          ? { ...from, formula_id: newCommandKey(), name: `${from.name} 副本`, archived: false }
          : blank(),
      );
      if (filter === "builtin" || filter === "archived") setFilter("active");
    } else {
      setDraft(undefined);
    }
  };

  const guardLeave = (action: PendingLeaveAction) => {
    if (action.kind === "open" && !draft && current?.formula_id === action.def.formula_id) return;
    if (detailDirty) {
      setPendingLeave(action);
      return;
    }
    executeLeave(action);
  };

  const selectFilter = (next: FilterKey) => {
    setFilter(next);
    if (next === "archived" && current && !current.archived && !draft && !detailDirty) {
      setSelected(undefined);
    }
  };

  const initialLoading = formulas.loading && !formulas.data;

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden bg-background">
      {formulas.error && (
        <div className="flex-none border-b border-border-soft px-5 py-2.5">
          <Banner
            tone="warn"
            variant="inline"
            role="alert"
            action={
              <Button size="sm" variant="secondary" onClick={() => void formulas.refresh()}>
                <RefreshCw />
                重试读取
              </Button>
            }
          >
            公式列表读取失败（{formulas.error.problem.message}），当前显示上次成功数据；请勿将空白列表视为尚无公式。
          </Banner>
        </div>
      )}

      <div className="flex min-h-0 flex-1 flex-col overflow-y-auto lg:grid lg:grid-cols-[316px_minmax(0,1fr)] lg:overflow-hidden">
        <section className="flex flex-none flex-col border-b border-border-soft bg-background lg:h-full lg:min-h-0 lg:overflow-hidden lg:border-r lg:border-b-0">
          <CardHeader
            title={
              <>
                公式列表
                <CountBadge value={list.length} />
              </>
            }
            hint="在筛选与排序节点中引用公式"
            aside={
              <div className="flex items-center gap-1.5">
                <RefreshButton
                  tip="刷新公式列表"
                  aria-label="刷新公式列表"
                  refreshing={formulas.refreshing}
                  onRefresh={() => formulas.reload()}
                />
                <Button size="sm" variant="primary" onClick={() => guardLeave({ kind: "new" })}>
                  <Plus />
                  新建
                </Button>
              </div>
            }
          />

          <div className="flex-none border-b border-border-soft p-2.5">
            <Tabs value={filter} onValueChange={(next) => selectFilter(next as FilterKey)}>
              <TabsList
                aria-label="公式分类筛选"
                className="grid w-full grid-cols-4 gap-0.5 rounded-lg bg-muted p-0.5"
              >
                {FILTERS.map((key) => {
                  const active = filter === key;
                  const count = counts[key];
                  const meta = FILTER_META[key];
                  const Icon = meta.icon;
                  const tipText =
                    key === "active" ? `自定义 ${counts.custom} · 内置 ${counts.builtin}` : meta.hint;
                  return (
                    <Tip key={key} content={tipText}>
                      <TabsTrigger
                        value={key}
                        className="flex flex-col items-center justify-center gap-0.5 rounded-md px-1 py-1.5 text-muted-foreground hover:text-foreground data-active:bg-card data-active:text-foreground data-active:shadow-control"
                      >
                        <span className="flex items-center gap-1">
                          <Icon aria-hidden className={cn("size-3.5", active ? "text-foreground" : "text-muted-foreground")} />
                          {initialLoading ? (
                            <Skeleton className="h-3.5 w-4" />
                          ) : (
                            <span className="font-mono text-xs leading-none font-semibold tabular-nums">
                              {count}
                            </span>
                          )}
                        </span>
                        <span
                          className={cn(
                            "text-[11px] leading-none",
                            active ? "font-medium text-foreground" : "text-muted-foreground",
                          )}
                        >
                          {meta.label}
                        </span>
                      </TabsTrigger>
                    </Tip>
                  );
                })}
              </TabsList>
            </Tabs>

            {(all.length > 0 || query !== "") && (
              <div className="relative mt-2">
                <Search
                  aria-hidden
                  className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
                />
                <Input
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="搜索名称、输出、参数或编号"
                  aria-label="搜索公式"
                  className="h-7 pr-7 pl-8 text-2xs"
                />
                {query && (
                  <button
                    type="button"
                    aria-label="清空公式搜索"
                    onClick={() => setQuery("")}
                    className="absolute top-1/2 right-1.5 grid size-5 -translate-y-1/2 place-items-center rounded text-faint hover:bg-overlay/5 hover:text-foreground"
                  >
                    <X className="size-3" />
                  </button>
                )}
              </div>
            )}
          </div>

          <div className="lg:min-h-0 lg:flex-1 lg:overflow-y-auto">
            {initialLoading ? (
              <FormulaListSkeleton />
            ) : (
              <>
                <ul>
                  {draft && (
                    <li className="border-b border-border-soft bg-muted/85 px-4 py-2.5">
                      <div className="flex items-center gap-1.5">
                        <span className="min-w-0 truncate text-xs font-semibold text-foreground">
                          {draft.name.trim() || "未命名公式"}
                        </span>
                        <Badge tone="warn" dot className="ml-auto">
                          未保存
                        </Badge>
                      </div>
                      <p className="mt-1 truncate text-2xs text-faint">新建草稿 · 编辑完成后在底栏保存</p>
                    </li>
                  )}
                  {list.map((d) => {
                    const on = !draft && current?.formula_id === d.formula_id;
                    const builtin = isBuiltin(d);
                    return (
                      <li key={d.formula_id}>
                        <button
                          type="button"
                          onClick={() => guardLeave({ kind: "open", def: d })}
                          aria-current={on || undefined}
                          className={cn(
                            "block w-full border-b border-border-soft px-4 py-2.5 text-left transition-colors hover:bg-overlay/[.025]",
                            on && "bg-muted/85",
                          )}
                        >
                          <div className="flex items-center gap-1.5">
                            <span className="min-w-0 truncate text-xs font-semibold text-foreground">{d.name}</span>
                            <span className="ml-auto flex flex-none items-center gap-1">
                              {on && detailDirty && (
                                <Badge tone="warn" dot>
                                  已修改
                                </Badge>
                              )}
                              {builtin && <Badge>内置</Badge>}
                              {d.archived && <Badge>已归档</Badge>}
                            </span>
                          </div>
                          <div className="mt-1.5 flex items-center gap-1.5 text-2xs text-faint">
                            <span className="min-w-0 flex-1 truncate">
                              {d.outputs.length ? (
                                <>
                                  输出{" "}
                                  <span className="font-mono text-muted-foreground">
                                    {d.outputs.map((o) => o.name).join("、")}
                                  </span>
                                </>
                              ) : (
                                "仅筛选"
                              )}
                            </span>
                            {d.parameters.length > 0 && (
                              <span className="flex-none rounded bg-inset px-1.5 py-0.5 font-mono text-2xs text-muted-foreground">
                                {d.parameters.length} 参
                              </span>
                            )}
                          </div>
                        </button>
                      </li>
                    );
                  })}
                </ul>

                {!draft &&
                  list.length === 0 &&
                  (formulas.error ? (
                    <EmptyState
                      compact
                      tone="warn"
                      title="公式列表读取失败"
                      description={formulas.error.problem.message}
                      action={
                        <Button size="sm" variant="secondary" onClick={() => void formulas.refresh()}>
                          <RefreshCw />
                          重试
                        </Button>
                      }
                    />
                  ) : keyword ? (
                    <EmptyState
                      compact
                      icon={Search}
                      title="没有匹配的公式"
                      description={`未找到包含「${query.trim()}」的公式名称、输出或参数`}
                      action={
                        <Button size="sm" variant="secondary" onClick={() => setQuery("")}>
                          清空搜索
                        </Button>
                      }
                    />
                  ) : filter === "archived" ? (
                    <EmptyState
                      compact
                      icon={Archive}
                      title="没有已归档公式"
                      description="归档后的公式会保留在此，供历史修订与回溯查阅"
                      action={
                        <Button size="sm" variant="secondary" onClick={() => selectFilter("active")}>
                          查看可用公式
                        </Button>
                      }
                    />
                  ) : filter === "custom" ? (
                    <EmptyState
                      compact
                      icon={FileCode2}
                      title="尚无自定义公式"
                      description="新建公式或从内置模板复制改写，即可在工作流节点中引用"
                      action={
                        <Button size="sm" variant="primary" onClick={() => guardLeave({ kind: "new" })}>
                          <Plus />
                          新建公式
                        </Button>
                      }
                    />
                  ) : (
                    <EmptyState
                      compact
                      icon={Code2}
                      title="尚无公式"
                      description="新建公式以定义选股信号、排序指标与可调参数"
                      action={
                        <Button size="sm" variant="primary" onClick={() => guardLeave({ kind: "new" })}>
                          <Plus />
                          新建公式
                        </Button>
                      }
                    />
                  ))}
              </>
            )}
          </div>
        </section>

        <div className="flex min-w-0 flex-none flex-col bg-inset/45 p-4 lg:min-h-0 lg:flex-1 lg:overflow-hidden">
          {initialLoading && !current ? (
            <FormulaDetailSkeleton />
          ) : current ? (
            <FormulaDetail
              key={`${current.formula_id}:${detailEpoch}`}
              def={current}
              isNew={!!draft}
              onDirtyChange={setDetailDirty}
              onCopy={() => guardLeave({ kind: "new", from: current })}
              onCancelNew={() => guardLeave({ kind: "cancel-new" })}
              onSaved={(d) => {
                releaseGuard();
                setDetailDirty(false);
                setLastSaved(d);
                setDraft(undefined);
                setSelected(d.formula_id);
                navigateHash(`#/formulas/${encodeURIComponent(d.formula_id)}`);
                void formulas.refresh();
              }}
              onArchived={() => {
                releaseGuard();
                setDetailDirty(false);
                setSelected(undefined);
                navigateHash("#/formulas");
                void formulas.refresh();
              }}
            />
          ) : (
            <Card className="grid h-full place-items-center">
              <EmptyState
                icon={Code2}
                tone="primary"
                title="新建公式后在这里编辑与试算"
                description="支持通达信公式子集、参数自动识别、实时语法补全与单股试算，不影响运行中的工作流"
                action={
                  <Button variant="primary" onClick={() => guardLeave({ kind: "new" })}>
                    <Plus />
                    新建公式
                  </Button>
                }
              />
            </Card>
          )}
        </div>
      </div>

      <ConfirmDialog
        open={!!pendingLeave}
        onOpenChange={(open) => !open && setPendingLeave(null)}
        tone="warn"
        title={pendingLeave?.kind === "cancel-new" ? "放弃未保存的新建草稿？" : "放弃当前未保存的修改？"}
        description="当前公式存在尚未保存的编辑内容，离开后这些改动将丢失。"
        details={
          current && (
            <div className="flex items-center justify-between gap-2">
              <span className="truncate font-medium text-foreground">{current.name.trim() || "未命名公式"}</span>
              <span className="font-mono text-faint">
                {isBuiltin(current) ? current.formula_id : shortId(current.formula_id, "F-")}
              </span>
            </div>
          )
        }
        confirmLabel={pendingLeave?.kind === "cancel-new" ? "放弃草稿" : "放弃并切换"}
        cancelLabel="继续编辑"
        onConfirm={() => {
          if (pendingLeave) executeLeave(pendingLeave);
        }}
      />
    </div>
  );
}

function FormulaDetail({
  def,
  isNew,
  onDirtyChange,
  onCopy,
  onCancelNew,
  onSaved,
  onArchived,
}: {
  def: Definition;
  isNew: boolean;
  onDirtyChange: (dirty: boolean) => void;
  onCopy: () => void;
  onCancelNew: () => void;
  onSaved: (d: Definition) => void;
  onArchived: () => void;
}) {
  const builtin = isBuiltin(def);
  const readOnly = !isNew && (builtin || !!def.archived);
  const [draft, setDraft] = useState(def);
  const [filterOnly, setFilterOnly] = useState(def.outputs.length === 0);
  // 保留编辑中的命名输出配置，取消「仅筛选」时仍可沿用原来的输出名和类型。
  const d = filterOnly && draft.outputs.length > 0 ? { ...draft, outputs: [] } : draft;
  const [validated, setValidated] = useState<string>();
  const [receipt, setReceipt] = useState<{ draft: string; entries: EntryImpact[] }>();
  const [archiveConfirmOpen, setArchiveConfirmOpen] = useState(false);
  const [trialPresetFill, setTrialPresetFill] = useState<{ seq: number; values: Record<string, number> }>();
  const [lastCommand, setLastCommand] = useState<"validate" | "save">("save");

  const editorRef = useRef<FormulaEditorHandle | null>(null);
  const trialRef = useRef<TrialCardHandle | null>(null);

  const preview = useCallback(() => api.formulaImpact(def.formula_id), [def.formula_id]);
  const { ref: presetsRef, visible: presetsVisible } = useVisibleOnce<HTMLElement>();
  const { ref: trialPresetsRef, visible: trialPresetsVisible } = useVisibleOnce<HTMLDivElement>();
  // 试算快捷预设与预设卡片共享一次读取，任一入口可见时即可启用。
  const presets = usePoll(
    (s) => api.presets(def.formula_id, { limit: 100 }, s),
    [def.formula_id],
    { enabled: !isNew && (presetsVisible || trialPresetsVisible), topics: ["formulas"] },
  );
  const remembered = useRef({ params: new Map<string, Param>(), outs: new Map<string, Out>() });
  const save = useAction(api.saveFormula);
  const validate = useAction(api.validateFormula);
  const archive = useAction(api.archiveFormula);

  const commandError = lastCommand === "validate" ? (validate.error ?? save.error) : (save.error ?? validate.error);
  const problem = commandError?.problem;
  const textProblem = problem && !problem.parameter && !problem.field ? problem : null;

  const analysis = useMemo(() => analyzeFormula(d.text), [d.text]);
  const outputIssue = filterOnly && !analysis.filterExpression
    ? "仅筛选公式须以一个未命名表达式结尾，其前只能使用 := 赋值"
    : !filterOnly && !d.outputs.some((o) => o.name.trim())
      ? "至少需要一个输出：写成 名称:表达式; 或末尾未命名表达式"
      : null;
  const snapshot = JSON.stringify(d);
  const savedDraft = receipt?.draft === snapshot;
  const dirty = !savedDraft && (isNew || snapshot !== JSON.stringify(def));
  const invalidReason = validationReason(d, outputIssue);
  const complete = invalidReason === null;

  useEffect(() => {
    onDirtyChange(dirty);
  }, [dirty, onDirtyChange]);

  const lineCount = d.text.split("\n").length;

  const resetValidation = () => {
    setValidated(undefined);
    validate.reset();
  };
  const set = (patch: Partial<Definition>) => {
    setDraft((prev) => ({ ...prev, ...patch }));
    resetValidation();
  };
  const setFilterMode = (next: boolean) => {
    setFilterOnly(next);
    if (next) resetValidation();
    else set({ outputs: syncOutputs(d.text, draft.outputs, remembered.current.outs) });
  };
  const setParam = (i: number, patch: Partial<Param>) =>
    set({ parameters: d.parameters.map((p, j) => (j === i ? { ...p, ...patch } : p)) });
  const setOut = (i: number, patch: Partial<Out>) =>
    set({ outputs: d.outputs.map((o, j) => (j === i ? { ...o, ...patch } : o)) });

  const executeSave = async () => {
    if (readOnly || !complete || !dirty || save.pending) return;
    validate.reset();
    setLastCommand("save");
    const saved = await save.run(d);
    if (saved) {
      setReceipt({ draft: snapshot, entries: saved.affected_entries });
      toast.success("已保存公式", saved.definition.name);
      onSaved(saved.definition);
    }
  };

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (document.querySelector('[role="alertdialog"], [role="dialog"]')) return;
      const mod = event.ctrlKey || event.metaKey;
      if (mod && event.key.toLowerCase() === "s") {
        event.preventDefault();
        void executeSave();
      } else if (mod && event.key === "Enter") {
        event.preventDefault();
        trialRef.current?.runTrialIfValid();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  });

  const signalCount = d.outputs.filter((o) => o.kind === "signal").length;
  const numberCount = d.outputs.length - signalCount;
  const presetsList = presets.data?.items ?? [];

  const handleApplyPresetToTrial = (preset: Preset) => {
    const next: Record<string, number> = {};
    for (const [k, v] of Object.entries(preset.parameters as Record<string, unknown>)) {
      if (typeof v === "number") next[k] = v;
    }
    setTrialPresetFill((prev) => ({ seq: (prev?.seq ?? 0) + 1, values: next }));
    toast.info("已套用预设到试算", preset.name);
  };

  return (
    <div className="flex min-h-0 min-w-0 flex-col gap-3 lg:h-full lg:overflow-hidden">
      <div className="min-h-0 flex-1 lg:overflow-y-auto lg:pr-0.5">
        <div className="flex flex-col gap-4 pb-1">
          <Card className="overflow-hidden">
            <div className="flex flex-wrap items-start gap-4 px-5 pt-4 pb-3.5">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  {readOnly ? (
                    <h2 className="truncate text-lg font-semibold text-foreground">{d.name}</h2>
                  ) : (
                    <Input
                      aria-label="公式名称"
                      className="h-9 max-w-md text-[15px] font-semibold"
                      placeholder="公式名称，如 行情技术 · 放量"
                      value={d.name}
                      onChange={(e) => set({ name: e.target.value })}
                    />
                  )}
                  {builtin && !isNew && (
                    <Tip content="内置公式为只读模板，不可直接修改或归档；可点击右上角「复制为新公式」后自由调整。">
                      <Badge tabIndex={0} className="cursor-help">
                        内置 · 只读
                        <Info aria-hidden className="size-3 opacity-70" />
                      </Badge>
                    </Tip>
                  )}
                  {def.archived && (
                    <Tip content="该公式已归档，仅支持查阅与试算；新工作流修订不能再引用，已有修订不受影响。">
                      <Badge tabIndex={0} className="cursor-help">
                        已归档
                        <Info aria-hidden className="size-3 opacity-70" />
                      </Badge>
                    </Tip>
                  )}
                  {isNew && (
                    <Badge tone="warn" dot>
                      未保存
                    </Badge>
                  )}
                  {!isNew && dirty && (
                    <Badge tone="warn" dot>
                      已修改
                    </Badge>
                  )}
                  {validated === snapshot && (
                    <Badge tone="ok" dot>
                      校验通过
                    </Badge>
                  )}
                </div>

                <div className="mt-2 flex flex-wrap items-center gap-2 text-2xs text-faint">
                  <CopyableId
                    value={d.formula_id}
                    label="公式编号"
                    display={isBuiltin(d) ? d.formula_id : shortId(d.formula_id, "F-")}
                  />
                  <span>·</span>
                  <span className="font-mono">{d.parameters.length} 个参数</span>
                  <span>·</span>
                  {filterOnly ? (
                    <span>仅筛选公式</span>
                  ) : (
                    <span className="font-mono">
                      {d.outputs.length} 个输出
                      {d.outputs.length > 0 && (
                        <span className="ml-1 text-muted-foreground">
                          （{numberCount > 0 ? `数值 ${numberCount}` : ""}
                          {numberCount > 0 && signalCount > 0 ? " / " : ""}
                          {signalCount > 0 ? `信号 ${signalCount}` : ""}）
                        </span>
                      )}
                    </span>
                  )}
                </div>
              </div>

              <div className="flex flex-none items-center gap-1.5">
                <SyntaxReferencePopover
                  readOnly={readOnly}
                  onInsert={(snippet, caretDelta) => editorRef.current?.insertSnippet(snippet, caretDelta)}
                />
                {!isNew && (
                  <Button size="sm" variant="secondary" onClick={onCopy}>
                    <Copy />
                    复制为新公式
                  </Button>
                )}
                {!isNew && !readOnly && (
                  <DropdownMenu>
                    <DropdownMenuTrigger
                      render={
                        <Button size="icon" variant="ghost" aria-label="更多操作">
                          <MoreHorizontal />
                        </Button>
                      }
                    />
                    <DropdownMenuContent align="end">
                      <DropdownMenuItem danger disabled={archive.pending} onClick={() => setArchiveConfirmOpen(true)}>
                        <Archive />
                        归档公式
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                )}
              </div>
            </div>

            {archive.error && <ErrorBanner error={archive.error} className="mx-5 mb-3" />}

            <div className="border-t px-5 py-3.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <SectionLabel>公式文本</SectionLabel>
                  <span className="rounded bg-inset px-1.5 py-0.5 font-mono text-2xs text-faint">{lineCount} 行</span>
                  {analysis.diagnostics.length > 0 && (
                    <Badge tone="warn">{analysis.diagnostics.length} 处前端提示</Badge>
                  )}
                </div>
                {!readOnly && (
                  <span className="text-2xs text-faint">
                    <code className="font-mono text-syntax-output">名称:</code> 输出 ·{" "}
                    <code className="font-mono text-syntax-variable">名称:=</code> 中间变量 · 未声明标识符自动成为参数
                  </span>
                )}
              </div>
              <FormulaEditor
                editorRef={editorRef}
                value={d.text}
                onChange={(text) =>
                  set({
                    text,
                    parameters: syncParameters(text, d.parameters, remembered.current.params),
                    ...(filterOnly ? {} : { outputs: syncOutputs(text, draft.outputs, remembered.current.outs) }),
                  })
                }
                readOnly={readOnly}
                problem={textProblem}
                placeholder={"均线:MA(C,N);\n放量:V>MA(V,N)*K;"}
              />
            </div>

            <div className="grid grid-cols-1 gap-5 border-t px-5 py-4 xl:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
              <div className="min-w-0">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5">
                    <SectionLabel>参数</SectionLabel>
                    <CountBadge value={d.parameters.length} />
                  </div>
                  <span className="text-2xs text-faint">由文本自动识别</span>
                </div>
                {d.parameters.length ? (
                  <div className="mt-2 overflow-hidden rounded-lg border border-border-soft bg-inset/35">
                    <div className="grid grid-cols-[minmax(90px,1fr)_64px_68px_68px_68px] items-center gap-x-2">
                      <div className="col-span-full grid grid-cols-subgrid border-b border-border-soft bg-overlay/[.03] px-3 py-1.5 text-2xs font-medium text-faint">
                        <span>名称</span>
                        <span>类型</span>
                        <span className="text-right">默认</span>
                        <span className="text-right">最小</span>
                        <span className="text-right">最大</span>
                      </div>
                      {d.parameters.map((p, i) => {
                        const outOfRange = p.minimum > p.default || p.default > p.maximum;
                        return (
                          <div
                            key={p.name.toUpperCase()}
                            className={cn(
                              "col-span-full grid grid-cols-subgrid items-center border-b border-border-soft px-3 py-1 last:border-b-0",
                              outOfRange && "bg-warn/[.08]",
                            )}
                          >
                            <ParamRow p={p} readOnly={readOnly} onChange={(patch) => setParam(i, patch)} />
                            {outOfRange && (
                              <p className="col-span-full pb-1 text-2xs text-warn-fg">
                                默认值（{p.default}）超出范围（{p.minimum}–{p.maximum}）
                              </p>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                ) : (
                  <div className="mt-2 rounded-lg border border-dashed border-border-soft bg-inset/25 px-3.5 py-3 text-2xs text-faint">
                    文本未引用参数；在公式中直接写入未声明的标识符（如 <code className="font-mono text-body">N</code>）会自动生成可调参数。
                  </div>
                )}
              </div>

              <div className="min-w-0">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5">
                    <SectionLabel>{filterOnly ? "筛选条件" : "输出"}</SectionLabel>
                    {!filterOnly && <CountBadge value={d.outputs.length} />}
                  </div>
                  {readOnly ? (
                    !filterOnly && <span className="text-2xs text-faint">由文本自动识别</span>
                  ) : (
                    <Label className="flex cursor-pointer items-center gap-1.5">
                      <Checkbox
                        checked={filterOnly}
                        onCheckedChange={(value) => setFilterMode(value === true)}
                      />
                      仅筛选
                    </Label>
                  )}
                </div>
                {filterOnly ? (
                  <p className="mt-2 text-2xs text-muted-foreground">
                    末尾未命名表达式须返回 0 或 1；为 1 时通过筛选，不能用于排序。
                  </p>
                ) : d.outputs.length ? (
                  <div className="mt-2 overflow-hidden rounded-lg border border-border-soft bg-inset/35">
                    <div className="grid grid-cols-[minmax(90px,1fr)_76px_74px] items-center gap-x-2">
                      <div className="col-span-full grid grid-cols-subgrid border-b border-border-soft bg-overlay/[.03] px-3 py-1.5 text-2xs font-medium text-faint">
                        <span>名称</span>
                        <span>类型</span>
                        <span className="text-right">用途</span>
                      </div>
                      {d.outputs.map((o, i) => (
                        <div
                          key={o.name.toUpperCase()}
                          className="col-span-full grid grid-cols-subgrid items-center border-b border-border-soft px-3 py-1 last:border-b-0"
                        >
                          <OutRow o={o} readOnly={readOnly} onChange={(patch) => setOut(i, patch)} />
                        </div>
                      ))}
                    </div>
                  </div>
                ) : (
                  <Banner tone="warn" variant="inline" className="mt-2">
                    至少需要一个输出：写成 <code className="font-mono">名称:表达式;</code> 或在末尾写一个未命名表达式。
                  </Banner>
                )}
              </div>
            </div>
          </Card>

          <TrialCard
            def={d}
            outputIssue={outputIssue}
            presets={presetsList}
            presetsRef={isNew ? undefined : trialPresetsRef}
            presetFill={trialPresetFill}
            trialRef={trialRef}
          />

          {!isNew && (
            <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
              <PresetsCard
                cardRef={presetsRef}
                def={def}
                readOnly={!!def.archived}
                presets={presets}
                onApplyPreset={handleApplyPresetToTrial}
              />
              <ReferencesCard formulaId={def.formula_id} formulaText={def.text} />
            </div>
          )}
        </div>
      </div>

      {(!readOnly || (savedDraft && receipt)) && (
        <Card className="flex-none overflow-hidden">
          {savedDraft && receipt && <EntryImpactSummary entries={receipt.entries} saved />}
          {dirty && !isNew && !readOnly && <EntryImpactPreview load={preview} />}
          {commandError && (
            <div className="border-b border-border-soft px-4 py-2">
              <FormulaErrorBanner error={commandError} />
            </div>
          )}
          {!readOnly && (
            <div className="flex flex-wrap items-center gap-2.5 px-4 py-2.5">
              <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
                {validated === snapshot ? (
                  <span className="inline-flex items-center gap-1 text-2xs font-medium text-ok-fg">
                    <CheckCircle2 className="size-3.5" />
                    校验通过，可保存
                  </span>
                ) : invalidReason ? (
                  <span className="text-2xs font-medium text-warn-fg">{invalidReason}</span>
                ) : dirty ? (
                  <span className="text-2xs text-muted-foreground">
                    {isNew ? "新建公式草稿，校验或直接保存生效（Ctrl+S）" : "公式已修改，保存后下一轮生效（Ctrl+S）"}
                  </span>
                ) : (
                  <span className="text-2xs text-faint">当前内容已与服务端一致</span>
                )}
              </div>

              <div className="ml-auto flex flex-none items-center gap-2">
                {isNew ? (
                  <Button variant="ghost" onClick={onCancelNew}>
                    放弃
                  </Button>
                ) : (
                  <Button
                    variant="ghost"
                    disabled={!dirty}
                    onClick={() => {
                      setDraft(def);
                      setFilterOnly(def.outputs.length === 0);
                      setValidated(undefined);
                      validate.reset();
                      save.reset();
                    }}
                  >
                    <RotateCcw />
                    还原
                  </Button>
                )}
                <Button
                  variant="secondary"
                  disabled={!complete}
                  pending={validate.pending}
                  pendingText="校验中…"
                  onClick={async () => {
                    setLastCommand("validate");
                    const r = await validate.run(d);
                    if (r?.valid) {
                      setValidated(snapshot);
                      toast.success("校验通过", d.name.trim() || "公式定义有效");
                    }
                  }}
                >
                  校验
                </Button>
                <Tip content="保存公式（Ctrl+S）">
                  <Button
                    variant="primary"
                    disabled={!complete || !dirty}
                    pending={save.pending}
                    pendingText="保存中…"
                    onClick={() => void executeSave()}
                  >
                    {save.error ? "重试" : "保存公式"}
                  </Button>
                </Tip>
              </div>
            </div>
          )}
        </Card>
      )}

      <ConfirmDialog
        open={archiveConfirmOpen}
        onOpenChange={setArchiveConfirmOpen}
        tone="danger"
        title={`归档公式「${def.name}」？`}
        description="归档后已引用该公式的工作流修订不受影响，但新建或修改的工作流修订不能再引用它。"
        details={
          <div className="space-y-1">
            <div className="flex items-center justify-between gap-2">
              <span className="text-faint">公式编号</span>
              <span className="font-mono text-foreground">{def.formula_id}</span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-faint">{def.outputs.length ? "包含输出" : "用途"}</span>
              <span className="font-mono text-foreground">{def.outputs.map((o) => o.name).join("、") || "仅筛选"}</span>
            </div>
          </div>
        }
        confirmLabel="确认归档"
        pending={archive.pending}
        onConfirm={async () => {
          if (await archive.run(def.formula_id)) {
            toast.success("已归档公式", def.name);
            onArchived();
          }
        }}
      />
    </div>
  );
}

function ParamRow({
  p,
  readOnly,
  onChange,
}: {
  p: Param;
  readOnly: boolean;
  onChange: (patch: Partial<Param>) => void;
}) {
  if (readOnly)
    return (
      <>
        <Tip content={p.name}>
          <span className="flex h-8 items-center truncate font-mono text-xs text-body">{p.name}</span>
        </Tip>
        <span className="flex h-8 items-center text-xs text-muted-foreground">
          {p.kind === "integer" ? "整数" : "小数"}
        </span>
        <span className="flex h-8 items-center justify-end font-mono text-xs text-body tabular-nums">{p.default}</span>
        <span className="flex h-8 items-center justify-end font-mono text-xs text-body tabular-nums">{p.minimum}</span>
        <span className="flex h-8 items-center justify-end font-mono text-xs text-body tabular-nums">{p.maximum}</span>
      </>
    );

  const num = (k: "default" | "minimum" | "maximum") => (
    <NumberInput
      aria-label={k}
      className="h-7 text-right"
      value={p[k]}
      integer={p.kind === "integer"}
      onChange={(v) => onChange({ [k]: v })}
    />
  );

  return (
    <>
      <Tip content={p.name}>
        <span className="flex h-8 items-center truncate font-mono text-xs font-medium text-syntax-parameter">
          {p.name}
        </span>
      </Tip>
      <Select
        value={p.kind}
        items={{ integer: "整数", number: "小数" }}
        onValueChange={(next) => {
          if (next) onChange({ kind: next as Param["kind"] });
        }}
      >
        <SelectTrigger size="sm" aria-label="参数类型" className="bg-card">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectGroup>
            <SelectItem value="integer">整数</SelectItem>
            <SelectItem value="number">小数</SelectItem>
          </SelectGroup>
        </SelectContent>
      </Select>
      {num("default")}
      {num("minimum")}
      {num("maximum")}
    </>
  );
}

function OutRow({
  o,
  readOnly,
  onChange,
}: {
  o: Out;
  readOnly: boolean;
  onChange: (patch: Partial<Out>) => void;
}) {
  if (readOnly)
    return (
      <>
        <Tip content={o.name}>
          <span className="flex h-8 items-center truncate font-mono text-xs text-body">{o.name}</span>
        </Tip>
        <span className="flex h-8 items-center">
          <Tip content={KIND_HINT[o.kind]}>
            <span>
              <Badge tone="mute" className={cn(o.kind === "signal" && "border-border bg-inset text-foreground")}>
                {o.kind === "signal" ? "信号" : "数值"}
              </Badge>
            </span>
          </Tip>
        </span>
        <span className="flex h-8 items-center justify-end text-2xs text-faint">{KIND_USAGE[o.kind]}</span>
      </>
    );

  return (
    <>
      <Tip content={o.name}>
        <span className="flex h-8 items-center truncate font-mono text-xs font-semibold text-syntax-output">
          {o.name}
        </span>
      </Tip>
      <Select
        value={o.kind}
        items={{ number: "数值", signal: "信号" }}
        onValueChange={(next) => {
          if (next) onChange({ kind: next as Out["kind"] });
        }}
      >
        <Tip content={KIND_HINT[o.kind]}>
          <SelectTrigger size="sm" aria-label="输出类型" className="bg-card">
            <SelectValue />
          </SelectTrigger>
        </Tip>
        <SelectContent>
          <SelectGroup>
            <SelectItem value="number">数值</SelectItem>
            <SelectItem value="signal">信号</SelectItem>
          </SelectGroup>
        </SelectContent>
      </Select>
      <span className="flex h-8 items-center justify-end text-2xs text-faint">{KIND_USAGE[o.kind]}</span>
    </>
  );
}

function FormulaListSkeleton() {
  return (
    <div className="divide-y divide-border-soft">
      {Array.from({ length: 5 }, (_, i) => (
        <div key={i} className="space-y-2 px-3.5 py-3">
          <div className="flex items-center justify-between gap-2">
            <Skeleton className="h-3.5 w-32" />
            <Skeleton className="h-4 w-10" />
          </div>
          <Skeleton className="h-3 w-44" />
        </div>
      ))}
    </div>
  );
}

function FormulaDetailSkeleton() {
  return (
    <Card className="flex h-full flex-col gap-4 p-5">
      <div className="flex items-center justify-between gap-4">
        <div className="space-y-2">
          <Skeleton className="h-6 w-52" />
          <Skeleton className="h-3.5 w-40" />
        </div>
        <div className="flex gap-2">
          <Skeleton className="h-7 w-20" />
          <Skeleton className="h-7 w-24" />
        </div>
      </div>
      <Skeleton className="h-44 w-full" />
      <div className="grid grid-cols-2 gap-4">
        <Skeleton className="h-28 w-full" />
        <Skeleton className="h-28 w-full" />
      </div>
    </Card>
  );
}

function SectionLabel({ children }: { children: ReactNode }) {
  return <span className="text-xs font-semibold text-body">{children}</span>;
}
