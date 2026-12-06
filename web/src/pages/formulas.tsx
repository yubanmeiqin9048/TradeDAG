/**
 * 公式库：视口锁定双栏工作区；
 * 左栏独立滚动公式列表（带图标的分类切页导航、关键字检索、手动刷新与未保存切换保护），
 * 右栏独立滚动详情（公式文本编辑器与语法速查、参数与输出结构化配置、多输出试算工坊、参数预设与工作流引用），
 * 底部吸底保存操作坞（实时校验提示、跨工作流入口影响预览/回执与结果未知后重试）；
 * 归档、删除预设与放弃未保存修改均采用非阻塞 ConfirmDialog，新增预设使用 Dialog。
 */
import {
  Archive,
  ArrowUpRight,
  BookOpen,
  CheckCircle2,
  Code2,
  Copy,
  FileCode2,
  FlaskConical,
  GitBranch,
  Info,
  MoreHorizontal,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  X,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { newCommandKey, type ApiError } from "@/api/client";
import {
  api,
  type Definition,
  type EntryImpact,
  type InputSpec,
  type Preset,
  type Reference,
  type TrialValue,
} from "@/api/workbench";
import { EntryImpactPreview, EntryImpactSummary } from "@/components/entry-impact";
import { FormulaEditor } from "@/components/formula-editor";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label as FormLabel } from "@/components/ui/label";
import { NumberInput } from "@/components/ui/number-input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { toast } from "@/components/ui/toast";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { Tip } from "@/components/ui/tooltip";
import { useAction } from "@/hooks/use-command";
import { usePoll, type Poll } from "@/hooks/use-poll";
import { beijingTime, shortId } from "@/lib/format";
import {
  FIELD_GROUP_LABELS,
  FIELDS,
  FUNCTIONS,
  KEYWORDS,
  analyzeFormula,
} from "@/lib/formula-language";
import { cn } from "@/lib/utils";

type Param = Definition["parameters"][number];
type Out = Definition["outputs"][number];
type FilterKey = "active" | "custom" | "builtin" | "archived";

const FILTERS: FilterKey[] = ["active", "custom", "builtin", "archived"];

const FILTER_META: Record<
  FilterKey,
  { label: string; icon: LucideIcon; accent: string; hint: string }
> = {
  active: { label: "可用", icon: Code2, accent: "text-info", hint: "全部可用公式（自定义与内置模板）" },
  custom: { label: "自定义", icon: Sparkles, accent: "text-ok-fg", hint: "可编辑文本、参数与预设" },
  builtin: { label: "内置", icon: BookOpen, accent: "text-muted-foreground", hint: "只读模板 · 可复制后改写" },
  archived: { label: "已归档", icon: Archive, accent: "text-faint", hint: "新修订不可再引用" },
};

const PERIOD: Record<InputSpec["period"], string> = {
  day: "日线",
  "1m": "1 分钟",
  "5m": "5 分钟",
  "15m": "15 分钟",
  "30m": "30 分钟",
  "60m": "60 分钟",
};

const ADJUST: Record<InputSpec["adjustment"], string> = {
  none: "不复权",
  forward: "前复权",
  backward: "后复权",
};

/** 输出类型说明：在类型徽标与下拉框上以气泡提示呈现。 */
const KIND_HINT: Record<Out["kind"], string> = {
  signal: "信号只取 0 或 1，可用于筛选节点判断条件",
  number: "数值可用于排序节点，也可用于比较阈值",
};

