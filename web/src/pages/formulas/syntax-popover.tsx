/**
 * 通达信公式子集语法速查浮层：
 * - 编辑态下点击任意函数、字段或逻辑关键字，直接插入到公式编辑器当前光标位置并自动进入括号；
 * - 只读模板下点击复制对应标识符。
 */
import { BookOpen, CornerDownLeft, Search } from "lucide-react";
import { useMemo, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { copyText } from "@/lib/clipboard";
import { useFieldCatalog } from "@/lib/field-catalog";
import { FIELD_GROUP_LABELS, getFields, getFunctions, getKeywords, type FieldGroup } from "@/lib/formula-language";

const FIELD_GROUP_ORDER: readonly FieldGroup[] = [
  "history",
  "facts",
  "extension",
  "market_breadth",
  "position",
];

export function SyntaxReferencePopover({
  readOnly,
  onInsert,
}: {
  readOnly?: boolean;
  onInsert?: (snippet: string, caretDelta?: number) => void;
}) {
  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<"functions" | "fields" | "syntax">("functions");
  const [fieldGroup, setFieldGroup] = useState<"all" | FieldGroup>("all");
  const [search, setSearch] = useState("");
  const catalog = useFieldCatalog();
  const functions = getFunctions();
  const fields = getFields();
  const keywords = getKeywords();
  const kw = search.trim().toLowerCase();

  const availableGroups = useMemo(
    () => FIELD_GROUP_ORDER.filter((group) => fields.some((f) => f.group === group)),
    [catalog, fields],
  );
  const filteredFunctions = useMemo(
    () =>
      functions.filter(
        (fn) => !kw || fn.name.toLowerCase().includes(kw) || fn.summary.toLowerCase().includes(kw),
      ),
    [catalog, functions, kw],
  );
  const filteredFields = useMemo(
    () =>
      fields.filter((f) => {
        if (fieldGroup !== "all" && f.group !== fieldGroup) return false;
        if (!kw) return true;
        return [
          f.name,
          f.summary,
          FIELD_GROUP_LABELS[f.group],
          ...(f.keywords ?? []),
        ]
          .join(" ")
          .toLowerCase()
          .includes(kw);
      }),
    [catalog, fields, fieldGroup, kw],
  );

  const triggerInsert = async (snippet: string, caretDelta = 0) => {
    if (!readOnly && onInsert) {
      onInsert(snippet, caretDelta);
      setOpen(false);
      return;
    }
    await copyText("语法片段", snippet);
  };

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={
          <Button size="sm" variant="ghost">
            <BookOpen />
            语法速查
          </Button>
        }
      />
      <PopoverContent align="end" className="flex max-h-[430px] w-[420px] flex-col p-0">
        <div className="flex items-center justify-between gap-2 border-b border-border-soft px-3.5 py-2.5">
          <span className="text-xs font-semibold text-foreground">通达信公式子集速查</span>
          <Tabs value={tab} onValueChange={(next) => setTab(next as typeof tab)}>
            <TabsList aria-label="语法速查分类" className="gap-1 border-0 bg-transparent p-0">
              {(
                [
                  ["functions", `函数 ${functions.length}`],
                  ["fields", `字段 ${fields.length}`],
                  ["syntax", "语法"],
                ] as const
              ).map(([k, label]) => (
                <TabsTrigger
                  key={k}
                  value={k}
                  className="rounded px-2 py-0.5 text-2xs data-active:bg-secondary data-active:ring-input"
                >
                  {label}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
        </div>

        {tab !== "syntax" && (
          <div className="space-y-1.5 border-b border-border-soft p-2">
            <div className="relative">
              <Search
                aria-hidden
                className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
              />
              <Input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder={tab === "functions" ? "搜索函数名或用途（点击直接插入）" : "搜索行情/广度/持仓字段（点击直接插入）"}
                aria-label="搜索语法速查"
                className="h-7 bg-inset/60 pl-8 text-2xs"
              />
            </div>
            {tab === "fields" && availableGroups.length > 1 && (
              <div role="group" aria-label="字段分组筛选" className="flex flex-wrap gap-1">
                <button
                  type="button"
                  aria-pressed={fieldGroup === "all"}
                  onClick={() => setFieldGroup("all")}
                  className={`rounded px-1.5 py-0.5 text-[10px] transition-colors ${
                    fieldGroup === "all"
                      ? "bg-secondary font-medium text-foreground ring-1 ring-input"
                      : "bg-inset text-faint hover:text-foreground"
                  }`}
                >
                  全部
                </button>
                {availableGroups.map((group) => (
                  <button
                    key={group}
                    type="button"
                    aria-pressed={fieldGroup === group}
                    onClick={() => setFieldGroup(group)}
                    className={`rounded px-1.5 py-0.5 text-[10px] transition-colors ${
                      fieldGroup === group
                        ? "bg-secondary font-medium text-foreground ring-1 ring-input"
                        : "bg-inset text-faint hover:text-foreground"
                    }`}
                  >
                    {FIELD_GROUP_LABELS[group]}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        <div className="min-h-0 flex-1 overflow-y-auto p-2">
          {tab === "functions" ? (
            filteredFunctions.length ? (
              <ul className="space-y-1">
                {filteredFunctions.map((fn) => (
                  <li key={fn.name}>
                    <button
                      type="button"
                      aria-label={`${readOnly ? "复制" : "插入"} ${fn.name}`}
                      onClick={() => void triggerInsert(`${fn.name}()`, fn.params.length > 0 ? -1 : 0)}
                      className="group flex w-full items-start justify-between gap-2 rounded-md px-2.5 py-1.5 text-left transition-colors hover:bg-overlay/[.04]"
                    >
                      <div className="min-w-0">
                        <div className="font-mono text-xs">
                          <span className="font-semibold text-syntax-function">{fn.name}</span>
                          <span className="text-muted-foreground">({fn.params.join(", ")})</span>
                        </div>
                        <p className="mt-0.5 text-xs text-faint">{fn.summary}</p>
                      </div>
                      <span className="mt-0.5 inline-flex flex-none items-center gap-0.5 rounded bg-overlay/[.05] px-1.5 py-0.5 text-[10px] text-faint opacity-0 transition-opacity group-hover:opacity-100">
                        <CornerDownLeft className="size-2.5" />
                        {readOnly ? "复制" : "插入"}
                      </span>
                    </button>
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
                  <li key={f.name}>
                    <button
                      type="button"
                      aria-label={`${readOnly ? "复制" : "插入"} ${f.name}`}
                      onClick={() => void triggerInsert(f.name)}
                      className="group flex w-full items-start justify-between gap-2 rounded-md px-2.5 py-1.5 text-left transition-colors hover:bg-overlay/[.04]"
                    >
                      <div className="min-w-0">
                        <span className="font-mono text-xs font-semibold text-syntax-field">{f.name}</span>
                        <p className="mt-0.5 text-xs text-faint">{f.summary}</p>
                      </div>
                      <div className="flex flex-none items-center gap-1.5">
                        <span className="inline-flex items-center gap-0.5 rounded bg-overlay/[.05] px-1.5 py-0.5 text-[10px] text-faint opacity-0 transition-opacity group-hover:opacity-100">
                          <CornerDownLeft className="size-2.5" />
                          {readOnly ? "复制" : "插入"}
                        </span>
                        <Badge className="flex-none">{FIELD_GROUP_LABELS[f.group]}</Badge>
                      </div>
                    </button>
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
                  <li>末尾未命名表达式默认视为单输出。勾选「仅筛选」时不生成输出，只能有一个末尾未命名表达式，且结果须为 0 或 1。</li>
                </ul>
              </div>
              <div>
                <p className="font-semibold text-foreground">逻辑与比较</p>
                <div className="mt-1 flex flex-wrap gap-1.5">
                  {keywords.map((k) => (
                    <button
                      key={k.name}
                      type="button"
                      onClick={() => void triggerInsert(` ${k.name} `)}
                      className="rounded bg-inset px-2 py-0.5 font-mono transition-colors hover:bg-overlay/[.08]"
                    >
                      <span className="font-semibold text-syntax-keyword">{k.name}</span> {k.summary}
                    </button>
                  ))}
                  <span className="rounded bg-inset px-2 py-0.5 font-mono text-muted-foreground">
                    {"> < = <> >= <="}
                  </span>
                </div>
              </div>
              <p className="text-faint">
                快捷键：Ctrl+空格 补全 · Ctrl+S 保存公式 · Ctrl+Enter 立即运行试算。
              </p>
            </div>
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}
