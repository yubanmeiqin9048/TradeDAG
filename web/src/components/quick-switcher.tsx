/**
 * 全站快速切换面板（Ctrl+K / Cmd+K）：
 * - 在任意工作区一步搜索并直达指定工作流或常用工作台页面；
 * - 仅在面板打开时按需拉取工作流目录，避免为非策略页增加后台轮询开销；
 * - 与画布左上浮空快切条共用置顶与最近访问排序，并同步透出调度与实盘/模拟提交许可状态。
 */
import {
  ArrowRight,
  CornerDownLeft,
  FileCode2,
  Inbox,
  LayoutDashboard,
  Pin,
  Receipt,
  Search,
  Settings2,
  Wallet,
  Workflow as WorkflowIcon,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";

import { api, type Workflow } from "@/api/resources";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { StatusDot } from "@/components/ui/status-dot";
import { Tip } from "@/components/ui/tooltip";
import { usePoll } from "@/hooks/use-poll";
import { navigateHash, useRoute } from "@/hooks/use-route";
import { shortId } from "@/lib/format";
import { cn } from "@/lib/utils";
import { rankWorkflows, useWorkflowPrefs } from "@/lib/workflow-prefs";
import { workflowScheduleState, workflowSubmissionSummary } from "@/lib/workflow-summary";

interface PageTarget {
  id: string;
  label: string;
  hint: string;
  href: string;
  keywords: string;
  icon: LucideIcon;
}

const PAGE_TARGETS: PageTarget[] = [
  { id: "overview", label: "总览", hint: "资产与全局状态", href: "#/", keywords: "overview zonglan 首页", icon: LayoutDashboard },
  { id: "pending", label: "盘中执行", hint: "待确认计划与异常", href: "#/pending", keywords: "pending desk panzhong 计划", icon: Inbox },
  { id: "formulas", label: "公式库", hint: "策略编排 · 公式因子", href: "#/formulas", keywords: "formulas gongshi 因子", icon: FileCode2 },
  { id: "units", label: "交易单元", hint: "账户账本 · 资金与持仓", href: "#/units", keywords: "units ledger 账户 单元", icon: Wallet },
  { id: "execution", label: "原单与核对", hint: "账户账本 · 委托跟踪", href: "#/execution", keywords: "execution orders 委托 原单", icon: Receipt },
  { id: "fills", label: "成交记录", hint: "账户账本 · 成交明细", href: "#/fills", keywords: "fills chengjiao 成交", icon: Receipt },
  { id: "plugins", label: "插件与终端", hint: "设置 · 外部接入", href: "#/plugins", keywords: "plugins settings 设置 终端", icon: Settings2 },
];

type PaletteItem =
  | { kind: "workflow"; workflow: Workflow }
  | { kind: "page"; page: PageTarget };

async function loadAllWorkflows(signal: AbortSignal) {
  const first = await api.workflows({ limit: 200 }, signal);
  const items = [...first.items];
  while (items.length < first.total) {
    const next = await api.workflows({ limit: 200, offset: items.length }, signal);
    if (!next.items.length) break;
    items.push(...next.items);
  }
  return { ...first, items };
}

export function QuickSwitcher({ compact = false }: { compact?: boolean }) {
  const route = useRoute();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const { pinnedIds, recentIds, isPinned, togglePin } = useWorkflowPrefs();

  const workflows = usePoll((s) => loadAllWorkflows(s), [], {
    enabled: open,
    topics: ["workflows"],
  });

  useEffect(() => {
    const onKeyDown = (e: globalThis.KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen((prev) => {
          const next = !prev;
          if (!next) setQuery("");
          setActiveIndex(0);
          return next;
        });
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const needle = query.trim().toLowerCase();

  const matchedWorkflows = useMemo(() => {
    const all = workflows.data?.items ?? [];
    const ranked = rankWorkflows(all, pinnedIds, recentIds);
    const active = needle ? ranked : ranked.filter((w) => !w.archived);
    if (!needle) return active;
    return active.filter((w) => {
      const id = shortId(w.workflow_id, "W-").toLowerCase();
      return w.name.toLowerCase().includes(needle) || w.workflow_id.toLowerCase().includes(needle) || id.includes(needle);
    });
  }, [workflows.data?.items, pinnedIds, recentIds, needle]);

  const matchedPages = useMemo(() => {
    if (!needle) return PAGE_TARGETS;
    return PAGE_TARGETS.filter(
      (p) =>
        p.label.toLowerCase().includes(needle) ||
        p.hint.toLowerCase().includes(needle) ||
        p.keywords.toLowerCase().includes(needle),
    );
  }, [needle]);

  const items = useMemo<PaletteItem[]>(() => {
    const list: PaletteItem[] = matchedWorkflows.map((workflow) => ({ kind: "workflow", workflow }));
    for (const page of matchedPages) list.push({ kind: "page", page });
    return list;
  }, [matchedWorkflows, matchedPages]);

  const clampedIndex = items.length > 0 ? Math.min(activeIndex, items.length - 1) : -1;

  const closePalette = () => {
    setOpen(false);
    setQuery("");
    setActiveIndex(0);
  };

  const activate = (item: PaletteItem) => {
    closePalette();
    if (item.kind === "workflow") {
      navigateHash(`#/workflows/${item.workflow.workflow_id}`);
    } else {
      navigateHash(item.page.href);
    }
  };

  const handleKeyDown = (e: KeyboardEvent) => {
    if (!items.length) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActiveIndex((i) => (i + 1) % items.length);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActiveIndex((i) => (i - 1 + items.length) % items.length);
    } else if (e.key === "Enter" && clampedIndex >= 0) {
      const target = items[clampedIndex];
      if (target) {
        e.preventDefault();
        activate(target);
      }
    }
  };

  const trigger = (
    <button
      type="button"
      aria-label="快速切换工作流与页面（Ctrl+K）"
      onClick={() => {
        setQuery("");
        setActiveIndex(0);
        setOpen(true);
      }}
      className={cn(
        "inline-flex h-7 cursor-pointer items-center rounded-lg border border-border-soft bg-inset/75 text-muted-foreground transition-colors hover:border-border hover:bg-accent/70 hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
        compact ? "w-7 justify-center px-0" : "gap-2 px-2.5 text-2xs",
      )}
    >
      <Search aria-hidden className="size-3.5 flex-none text-faint" />
      {!compact && <span className="hidden sm:inline">快切工作流</span>}
      {!compact && (
        <kbd className="hidden rounded border border-border-soft bg-card px-1 py-px font-mono text-[10px] leading-none text-faint md:inline">
          Ctrl K
        </kbd>
      )}
    </button>
  );

  return (
    <>
      {compact ? (
        <Tip content="快速切换工作流与页面（Ctrl+K）">{trigger}</Tip>
      ) : (
        trigger
      )}

      <Dialog
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          if (!next) {
            setQuery("");
            setActiveIndex(0);
          }
        }}
      >
        <DialogContent
          showClose={false}
          initialFocus={inputRef}
          className="top-[18%] max-w-lg translate-y-0 gap-0 overflow-hidden p-0"
          onKeyDown={handleKeyDown}
        >
          <DialogTitle className="sr-only">快速切换工作流与页面</DialogTitle>
          <DialogDescription className="sr-only">输入名称搜索并回车跳转至工作流或工作台页面</DialogDescription>

          <div className="flex h-11 items-center gap-2.5 border-b border-border-soft px-3.5">
            <Search aria-hidden className="size-4 flex-none text-faint" />
            <input
              ref={inputRef}
              type="text"
              aria-label="搜索工作流或页面"
              placeholder="搜索工作流名称或工作台页面…"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setActiveIndex(0);
              }}
              className="h-full min-w-0 flex-1 bg-transparent text-[13px] text-foreground placeholder:text-faint focus:outline-none"
            />
            <kbd className="rounded border border-border-soft bg-inset px-1.5 py-0.5 font-mono text-[10px] text-faint">
              Esc
            </kbd>
          </div>

          <div className="max-h-[360px] overflow-y-auto py-1.5">
            <div className="px-3 py-1 text-[11px] font-medium text-faint">
              工作流{workflows.data ? `（${matchedWorkflows.length}）` : ""}
            </div>
            {workflows.loading && !workflows.data ? (
              <div className="px-3.5 py-2.5 text-2xs text-faint">读取工作流列表…</div>
            ) : workflows.error && !workflows.data ? (
              <div className="px-3.5 py-2.5 text-2xs text-body">
                工作流列表读取失败：{workflows.error.problem.message}
              </div>
            ) : matchedWorkflows.length === 0 ? (
              <div className="px-3.5 py-2 text-2xs text-faint">
                {needle ? "没有匹配的工作流" : "尚无活跃工作流"}
              </div>
            ) : (
              <ul>
                {matchedWorkflows.map((w, idx) => {
                  const active = clampedIndex === idx;
                  const current = route.route === "workflows" && route.workflowId === w.workflow_id;
                  const pinned = isPinned(w.workflow_id);
                  const [sched, schedTone] = workflowScheduleState(w);
                  const live = workflowSubmissionSummary(w, "live");
                  const sim = workflowSubmissionSummary(w, "simulated");
                  return (
                    <li key={w.workflow_id} className="group/item relative flex items-center px-1.5">
                      <button
                        type="button"
                        onMouseEnter={() => setActiveIndex(idx)}
                        onClick={() => activate({ kind: "workflow", workflow: w })}
                        className={cn(
                          "flex w-full cursor-pointer items-center gap-2.5 rounded-lg py-2 pr-11 pl-2.5 text-left transition-colors",
                          active ? "bg-accent text-foreground" : "text-body hover:bg-overlay/[.04]",
                          w.archived && "opacity-60",
                        )}
                      >
                        <StatusDot tone={schedTone} />
                        <WorkflowIcon aria-hidden className="size-3.5 flex-none text-muted-foreground" />
                        <span className="min-w-0 flex-1">
                          <span className="flex items-center gap-1.5">
                            <span className="truncate text-xs font-medium text-foreground">{w.name}</span>
                            {current && (
                              <span className="flex-none rounded bg-card px-1.5 py-0.5 text-[10px] leading-none text-muted-foreground ring-1 ring-border-soft">
                                当前
                              </span>
                            )}
                          </span>
                          <span className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10.5px] text-faint">
                            <span>{sched}</span>
                            {!w.archived && (
                              <>
                                <span
                                  className={cn(
                                    "font-mono tabular-nums",
                                    live.level === "all"
                                      ? "text-ok-fg"
                                      : live.level === "partial"
                                        ? "text-warn-fg"
                                        : "text-faint",
                                  )}
                                >
                                  实盘：{live.label}
                                </span>
                                <span
                                  className={cn(
                                    "font-mono tabular-nums",
                                    sim.level === "all"
                                      ? "text-info-fg"
                                      : sim.level === "partial"
                                        ? "text-warn-fg"
                                        : "text-faint",
                                  )}
                                >
                                  模拟：{sim.label}
                                </span>
                              </>
                            )}
                          </span>
                        </span>
                      </button>
                      {!w.archived && (
                        <Tip content={pinned ? "取消置顶" : "置顶到常用快切"}>
                          <button
                            type="button"
                            aria-label={pinned ? `取消置顶 ${w.name}` : `置顶 ${w.name}`}
                            aria-pressed={pinned}
                            onClick={(e) => {
                              e.stopPropagation();
                              togglePin(w.workflow_id);
                            }}
                            className={cn(
                              "absolute right-3 grid size-6 cursor-pointer place-items-center rounded-md transition-colors hover:bg-overlay/[.08] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                              pinned
                                ? "text-foreground opacity-100"
                                : "text-faint opacity-0 group-hover/item:opacity-100 focus-visible:opacity-100",
                            )}
                          >
                            <Pin className={cn("size-3", pinned && "fill-current")} />
                          </button>
                        </Tip>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}

            {matchedPages.length > 0 && (
              <>
                <div className="mt-1.5 border-t border-border-soft px-3 pt-2 pb-1 text-[11px] font-medium text-faint">
                  工作台页面
                </div>
                <ul>
                  {matchedPages.map((page, pageIdx) => {
                    const globalIdx = matchedWorkflows.length + pageIdx;
                    const active = clampedIndex === globalIdx;
                    const Icon = page.icon;
                    return (
                      <li key={page.id} className="px-1.5">
                        <button
                          type="button"
                          onMouseEnter={() => setActiveIndex(globalIdx)}
                          onClick={() => activate({ kind: "page", page })}
                          className={cn(
                            "flex w-full cursor-pointer items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left transition-colors",
                            active ? "bg-accent text-foreground" : "text-body hover:bg-overlay/[.04]",
                          )}
                        >
                          <Icon aria-hidden className="size-3.5 flex-none text-muted-foreground" />
                          <span className="text-xs font-medium text-foreground">{page.label}</span>
                          <span className="truncate text-2xs text-faint">{page.hint}</span>
                          <ArrowRight aria-hidden className="ml-auto size-3 flex-none text-faint" />
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </>
            )}
          </div>

          <div className="flex items-center justify-between gap-2 border-t border-border-soft bg-inset/60 px-3.5 py-2 text-[11px] text-faint">
            <span className="flex items-center gap-2">
              <span className="inline-flex items-center gap-1">
                <kbd className="rounded border border-border-soft bg-card px-1 font-mono text-[10px]">↑↓</kbd>
                选择
              </span>
              <span className="inline-flex items-center gap-1">
                <kbd className="inline-flex items-center rounded border border-border-soft bg-card px-1 font-mono text-[10px]">
                  <CornerDownLeft className="size-2.5" />
                </kbd>
                进入
              </span>
            </span>
            <span>支持任意页面按 Ctrl+K 呼出</span>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
