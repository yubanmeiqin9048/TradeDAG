import { BoxSelect, Plus, Search, StickyNote } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";

import type { NodeCategory, NodeType } from "@/api/resources";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Tip } from "@/components/ui/tooltip";
import type { AnnotationKind, NodeKind } from "@/lib/graph";
import { cn } from "@/lib/utils";

import { KindIcon, NODE_DRAG_MIME } from "./canvas";

const CATEGORY_ORDER: ReadonlyArray<{ key: NodeCategory; label: string }> = [
  { key: "trigger", label: "触发" },
  { key: "fetch", label: "获取" },
  { key: "process", label: "处理" },
  { key: "action", label: "执行" },
];

const KIND_DESC: Record<string, string> = {
  trigger: "手动、定时、间隔或事件启动入口",
  source: "读取外部选股策略的候选股票集合",
  watchlist: "读取具名股票池的成员与入池快照",
  positions: "读取指定交易单元当前持仓集合",
  open_orders: "读取指定单元未终结的在途委托",
  securities: "手动指定固定股票代码集合",
  route: "按条件组筛选或多路互斥/独立分流",
  compute: "定义表达式或公式输出的计算字段",
  set: "合并、取交集或排除多路股票集合",
  sort: "按单指标或加权综合评分排序并附名次",
  take: "按当前顺序截取前 N 只股票",
  watchlist_write: "将输入股票添加、覆盖或移出股票池",
  trade: "生成买入、卖出或调仓交易意图",
  cancel: "对匹配条件的未决委托发起撤单",
};

export interface QuickNodePaletteProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  nodeTypes: NodeType[];
  onAddNode: (kind: NodeKind) => void;
  onAddAnnotation: (kind: AnnotationKind) => void;
}

