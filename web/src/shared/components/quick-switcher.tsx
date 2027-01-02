import {
  ArrowRight,
  Bookmark,
  CornerDownLeft,
  FileCode2,
  History,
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
import { useQuery } from "@tanstack/react-query";
import { useMatch, useNavigate } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";

import { allWorkflowsQueryOptions } from "@/shared/api/queries";
import type { Workflow } from "@/shared/api/resources";
import { EnvironmentDot } from "./environment-pill";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/shared/ui/dialog";
import { StatusDot } from "@/shared/ui/status-dot";
import { Tip } from "@/shared/ui/tooltip";
import type { PagePath } from "@/shared/lib/workspaces";
import { shortId } from "@/shared/lib/format";
import { cn } from "@/shared/lib/utils";
import { rankWorkflows, useWorkflowPrefs } from "@/shared/lib/workflow-prefs";
import { workflowScheduleState, workflowSubmissionSummary } from "@/shared/lib/workflow-summary";

interface PageTarget {
  id: string;
  label: string;
  hint: string;
  to: PagePath;
  keywords: string;
  icon: LucideIcon;
}

const PAGE_TARGETS: PageTarget[] = [
  { id: "overview", label: "总览", hint: "执行 · 交易数据分析看板", to: "/", keywords: "overview zonglan 首页 收益 分析 看板", icon: LayoutDashboard },
  { id: "execution", label: "委托记录", hint: "委托与成交 · 委托跟踪与核对", to: "/execution", keywords: "execution orders 委托 原单 核对", icon: Receipt },
  { id: "fills", label: "成交记录", hint: "委托与成交 · 成交明细", to: "/fills", keywords: "fills chengjiao 成交", icon: Receipt },
  { id: "plans", label: "交易计划", hint: "委托与成交 · 待确认与失效计划", to: "/plans", keywords: "plans pending jihua 计划 待确认", icon: Inbox },
  { id: "workflows", label: "工作流", hint: "策略 · 节点图与运行记录", to: "/workflows", keywords: "workflows gongzuoliu 策略", icon: WorkflowIcon },
  { id: "watchlists", label: "股票池", hint: "策略 · 具名证券名单", to: "/watchlists", keywords: "watchlists gupiaochi 股票池 名单", icon: Bookmark },
  { id: "formulas", label: "公式库", hint: "策略 · 通达信公式因子", to: "/formulas", keywords: "formulas gongshi 因子", icon: FileCode2 },
  { id: "backtests", label: "历史回测", hint: "策略 · 多工作流回测与绩效报告", to: "/backtests", keywords: "backtests huice 历史回测 报告 净值 回撤", icon: History },
  { id: "units", label: "交易单元", hint: "账户账本 · 资金与持仓", to: "/units", keywords: "units ledger 账户 单元", icon: Wallet },
  { id: "plugins", label: "插件管理", hint: "设置 · 外部接入与备份", to: "/plugins", keywords: "plugins settings 设置 终端", icon: Settings2 },
];

type PaletteItem =
  | { kind: "workflow"; workflow: Workflow }
  | { kind: "page"; page: PageTarget };

export function QuickSwitcher({
  compact = false,
  headless = false,
}: {
  compact?: boolean;
  headless?: boolean;
}) {
  const navigate = useNavigate();
  const workflowId = useMatch({ from: "/workflows/$workflowId", shouldThrow: false })?.params.workflowId;
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const { pinnedIds, recentIds, isPinned, togglePin } = useWorkflowPrefs();

  const workflows = useQuery(allWorkflowsQueryOptions({ enabled: open }));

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
      void navigate({ to: "/workflows/$workflowId", params: { workflowId: item.workflow.workflow_id } });
    } else {
      void navigate({ to: item.page.to });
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
        "inline-flex h-7 cursor-pointer items-center rounded-md border border-border-soft bg-inset/75 text-muted-foreground transition-colors hover:border-border hover:bg-accent/70 hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
        compact ? "w-7 justify-center px-0" : "gap-2 px-2.5 text-2xs",
      )}
    >
      <Search aria-hidden className="size-3.5 flex-none text-faint" />
      {!compact && <span className="hidden @[820px]:inline">快切工作流</span>}
      {!compact && (
        <kbd className="hidden rounded border border-border-soft bg-card px-1 py-px font-mono text-[10px] leading-none text-faint @[900px]:inline">
          Ctrl K
        </kbd>
      )}
    </button>
  );

  return (
    <>
      {!headless && (compact ? (
        <Tip content="快速切换工作流与页面（Ctrl+K）">{trigger}</Tip>
      ) : (
        trigger
      ))}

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
          className="top-[min(18%,10vh)] flex max-h-[calc(100dvh-2rem)] max-w-lg translate-y-0 flex-col gap-0 overflow-hidden p-0"
          onKeyDown={handleKeyDown}
        >
          <DialogTitle className="sr-only">快速切换工作流与页面</DialogTitle>
          <DialogDescription className="sr-only">输入名称搜索并回车跳转至工作流或工作台页面</DialogDescription>

          <div className="flex h-11 flex-none items-center gap-2.5 border-b border-border-soft px-3.5">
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

          <div className="min-h-0 max-h-[360px] flex-1 overflow-y-auto py-1.5">
            <div className="px-3 py-1 text-[11px] font-medium text-faint">
              工作流{workflows.data ? `（${matchedWorkflows.length}）` : ""}
            </div>
            {workflows.isPending && !workflows.data ? (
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
                  const current = workflowId === w.workflow_id;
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
                                <span className="inline-flex items-center gap-1 font-mono text-muted-foreground tabular-nums">
                                  <EnvironmentDot
                                    environment="live"
                                    authorized={live.level !== "none" && live.level !== "empty"}
                                  />
                                  实盘：{live.label}
                                </span>
                                <span className="inline-flex items-center gap-1 font-mono text-muted-foreground tabular-nums">
                                  <EnvironmentDot
                                    environment="simulated"
                                    authorized={sim.level !== "none" && sim.level !== "empty"}
                                  />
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

          <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-t border-border-soft bg-inset/60 px-3.5 py-2 text-[11px] text-faint">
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