const KIND_USAGE: Record<Out["kind"], string> = {
  signal: "0 / 1 筛选",
  number: "排序 / 阈值",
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

async function copyText(label: string, text: string) {
  try {
    await navigator.clipboard?.writeText(text);
    toast.info(`已复制${label}`, text);
  } catch {
    toast.warn(`无法复制${label}`);
  }
}

/** 返回公式定义缺少必填项或越界时的明确中文原因，用于底栏直出展示。 */
function validationReason(d: Definition): string | null {
  if (!d.name.trim()) return "请先填写公式名称";
  if (!d.text.trim()) return "请先填写公式文本";
  if (d.outputs.length === 0) return "至少需要一个输出：写成 名称:表达式; 或末尾未命名表达式";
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

export function FormulasPage() {
  const formulas = usePoll((s) => api.formulas({ limit: 500 }, s), [], { topics: ["formulas"] });
  const [filter, setFilter] = useState<FilterKey>("active");
  const [selected, setSelected] = useState<string>();
  const [draft, setDraft] = useState<Definition>();
  const [lastSaved, setLastSaved] = useState<Definition>();
  const [query, setQuery] = useState("");
  const [detailDirty, setDetailDirty] = useState(false);
  const [pendingLeave, setPendingLeave] = useState<PendingLeaveAction | null>(null);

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
    setDetailDirty(false);
    if (action.kind === "open") {
      setDraft(undefined);
      setSelected(action.def.formula_id);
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
    <div className="flex h-full min-h-[600px] flex-col gap-3 overflow-hidden px-6 py-5">
      {formulas.error && (
        <Banner
          tone="warn"
          variant="inline"
          role="alert"
          action={
            <Button size="sm" variant="secondary" onClick={formulas.refresh}>
              <RefreshCw />
              重试读取
            </Button>
          }
        >
          公式列表读取失败（{formulas.error.problem.message}），当前显示上次成功数据；请勿将空白列表视为尚无公式。
        </Banner>
      )}

      {/* 视口锁定双栏：左栏独立滚动公式列表（顶部带图标分类导航），右栏独立滚动详情 + 吸底保存坞 */}
      <div className="grid min-h-0 flex-1 grid-cols-[336px_minmax(0,1fr)] gap-4 overflow-hidden">
        <Card className="flex h-full min-h-0 flex-col overflow-hidden">
          <CardHeader
            title={
              <>
                公式库
                <Count n={list.length} />
              </>
            }
            hint="筛选与排序节点按输出引用"
            aside={
              <div className="flex items-center gap-1.5">
                {formulas.data && (
                  <span className="font-mono text-2xs text-faint">
                    读取于 {beijingTime(formulas.data.refreshed_at)}
                  </span>
                )}
                <Tip content="刷新公式列表">
                  <button
                    type="button"
                    aria-label="刷新公式列表"
                    onClick={formulas.refresh}
                    className="grid size-6 place-items-center rounded-md text-faint transition-colors hover:bg-overlay/5 hover:text-foreground"
                  >
                    <RefreshCw className="size-3.5" />
                  </button>
                </Tip>
                <Button size="sm" variant="primary" onClick={() => guardLeave({ kind: "new" })}>
                  <Plus />
                  新建
                </Button>
              </div>
            }
          />

          <div className="flex-none border-b border-border-soft p-2">
            <Tabs value={filter} onValueChange={(next) => selectFilter(next as FilterKey)}>
              <TabsList aria-label="公式分类筛选" className="grid w-full grid-cols-4 gap-1.5 rounded-none bg-transparent p-0">
                {FILTERS.map((key) => {
                  const active = filter === key;
                  const count = counts[key];
                  const meta = FILTER_META[key];
                  const Icon = meta.icon;
                  const tipText =
                    key === "active"
                      ? `自定义 ${counts.custom} · 内置 ${counts.builtin}`
                      : meta.hint;
                  return (
                    <Tip key={key} content={tipText}>
                      <TabsTrigger
                        value={key}
                        className="flex flex-col items-center justify-center gap-0.5 rounded-md border border-border-soft bg-inset/45 px-1 py-1.5 text-muted-foreground hover:border-border hover:bg-overlay/[.03] hover:text-foreground data-[state=active]:border-primary/45 data-[state=active]:bg-primary/[.07] data-[state=active]:text-foreground data-[state=active]:ring-1 data-[state=active]:ring-primary/20 data-[state=active]:ring-inset"
                      >
                        <span className="flex items-center gap-1">
                          <Icon aria-hidden className={cn("size-3.5", active ? "text-info" : meta.accent)} />
                          {initialLoading ? (
                            <Skeleton className="h-3.5 w-4" />
                          ) : (
                            <span className="font-mono text-xs leading-none font-semibold tabular-nums">
                              {count}
                            </span>
                          )}
                        </span>
                        <span className={cn("text-[11px] leading-none", active ? "font-medium text-foreground" : "text-muted-foreground")}>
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
                  className="h-7 bg-inset/60 pr-7 pl-8 text-2xs"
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

          <div className="min-h-0 flex-1 overflow-y-auto">
            {initialLoading ? (
              <FormulaListSkeleton />
            ) : (
              <>
                <ul>
                  {draft && (
                    <li className="border-b border-border-soft bg-primary/7 px-3.5 py-2.5 shadow-[inset_2px_0_0_var(--primary)]">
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
                            "block w-full border-b border-border-soft px-3.5 py-2.5 text-left transition-colors hover:bg-overlay/[.025]",
                            on && "bg-primary/7 shadow-[inset_2px_0_0_var(--primary)]",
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
                                "无输出"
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

                {!draft && list.length === 0 && (
                  formulas.error ? (
                    <EmptyState
                      compact
                      tone="warn"
                      title="公式列表读取失败"
                      description={formulas.error.problem.message}
                      action={
                        <Button size="sm" variant="secondary" onClick={formulas.refresh}>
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
                  )
                )}
              </>
            )}
          </div>
        </Card>

        {initialLoading && !current ? (
          <FormulaDetailSkeleton />
        ) : current ? (
          <FormulaDetail
            key={current.formula_id}
            def={current}
            isNew={!!draft}
            onDirtyChange={setDetailDirty}
            onCopy={() => guardLeave({ kind: "new", from: current })}
            onCancelNew={() => guardLeave({ kind: "cancel-new" })}
            onSaved={(d) => {
              setDetailDirty(false);
              setLastSaved(d);
              setDraft(undefined);
              setSelected(d.formula_id);
              formulas.refresh();
            }}
            onArchived={() => {
              setDetailDirty(false);
              setSelected(undefined);
              formulas.refresh();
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

      {/* 切换公式或放弃新建时的未保存保护弹窗 */}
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
  const [d, setD] = useState<Definition>(def);
  const [validated, setValidated] = useState<string>();
  const [receipt, setReceipt] = useState<{ draft: string; entries: EntryImpact[] }>();
  const [archiveConfirmOpen, setArchiveConfirmOpen] = useState(false);
  const [trialPresetFill, setTrialPresetFill] = useState<{ seq: number; values: Record<string, number> }>();
  const [lastCommand, setLastCommand] = useState<"validate" | "save">("save");

  const preview = useCallback(() => api.formulaImpact(def.formula_id), [def.formula_id]);
  const presets = usePoll(
    (s) => (isNew ? Promise.resolve(undefined) : api.presets(def.formula_id, { limit: 100 }, s)),
    [def.formula_id, isNew],
    { topics: ["formulas"] },
  );
  const remembered = useRef({ params: new Map<string, Param>(), outs: new Map<string, Out>() });
  const save = useAction(api.saveFormula);
  const validate = useAction(api.validateFormula);
  const archive = useAction(api.archiveFormula);

  // 只有指向公式文本的问题才在编辑器中定位；参数或字段问题的行列恒为 1:1，定位会误导。
  const commandError = lastCommand === "validate" ? (validate.error ?? save.error) : (save.error ?? validate.error);
  const problem = commandError?.problem;
  const textProblem = problem && !problem.parameter && !problem.field ? problem : null;

  const snapshot = JSON.stringify(d);
  const savedDraft = receipt?.draft === snapshot;
  const dirty = !savedDraft && (isNew || snapshot !== JSON.stringify(def));
  const invalidReason = validationReason(d);
  const complete = invalidReason === null;

  useEffect(() => {
    onDirtyChange(dirty);
  }, [dirty, onDirtyChange]);

  const analysis = useMemo(() => analyzeFormula(d.text), [d.text]);
  const lineCount = d.text.split("\n").length;

  const set = (patch: Partial<Definition>) => {
    setD((prev) => ({ ...prev, ...patch }));
    setValidated(undefined);
    validate.reset();
  };
  const setParam = (i: number, patch: Partial<Param>) =>
    set({ parameters: d.parameters.map((p, j) => (j === i ? { ...p, ...patch } : p)) });
  const setOut = (i: number, patch: Partial<Out>) =>
    set({ outputs: d.outputs.map((o, j) => (j === i ? { ...o, ...patch } : o)) });

  const accentBar =
    isNew || dirty
      ? "bg-warn"
      : def.archived
        ? "bg-faint/45"
        : builtin
          ? "bg-info/70"
          : "bg-primary";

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
    <div className="flex h-full min-h-0 min-w-0 flex-col gap-3 overflow-hidden">
      {/* 独立滚动内容区 */}
      <div className="min-h-0 flex-1 overflow-y-auto pr-0.5">
        <div className="flex flex-col gap-4 pb-1">
          {/* 主定义卡：标题、编号、公式文本、参数表与输出表 */}
          <Card className="overflow-hidden">
            <div aria-hidden className={cn("h-1 w-full", accentBar)} />

            <div className="flex items-start gap-4 px-5 pt-4 pb-3.5">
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
                  <Tip content={`完整编号：${d.formula_id}（点击复制）`}>
                    <button
                      type="button"
                      onClick={() => copyText("公式编号", d.formula_id)}
                      className="inline-flex items-center gap-1 rounded bg-inset px-1.5 py-0.5 font-mono text-muted-foreground transition-colors hover:bg-overlay/[.06] hover:text-foreground"
                    >
                      <span>{isBuiltin(d) ? d.formula_id : shortId(d.formula_id, "F-")}</span>
                      <Copy className="size-3" />
                    </button>
                  </Tip>
                  <span>·</span>
                  <span className="font-mono">{d.parameters.length} 个参数</span>
                  <span>·</span>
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
                </div>
              </div>

              <div className="flex flex-none items-center gap-1.5">
                <SyntaxReferencePopover />
                {!isNew && (
                  <Button size="sm" variant="secondary" onClick={onCopy}>
                    <Copy />
                    复制为新公式
                  </Button>
                )}
                {!isNew && !readOnly && (
                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <Button size="sm" variant="ghost" aria-label="更多操作" className="px-2">
                        <MoreHorizontal />
                      </Button>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent align="end">
                      <DropdownMenuItem onSelect={() => copyText("公式编号", d.formula_id)}>
                        <Copy />
                        复制完整编号
                      </DropdownMenuItem>
                      <DropdownMenuSeparator />
                      <DropdownMenuItem
                        danger
                        disabled={archive.pending}
                        onSelect={() => setArchiveConfirmOpen(true)}
                      >
                        <Archive />
                        归档公式
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                )}
              </div>
            </div>

            {archive.error && <ErrorBanner error={archive.error} className="mx-5 mb-3" />}

            {/* 公式文本编辑器 */}
            <div className="border-t px-5 py-3.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Label>公式文本</Label>
                  <span className="rounded bg-inset px-1.5 py-0.5 font-mono text-2xs text-faint">
                    {lineCount} 行
                  </span>
                  {analysis.diagnostics.length > 0 && (
                    <Badge tone="warn">{analysis.diagnostics.length} 处前端提示</Badge>
                  )}
                </div>
                {!readOnly && (
                  <span className="text-2xs text-faint">
                    <code className="font-mono text-syntax-output">名称:</code> 输出 ·{" "}
                    <code className="font-mono text-syntax-variable">名称:=</code> 中间变量 ·{" "}
                    <code className="font-mono">{"{…}"}</code> 注释 · 未声明标识符自动成为参数
                  </span>
                )}
              </div>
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
            </div>

            {/* 参数与输出配置区 */}
            <div className="grid grid-cols-1 gap-5 border-t px-5 py-4 xl:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
              {/* 参数定义 */}
              <div className="min-w-0">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5">
                    <Label>参数</Label>
                    <Count n={d.parameters.length} />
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

              {/* 输出定义 */}
              <div className="min-w-0">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5">
                    <Label>输出</Label>
                    <Count n={d.outputs.length} />
                  </div>
                  <span className="text-2xs text-faint">由文本自动识别</span>
                </div>
                {d.outputs.length ? (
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

          {/* 试算工坊：支持多输出同时试算与一键套用预设 */}
          <TrialCard def={d} presets={presetsList} presetFill={trialPresetFill} />

          {/* 参数预设与工作流引用：宽屏并排，紧凑浏览 */}
          {!isNew && (
            <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
              <PresetsCard
                def={def}
                readOnly={!!def.archived}
                presets={presets}
                onApplyPreset={handleApplyPresetToTrial}
              />
              <ReferencesCard formulaId={def.formula_id} />
            </div>
          )}
        </div>
      </div>

      {/* 吸底保存坞：始终停留在视口底部，无需滚动找保存按钮 */}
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
                    {isNew ? "新建公式草稿，校验或直接保存生效" : "公式已修改，保存后下一轮生效"}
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
                      setD(def);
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
                  disabled={!complete || validate.pending}
                  onClick={async () => {
                    setLastCommand("validate");
                    const r = await validate.run(d);
                    if (r?.valid) {
                      setValidated(snapshot);
                      toast.success("校验通过", d.name.trim() || "公式定义有效");
                    }
                  }}
                >
                  {validate.pending ? "校验中…" : "校验"}
                </Button>
                <Button
                  variant="primary"
                  disabled={!complete || !dirty || save.pending}
                  onClick={async () => {
                    validate.reset();
                    setLastCommand("save");
                    const saved = await save.run(d);
                    if (saved) {
                      setReceipt({ draft: snapshot, entries: saved.affected_entries });
                      toast.success("已保存公式", saved.definition.name);
                      onSaved(saved.definition);
                    }
                  }}
                >
                  {save.pending ? "保存中…" : save.uncertain ? "重试" : "保存公式"}
                </Button>
              </div>
            </div>
          )}
        </Card>
      )}

      {/* 归档确认弹窗：替代原生 window.confirm */}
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
              <span className="text-faint">包含输出</span>
              <span className="font-mono text-foreground">
                {def.outputs.map((o) => o.name).join("、") || "—"}
              </span>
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

/** 语法速查浮层：直接从 formula-language 词表展示全部函数、字段与逻辑关键字。 */
function SyntaxReferencePopover() {
  const [tab, setTab] = useState<"functions" | "fields" | "syntax">("functions");
  const [search, setSearch] = useState("");
  const kw = search.trim().toLowerCase();

  const filteredFunctions = useMemo(
    () =>
      FUNCTIONS.filter(
        (fn) => !kw || fn.name.toLowerCase().includes(kw) || fn.summary.toLowerCase().includes(kw),
      ),
    [kw],
  );
  const filteredFields = useMemo(
    () =>
      FIELDS.filter(
        (f) => !kw || f.name.toLowerCase().includes(kw) || f.summary.toLowerCase().includes(kw),
      ),
    [kw],
  );

  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button size="sm" variant="ghost">
          <BookOpen />
          语法速查
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="flex max-h-[420px] w-[420px] flex-col">
        <div className="flex items-center justify-between gap-2 border-b border-border-soft px-3.5 py-2.5">
          <span className="text-xs font-semibold text-foreground">通达信公式子集速查</span>
          <Tabs value={tab} onValueChange={(next) => setTab(next as typeof tab)}>
            <TabsList aria-label="语法速查分类" className="gap-1 bg-transparent p-0">
              {(
                [
                  ["functions", `函数 ${FUNCTIONS.length}`],
                  ["fields", `字段 ${FIELDS.length}`],
                  ["syntax", "语法"],
                ] as const
              ).map(([k, label]) => (
                <TabsTrigger
                  key={k}
                  value={k}
                  className="rounded px-2 py-0.5 text-2xs data-[state=active]:bg-secondary data-[state=active]:ring-input"
                >
                  {label}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
        </div>

        {tab !== "syntax" && (
          <div className="border-b border-border-soft p-2">
            <div className="relative">
              <Search
                aria-hidden
                className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
              />
              <Input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder={tab === "functions" ? "搜索函数名或用途" : "搜索行情/持仓字段"}
                aria-label="搜索语法速查"
                className="h-7 bg-inset/60 pl-8 text-2xs"
              />
            </div>
          </div>
        )}

        <div className="min-h-0 flex-1 overflow-y-auto p-2">
          {tab === "functions" ? (
            filteredFunctions.length ? (
              <ul className="space-y-1">
                {filteredFunctions.map((fn) => (
                  <li key={fn.name} className="rounded-md px-2.5 py-1.5 hover:bg-overlay/[.03]">
                    <div className="font-mono text-xs">
                      <span className="font-semibold text-syntax-function">{fn.name}</span>
                      <span className="text-muted-foreground">({fn.params.join(", ")})</span>
                    </div>
                    <p className="mt-0.5 text-xs text-faint">{fn.summary}</p>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="py-6 text-center text-2xs text-faint">没有匹配的函数</p>
            )
          ) : tab === "fields" ? (
            filteredFields.length ? (
              <ul className="space-y-1">
                {filteredFields.map((f) => (
                  <li key={f.name} className="flex items-start justify-between gap-2 rounded-md px-2.5 py-1.5 hover:bg-overlay/[.03]">
                    <div className="min-w-0">
                      <span className="font-mono text-xs font-semibold text-syntax-field">{f.name}</span>
                      <p className="mt-0.5 text-xs text-faint">{f.summary}</p>
                    </div>
                    <Badge className="flex-none">{FIELD_GROUP_LABELS[f.group]}</Badge>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="py-6 text-center text-2xs text-faint">没有匹配的字段</p>
            )
          ) : (
            <div className="space-y-3 p-1.5 text-2xs leading-relaxed text-body">
              <div>
                <p className="font-semibold text-foreground">语句声明</p>
                <ul className="mt-1 space-y-1 text-muted-foreground">
                  <li>
                    <code className="font-mono text-syntax-output">名称:表达式;</code> — 声明输出，可在节点中引用。
                  </li>
                  <li>
                    <code className="font-mono text-syntax-variable">名称:=表达式;</code> — 声明中间变量，不作为输出暴露。
                  </li>
                  <li>
                    <code className="font-mono">{"{注释内容}"}</code> — 花括号包裹注释，忽略执行。
                  </li>
                  <li>末尾单行未命名表达式视为单输出公式。</li>
                </ul>
              </div>
              <div>
                <p className="font-semibold text-foreground">逻辑与比较</p>
                <div className="mt-1 flex flex-wrap gap-1.5">
                  {KEYWORDS.map((k) => (
                    <span key={k.name} className="rounded bg-inset px-2 py-0.5 font-mono">
                      <span className="font-semibold text-syntax-keyword">{k.name}</span> {k.summary}
                    </span>
                  ))}
                  <span className="rounded bg-inset px-2 py-0.5 font-mono text-muted-foreground">
                    {"> < = <> >= <="}
                  </span>
                </div>
              </div>
              <p className="text-faint">提示：编辑器内按 Ctrl+空格 可触发完整补全，悬停或输入函数括号时底部显示签名提示。</p>
            </div>
          )}
        </div>
      </PopoverContent>
    </Popover>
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
  // 只读时显示纯文本：禁用态输入框透明度过低，读不清。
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
      <Select value={p.kind} onValueChange={(next) => onChange({ kind: next as Param["kind"] })}>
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
              <Badge tone={o.kind === "signal" ? "live" : "mute"}>{o.kind === "signal" ? "信号" : "数值"}</Badge>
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
      <Select value={o.kind} onValueChange={(next) => onChange({ kind: next as Out["kind"] })}>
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

/** 交互式试算工坊：支持单选或多选输出、快速套用已存预设，结果区按输出分卡片直观呈现。 */
function TrialCard({
  def,
  presets,
  presetFill,
}: {
  def: Definition;
  presets: Preset[];
  presetFill?: { seq: number; values: Record<string, number> };
}) {
  const [selectedOutputs, setSelectedOutputs] = useState<string[]>(() => def.outputs.map((o) => o.name));
  const [market, setMarket] = useState<"SH" | "SZ">("SH");
  const [code, setCode] = useState("");
  const [inputs, setInputs] = useState<InputSpec>({
    period: "day",
    adjustment: "none",
    include_in_progress: false,
    window: 120,
  });
  const [params, setParams] = useState<Record<string, number>>({});
  const [result, setResult] = useState<{
    subject: string;
    period: InputSpec["period"];
    adjustment: InputSpec["adjustment"];
    window: number;
    value: TrialValue;
  }>();
  const trial = useAction(api.trialFormula);

  useEffect(() => {
    if (presetFill) setParams(presetFill.values);
  }, [presetFill]);

  const allOutputNames = def.outputs.map((o) => o.name).filter((n) => n.trim() !== "");
  const activeOutputs = useMemo(() => {
    const validSet = new Set(allOutputNames);
    const kept = selectedOutputs.filter((n) => validSet.has(n));
    return kept.length > 0 ? kept : allOutputNames;
  }, [allOutputNames, selectedOutputs]);

  const hasCustomParams = Object.keys(params).length > 0;
  const trialDisabledReason = !/^\d{6}$/.test(code)
    ? "填写 6 位证券代码后试算"
    : activeOutputs.length === 0
      ? "公式至少需要一个输出才可试算"
      : inputs.window < 1
        ? "窗口根数需不少于 1"
        : null;
  const valid = trialDisabledReason === null;

  return (
    <Card className="overflow-hidden">
      <CardHeader
        title={
          <span className="inline-flex items-center gap-1.5">
            <FlaskConical aria-hidden className="size-3.5 text-info" />
            试算
          </span>
        }
        hint="用当前编辑内容（未保存也可）对一只证券试算，不影响任何工作流"
      />
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          const parameters = Object.fromEntries(def.parameters.map((p) => [p.name, params[p.name] ?? p.default]));
          const r = await trial.run({
            definition: def,
            use: { formula_id: def.formula_id, outputs: activeOutputs, parameters, inputs },
            subject: { market, code },
          });
          if (r) {
            setResult({
              subject: `${market}${code}`,
              period: inputs.period,
              adjustment: inputs.adjustment,
              window: inputs.window,
              value: r,
            });
          }
        }}
      >
        <div className="flex flex-col gap-3.5 px-5 py-3.5">
          {/* 证券与行情口径 */}
          <div className="flex flex-wrap items-end gap-x-3 gap-y-2.5">
            <Field label="证券">
              <span className="flex w-44">
                <Select value={market} onValueChange={(next) => setMarket(next as "SH" | "SZ")}>
                  <SelectTrigger aria-label="交易所" className="w-[62px] flex-none rounded-r-none border-r-0 px-2">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectGroup>
                      <SelectItem value="SH">SH</SelectItem>
                      <SelectItem value="SZ">SZ</SelectItem>
                    </SelectGroup>
                  </SelectContent>
                </Select>
                <Input
                  aria-label="试算证券代码"
                  className="min-w-0 flex-1 rounded-l-none font-mono"
                  placeholder="600519"
                  value={code}
                  onChange={(e) => setCode(e.target.value.trim())}
                />
              </span>
            </Field>
            <Field label="周期">
              <Select
                value={inputs.period}
                onValueChange={(next) => setInputs({ ...inputs, period: next as InputSpec["period"] })}
              >
                <SelectTrigger aria-label="试算周期" className="w-24">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectGroup>
                    {(Object.keys(PERIOD) as InputSpec["period"][]).map((k) => (
                      <SelectItem key={k} value={k}>
                        {PERIOD[k]}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </Field>
            <Field label="复权">
              <Select
                value={inputs.adjustment}
                onValueChange={(next) => setInputs({ ...inputs, adjustment: next as InputSpec["adjustment"] })}
              >
                <SelectTrigger aria-label="试算复权" className="w-24">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectGroup>
                    {(Object.keys(ADJUST) as InputSpec["adjustment"][]).map((k) => (
                      <SelectItem key={k} value={k}>
                        {ADJUST[k]}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </Field>
            <Field label="窗口（根）">
              <span className="w-20">
                <NumberInput
                  aria-label="试算窗口"
                  integer
                  value={inputs.window}
                  onChange={(v) => setInputs({ ...inputs, window: v })}
                />
              </span>
            </Field>
            <FormLabel className="flex h-8 cursor-pointer items-center gap-2 text-2xs font-normal text-muted-foreground">
              <Checkbox
                className="size-3.5"
                checked={inputs.include_in_progress}
                onCheckedChange={(v) => setInputs({ ...inputs, include_in_progress: v === true })}
              />
              含未完成的当前 K 线
            </FormLabel>
          </div>

          {/* 输出勾选芯片 */}
          {allOutputNames.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft pt-3">
              <span className="mr-1 text-2xs text-faint">试算输出</span>
              <ToggleGroup
                type="multiple"
                aria-label="试算输出选择"
                value={activeOutputs}
                onValueChange={(next) => {
                  if (next.length > 0) {
                    setSelectedOutputs(allOutputNames.filter((n) => next.includes(n)));
                  }
                }}
                className="flex flex-wrap items-center gap-1.5 rounded-none bg-transparent p-0"
              >
                {def.outputs.map((o) => {
                  if (!o.name.trim()) return null;
                  return (
                    <ToggleGroupItem
                      key={o.name}
                      value={o.name}
                      className="inline-flex h-7 items-center gap-1.5 rounded-md border border-border-soft bg-inset/50 px-2.5 text-2xs data-[state=on]:border-primary/45 data-[state=on]:bg-primary/10 data-[state=on]:font-medium data-[state=on]:text-foreground data-[state=on]:ring-0"
                    >
                      <span className="font-mono">{o.name}</span>
                      <span className={cn("text-2xs", o.kind === "signal" ? "text-info" : "text-faint")}>
                        {o.kind === "signal" ? "信号" : "数值"}
                      </span>
                    </ToggleGroupItem>
                  );
                })}
              </ToggleGroup>
              {allOutputNames.length > 1 && activeOutputs.length < allOutputNames.length && (
                <button
                  type="button"
                  onClick={() => setSelectedOutputs(allOutputNames)}
                  className="ml-1 text-2xs text-info hover:underline"
                >
                  全选
                </button>
              )}
            </div>
          )}

          {/* 试算参数与快捷预设套用 */}
          {def.parameters.length > 0 && (
            <div className="flex flex-col gap-2.5 border-t border-border-soft pt-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-2xs text-faint">试算参数</span>
                  {presets.length > 0 && (
                    <>
                      <span className="text-2xs text-faint">· 套用预设：</span>
                      {presets.map((p) => (
                        <button
                          key={p.preset_id}
                          type="button"
                          onClick={() => {
                            const next: Record<string, number> = {};
                            for (const [k, v] of Object.entries(p.parameters as Record<string, unknown>)) {
                              if (typeof v === "number") next[k] = v;
                            }
                            setParams(next);
                          }}
                          className="rounded-md border border-border-soft bg-inset px-2 py-0.5 text-2xs text-body transition-colors hover:border-primary/40 hover:bg-primary/8"
                        >
                          {p.name}
                        </button>
                      ))}
                    </>
                  )}
                </div>
                {hasCustomParams && (
                  <button
                    type="button"
                    onClick={() => setParams({})}
                    className="text-2xs text-muted-foreground hover:text-foreground"
                  >
                    重置为默认值
                  </button>
                )}
              </div>
              <div className="flex flex-wrap items-end gap-x-3 gap-y-2.5">
                {def.parameters.map((p) => (
                  <Field
                    key={p.name}
                    label={
                      <>
                        <span className="font-mono text-syntax-parameter">{p.name || "?"}</span>
                        <span className="ml-1.5 text-faint">
                          {p.minimum}–{p.maximum}
                        </span>
                      </>
                    }
                  >
                    <span className="w-24">
                      <NumberInput
                        aria-label={`试算参数 ${p.name}`}
                        integer={p.kind === "integer"}
                        value={params[p.name] ?? p.default}
                        onChange={(v) => setParams({ ...params, [p.name]: v })}
                      />
                    </span>
                  </Field>
                ))}
              </div>
            </div>
          )}
        </div>

        {/* 试算结果与触发底栏 */}
        <div className="flex flex-wrap items-center gap-3 border-t border-border-soft bg-inset/35 px-5 py-3">
          <div className="min-w-0 flex-1">
            {trial.error ? (
              <FormulaErrorBanner error={trial.error} />
            ) : !result ? (
              <span className="text-2xs text-faint">{trialDisabledReason ?? "点击右侧按钮立即试算"}</span>
            ) : (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2 text-2xs text-faint">
                  <span className="font-mono font-semibold text-foreground">{result.subject}</span>
                  <span>
                    {PERIOD[result.period]} · {ADJUST[result.adjustment]} · {result.window} 根
                  </span>
                  {result.value.inputs.length > 0 && (
                    <span className="truncate font-mono">
                      来源 {result.value.inputs.map((s) => `${s.source} ${s.trading_date}`).join("；")}
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap gap-2">
                  {result.value.use.outputs.map((outName) => {
                    const outKind = def.outputs.find((o) => o.name === outName)?.kind;
                    const rawVal = result.value.outputs[outName];
                    const triggered = outKind === "signal" && Boolean(rawVal);
                    return (
                      <div
                        key={outName}
                        className={cn(
                          "flex items-center gap-2 rounded-md border bg-card px-3 py-1.5",
                          outKind === "signal" && triggered && "border-ok/35 bg-ok/[.06]",
                        )}
                      >
                        <span className="font-mono text-2xs text-muted-foreground">{outName}</span>
                        {outKind === "signal" ? (
                          <Badge tone={triggered ? "ok" : "mute"} dot={triggered}>
                            {triggered ? "1 · 触发" : "0 · 未触发"}
                          </Badge>
                        ) : (
                          <b className="font-mono text-sm font-semibold text-foreground tabular-nums">{rawVal}</b>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>

          <Button type="submit" variant="primary" className="flex-none" disabled={!valid || trial.pending}>
            <Play />
            {trial.pending ? "试算中…" : trial.uncertain ? "重试" : "试算"}
          </Button>
        </div>
      </form>
    </Card>
  );
}

function PresetsCard({
  def,
  readOnly,
  presets,
  onApplyPreset,
}: {
  def: Definition;
  readOnly: boolean;
  presets: Poll<{ items: Preset[]; total: number; refreshed_at: string } | undefined>;
  onApplyPreset: (preset: Preset) => void;
}) {
  const remove = useAction(api.deletePreset);
  const [addOpen, setAddOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Preset | null>(null);
  const list = presets.data?.items ?? [];
  const canAdd = !readOnly && def.parameters.length > 0;

  return (
    <Card className="flex flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            参数预设
            <Count n={list.length} />
          </>
        }
        hint="节点引用时可直接选用，也可一键填入试算"
        aside={
          canAdd && (
            <Button size="sm" variant="secondary" onClick={() => setAddOpen(true)}>
              <Plus />
              新增预设
            </Button>
          )
        }
      />

      <div className="flex-1">
        {presets.loading && !presets.data ? (
          <div className="space-y-2 p-4">
            <Skeleton className="h-9 w-full" />
            <Skeleton className="h-9 w-full" />
          </div>
        ) : presets.error && list.length === 0 ? (
          <EmptyState
            compact
            tone="warn"
            title="参数预设读取失败"
            description={presets.error.problem.message}
            action={
              <Button size="sm" variant="secondary" onClick={presets.refresh}>
                <RefreshCw />
                重试
              </Button>
            }
          />
        ) : list.length > 0 ? (
          <ul>
            {list.map((p) => {
              const entries = Object.entries(p.parameters as Record<string, unknown>);
              return (
                <li
                  key={p.preset_id}
                  className="flex items-center gap-2 border-b border-border-soft px-4 py-2.5 last:border-b-0"
                >
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-xs font-semibold text-foreground">{p.name}</div>
                    <div className="mt-1 flex flex-wrap gap-1">
                      {entries.map(([k, v]) => (
                        <span
                          key={k}
                          className="rounded bg-inset px-1.5 py-0.5 font-mono text-2xs text-muted-foreground"
                        >
                          <span className="text-syntax-parameter">{k}</span>={String(v)}
                        </span>
                      ))}
                    </div>
                  </div>
                  <div className="flex flex-none items-center gap-1">
                    <Tip content="将此预设参数填入上方试算区">
                      <Button size="sm" variant="ghost" onClick={() => onApplyPreset(p)}>
                        填入试算
                      </Button>
                    </Tip>
                    {!readOnly && (
                      <Tip content={`删除预设「${p.name}」`}>
                        <button
                          type="button"
                          aria-label={`删除预设 ${p.name}`}
                          disabled={remove.pending}
                          onClick={() => setDeleteTarget(p)}
                          className="grid size-7 place-items-center rounded-md text-faint transition-colors hover:bg-destructive/10 hover:text-fail-fg disabled:opacity-45"
                        >
                          <Trash2 className="size-3.5" />
                        </button>
                      </Tip>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        ) : (
          <EmptyState
            compact
            icon={SlidersHorizontal}
            title="尚无参数预设"
            description={
              readOnly
                ? "已归档公式不可新增预设"
                : !def.parameters.length
                  ? "当前公式未定义外部参数，无需配置预设"
                  : "把常用参数组合保存为预设，在工作流节点与试算中一键复用"
            }
            action={
              canAdd && (
                <Button size="sm" variant="secondary" onClick={() => setAddOpen(true)}>
                  <Plus />
                  新增预设
                </Button>
              )
            }
          />
        )}
      </div>

      {remove.error && <ErrorBanner error={remove.error} className="mx-4 mb-3" />}

      {/* 新增参数预设模态弹窗 */}
      <AddPresetDialog
        open={addOpen}
        onOpenChange={setAddOpen}
        def={def}
        onCreated={() => presets.refresh()}
      />

      {/* 删除参数预设确认弹窗 */}
      <ConfirmDialog
        open={!!deleteTarget}
        onOpenChange={(open) => !open && setDeleteTarget(null)}
        tone="danger"
        title={deleteTarget ? `删除参数预设「${deleteTarget.name}」？` : "删除参数预设"}
        description="删除后节点仍保留已复制的参数值，但下拉列表中不再提供该预设。"
        details={
          deleteTarget && (
            <div className="flex flex-wrap gap-1.5 font-mono">
              {Object.entries(deleteTarget.parameters as Record<string, unknown>).map(([k, v]) => (
                <span key={k} className="rounded bg-card px-1.5 py-0.5 text-foreground">
                  {k}={String(v)}
                </span>
              ))}
            </div>
          )
        }
        confirmLabel="确认删除"
        pending={remove.pending}
        onConfirm={async () => {
          if (!deleteTarget) return;
          if (await remove.run(def.formula_id, deleteTarget.preset_id)) {
            toast.success("已删除参数预设", deleteTarget.name);
            presets.refresh();
          }
        }}
      />
    </Card>
  );
}

function AddPresetDialog({
  open,
  onOpenChange,
  def,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  def: Definition;
  onCreated: () => void;
}) {
  const save = useAction(api.savePreset);
  const [presetId, setPresetId] = useState(() => newCommandKey());
  const [name, setName] = useState("");
  const [values, setValues] = useState<Record<string, number>>({});

  useEffect(() => {
    if (open) {
      setPresetId(newCommandKey());
      setName("");
      setValues({});
      save.reset();
    }
  }, [open, save.reset]);

  const invalidParam = def.parameters.find((p) => {
    const v = values[p.name] ?? p.default;
    return v < p.minimum || v > p.maximum;
  });
  const disabledReason = !name.trim()
    ? "请填写预设名称"
    : invalidParam
      ? `参数「${invalidParam.name}」需在 ${invalidParam.minimum}–${invalidParam.maximum} 范围内`
      : null;

  return (
    <Dialog open={open} onOpenChange={(next) => !save.pending && onOpenChange(next)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>新增参数预设</DialogTitle>
          <DialogDescription>为「{def.name}」保存一组命名参数组合，供工作流节点与试算快捷选用。</DialogDescription>
        </DialogHeader>

        <form
          className="space-y-4"
          onSubmit={async (e) => {
            e.preventDefault();
            if (disabledReason) return;
            const parameters = Object.fromEntries(def.parameters.map((p) => [p.name, values[p.name] ?? p.default]));
            const saved = await save.run({
              preset_id: presetId,
              formula_id: def.formula_id,
              name: name.trim(),
              parameters,
            });
            if (saved) {
              toast.success("已新增参数预设", saved.name);
              onCreated();
              onOpenChange(false);
            }
          }}
        >
          <Field label="预设名称">
            <Input
              aria-label="预设名称"
              placeholder="如 短线灵敏、中线稳健"
              value={name}
              onChange={(e) => setName(e.target.value)}
              autoFocus
            />
          </Field>

          <div className="space-y-2">
            <span className="text-2xs font-medium text-muted-foreground">参数取值</span>
            <div className="grid grid-cols-2 gap-3 rounded-lg border border-border-soft bg-inset/40 p-3">
              {def.parameters.map((p) => {
                const v = values[p.name] ?? p.default;
                const bad = v < p.minimum || v > p.maximum;
                return (
                  <Field
                    key={p.name}
                    label={
                      <span className="flex items-center justify-between gap-1">
                        <span className="font-mono font-medium text-syntax-parameter">{p.name}</span>
                        <span className={cn("font-mono", bad ? "text-warn-fg" : "text-faint")}>
                          {p.minimum}–{p.maximum}
                        </span>
                      </span>
                    }
                  >
                    <NumberInput
                      aria-label={`预设参数 ${p.name}`}
                      integer={p.kind === "integer"}
                      value={v}
                      onChange={(nextVal) => setValues((prev) => ({ ...prev, [p.name]: nextVal }))}
                    />
                  </Field>
                );
              })}
            </div>
          </div>

          {save.error && <ErrorBanner error={save.error} />}

          <DialogFooter className="items-center justify-between gap-2">
            <span className="min-w-0 truncate text-2xs text-warn-fg">{disabledReason ?? ""}</span>
            <div className="flex flex-none items-center gap-2">
              <Button variant="ghost" disabled={save.pending} onClick={() => onOpenChange(false)}>
                取消
              </Button>
              <Button type="submit" variant="primary" disabled={!!disabledReason || save.pending}>
                {save.pending ? "保存中…" : save.uncertain ? "重试" : "保存预设"}
              </Button>
            </div>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ReferencesCard({ formulaId }: { formulaId: string }) {
  const refs = usePoll((s) => api.references(formulaId, { limit: 100 }, s), [formulaId], {
    topics: ["formulas", "workflows"],
  });
  const workflows = usePoll((s) => api.workflows({ limit: 200 }, s), [], { topics: ["workflows"] });
  const list: Reference[] = refs.data?.items ?? [];
  const wfName = (id: string) => workflows.data?.items.find((w) => w.workflow_id === id)?.name ?? shortId(id, "W-");

  return (
    <Card className="flex flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            工作流引用
            <Count n={list.length} />
          </>
        }
        hint="哪些工作流修订的节点正在使用此公式"
      />
      <div className="flex-1">
        {refs.loading && !refs.data ? (
          <div className="space-y-2 p-4">
            <Skeleton className="h-9 w-full" />
            <Skeleton className="h-9 w-full" />
          </div>
        ) : refs.error && list.length === 0 ? (
          <EmptyState
            compact
            tone="warn"
            title="引用列表读取失败"
            description={refs.error.problem.message}
            action={
              <Button size="sm" variant="secondary" onClick={refs.refresh}>
                <RefreshCw />
                重试
              </Button>
            }
          />
        ) : list.length > 0 ? (
          <ul>
            {list.map((r, i) => (
              <li
                key={`${r.workflow_id}-${r.revision_id}-${r.node_id}-${i}`}
                className="flex flex-wrap items-center gap-x-2.5 gap-y-1 border-b border-border-soft px-4 py-2.5 text-xs last:border-b-0"
              >
                <a
                  href={`#/workflows/${r.workflow_id}`}
                  className="inline-flex items-center gap-0.5 font-medium text-info hover:underline"
                >
                  {wfName(r.workflow_id)}
                  <ArrowUpRight className="size-3" />
                </a>
                <Tip content={`修订 ${r.revision_id} · 节点 ${r.node_id}`}>
                  <span className="rounded bg-inset px-1.5 py-0.5 font-mono text-2xs text-faint">
                    {shortId(r.revision_id, "r-")} · {r.node_id}
                  </span>
                </Tip>
                <div className="ml-auto flex items-center gap-1.5 text-2xs text-muted-foreground">
                  <Badge tone={r.context === "candidate" ? "live" : "mute"}>
                    {r.context === "candidate" ? "候选" : "持仓"}
                  </Badge>
                  <span className="font-mono">
                    {r.use.outputs.join("、")} · {PERIOD[r.use.inputs.period]}
                  </span>
                </div>
              </li>
            ))}
          </ul>
        ) : (
          <EmptyState
            compact
            icon={GitBranch}
            title="暂无工作流引用"
            description="在工作流图编辑器的筛选或排序节点中选择此公式后，引用关系会显示在这里"
          />
        )}
      </div>
    </Card>
  );
}

function FormulaErrorBanner({ error, className }: { error: ApiError | undefined; className?: string }) {
  if (!error) return null;
  if (error.problem.code === "commit_unknown") {
    return <ErrorBanner error={error} className={className} />;
  }
  const where = [
    error.problem.line && `第 ${error.problem.line} 行`,
    error.problem.column && `第 ${error.problem.column} 列`,
  ]
    .filter(Boolean)
    .join("");
  return (
    <Banner tone="fail" variant="inline" role="alert" className={className}>
      {where ? `${where}：` : ""}
      {error.problem.message}
    </Banner>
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

function Count({ n }: { n: number }) {
  return (
    <span className="inline-grid h-[17px] min-w-[18px] place-items-center rounded-[5px] border bg-overlay/5 px-1.5 font-mono text-2xs font-medium text-muted-foreground">
      {n}
    </span>
  );
}

function Label({ children }: { children: ReactNode }) {
  return <span className="text-xs font-semibold text-body">{children}</span>;
}

function Field({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <FormLabel className="flex min-w-0 flex-col gap-1 font-normal">
      <span className="text-2xs text-faint">{label}</span>
      {children}
    </FormLabel>
  );
}