export function QuickNodePalette({
  open,
  onOpenChange,
  nodeTypes,
  onAddNode,
  onAddAnnotation,
}: QuickNodePaletteProps) {
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (open) {
      setQuery("");
      setActiveIndex(0);
      requestAnimationFrame(() => inputRef.current?.focus());
    }
  }, [open]);

  const needle = query.trim().toLowerCase();

  const flatItems = useMemo(() => {
    const out: Array<
      | { itemType: "node"; category: string; type: NodeType; desc: string }
      | { itemType: "annotation"; category: string; kind: AnnotationKind; name: string; desc: string }
    > = [];

    for (const { key, label } of CATEGORY_ORDER) {
      for (const t of nodeTypes.filter((x) => x.category === key)) {
        const desc = KIND_DESC[t.kind] ?? "";
        if (
          !needle ||
          t.name.toLowerCase().includes(needle) ||
          t.kind.toLowerCase().includes(needle) ||
          desc.toLowerCase().includes(needle)
        ) {
          out.push({ itemType: "node", category: label, type: t, desc });
        }
      }
    }

    const annotations: Array<{ kind: AnnotationKind; name: string; desc: string }> = [
      { kind: "group", name: "分组框", desc: "框选归类多入口或子流程区域" },
      { kind: "note", name: "便签注释", desc: "记录策略意图、参数说明或风控备注" },
    ];
    for (const a of annotations) {
      if (
        !needle ||
        a.name.toLowerCase().includes(needle) ||
        a.kind.includes(needle) ||
        a.desc.toLowerCase().includes(needle)
      ) {
        out.push({ itemType: "annotation", category: "画布标注", ...a });
      }
    }
    return out;
  }, [nodeTypes, needle]);

  const clampedIndex = flatItems.length ? Math.min(activeIndex, flatItems.length - 1) : -1;

  useEffect(() => {
    if (!open || clampedIndex < 0) return;
    const activeEl = listRef.current?.querySelector<HTMLElement>(
      `[data-palette-idx="${clampedIndex}"]`,
    );
    if (activeEl && typeof activeEl.scrollIntoView === "function") {
      activeEl.scrollIntoView({ block: "nearest" });
    }
  }, [open, clampedIndex]);

  const grouped = useMemo(() => {
    const map = new Map<string, Array<{ idx: number; item: (typeof flatItems)[number] }>>();
    flatItems.forEach((item, idx) => {
      const list = map.get(item.category) ?? [];
      list.push({ idx, item });
      map.set(item.category, list);
    });
    return [...map.entries()];
  }, [flatItems]);

  const activate = (item: (typeof flatItems)[number]) => {
    onOpenChange(false);
    if (item.itemType === "node") onAddNode(item.type.kind as NodeKind);
    else onAddAnnotation(item.kind);
  };

  const handleKeyDown = (e: KeyboardEvent) => {
    if (!flatItems.length) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActiveIndex((i) => (i + 1) % flatItems.length);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActiveIndex((i) => (i - 1 + flatItems.length) % flatItems.length);
    } else if (e.key === "Enter" && clampedIndex >= 0) {
      e.preventDefault();
      activate(flatItems[clampedIndex]!);
    }
  };

  return (
    <div
      data-canvas-ui
      onPointerDown={(e) => e.stopPropagation()}
      className="pointer-events-auto absolute top-3 left-3 z-20 flex items-center gap-0.5 rounded-lg border border-border bg-card/95 p-0.5 shadow-control backdrop-blur-xs"
    >
      <Popover open={open} onOpenChange={onOpenChange}>
        <PopoverTrigger
          aria-label="添加节点"
          className="inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring data-popup-open:bg-accent"
        >
          <Plus aria-hidden className="size-3.5 text-info-fg" />
          <span>添加节点</span>
          <kbd className="ml-0.5 rounded border border-border-soft bg-inset px-1 font-mono text-[10px] leading-tight text-faint">
            /
          </kbd>
        </PopoverTrigger>
        <PopoverContent
          initialFocus={inputRef}
          align="start"
          sideOffset={8}
          role="dialog"
          aria-label="节点面板"
          className="flex max-h-[min(500px,calc(var(--available-height,78vh)-12px))] w-[312px] flex-col overflow-hidden rounded-xl p-0"
          onKeyDown={handleKeyDown}
        >
          <div className="flex h-10 flex-none items-center gap-2 border-b border-border-soft bg-inset/50 px-3">
            <Search aria-hidden className="size-3.5 flex-none text-faint" />
            <input
              ref={inputRef}
              type="text"
              aria-label="搜索节点类型"
              placeholder="搜索节点、操作或分组注释…"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setActiveIndex(0);
              }}
              className="min-w-0 flex-1 bg-transparent text-xs text-foreground placeholder:text-faint focus:outline-none"
            />
            {query && (
              <span className="flex-none font-mono text-[10px] text-faint tabular-nums">
                {flatItems.length}
              </span>
            )}
          </div>

          <div ref={listRef} className="min-h-0 flex-1 overflow-y-auto p-1.5">
            {grouped.length === 0 ? (
              <div className="px-3 py-6 text-center text-2xs text-faint">
                没有匹配的节点类型
              </div>
            ) : (
              grouped.map(([category, entries]) => (
                <div key={category} className="mb-2 last:mb-0">
                  <div className="flex items-center justify-between px-2 py-1 text-[10.5px] font-medium text-faint">
                    <span>{category}</span>
                    <span className="font-mono text-[10px] tabular-nums">{entries.length}</span>
                  </div>
                  <div className="flex flex-col gap-0.5">
                    {entries.map(({ idx, item }) => {
                      const active = idx === clampedIndex;
                      if (item.itemType === "node") {
                        return (
                          <button
                            key={item.type.kind}
                            type="button"
                            data-palette-idx={idx}
                            draggable
                            onMouseEnter={() => setActiveIndex(idx)}
                            onDragStart={(e) => {
                              e.dataTransfer.setData(NODE_DRAG_MIME, item.type.kind);
                              e.dataTransfer.effectAllowed = "copy";
                            }}
                            onDragEnd={() => onOpenChange(false)}
                            onClick={() => activate(item)}
                            className={cn(
                              "flex w-full cursor-pointer items-center gap-2.5 rounded-lg px-2 py-1.5 text-left transition-colors",
                              active ? "bg-accent text-foreground" : "hover:bg-inset",
                            )}
                          >
                            <KindIcon kind={item.type.kind} className="size-7 rounded-md" />
                            <div className="min-w-0 flex-1">
                              <div className="truncate text-xs font-medium text-foreground">
                                {item.type.name}
                              </div>
                              {item.desc && (
                                <div className="truncate text-[10.5px] text-muted-foreground">
                                  {item.desc}
                                </div>
                              )}
                            </div>
                          </button>
                        );
                      }
                      return (
                        <button
                          key={item.kind}
                          type="button"
                          data-palette-idx={idx}
                          onMouseEnter={() => setActiveIndex(idx)}
                          onClick={() => activate(item)}
                          className={cn(
                            "flex w-full cursor-pointer items-center gap-2.5 rounded-lg px-2 py-1.5 text-left transition-colors",
                            active ? "bg-accent text-foreground" : "hover:bg-inset",
                          )}
                        >
                          <span className="grid size-7 flex-none place-items-center rounded-md bg-inset text-muted-foreground ring-1 ring-inset ring-border-soft">
                            {item.kind === "group" ? (
                              <BoxSelect className="size-3.5" />
                            ) : (
                              <StickyNote className="size-3.5" />
                            )}
                          </span>
                          <div className="min-w-0 flex-1">
                            <div className="truncate text-xs font-medium text-foreground">
                              {item.name}
                            </div>
                            <div className="truncate text-[10.5px] text-muted-foreground">
                              {item.desc}
                            </div>
                          </div>
                        </button>
                      );
                    })}
                  </div>
                </div>
              ))
            )}
          </div>

          <div className="flex flex-none items-center justify-between border-t border-border-soft bg-inset/45 px-3 py-1.5 text-[10px] text-faint">
            <span>↑↓ 选择 · Enter 添加</span>
            <span>支持拖入画布</span>
          </div>
        </PopoverContent>
      </Popover>

      <span aria-hidden className="mx-0.5 h-3.5 w-px bg-border-soft" />

      <Tip content="添加分组框">
        <button
          type="button"
          aria-label="添加分组框"
          onClick={() => onAddAnnotation("group")}
          className="grid size-7 place-items-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
        >
          <BoxSelect className="size-3.5" />
        </button>
      </Tip>
      <Tip content="添加便签注释">
        <button
          type="button"
          aria-label="添加便签注释"
          onClick={() => onAddAnnotation("note")}
          className="grid size-7 place-items-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
        >
          <StickyNote className="size-3.5" />
        </button>
      </Tip>
    </div>
  );
}
