import {
  ArrowLeftRight,
  Bookmark,
  BookmarkPlus,
  Briefcase,
  Calculator,
  CircleEqual,
  CircleMinus,
  CirclePlus,
  CircleX,
  Clock,
  Database,
  GitFork,
  List,
  ListOrdered,
  Merge,
  Scissors,
  Zap,
  type LucideIcon,
} from "lucide-react";

import { cn } from "@/lib/utils";

/**
 * 节点类别图标与克制语义底色：
 * - 触发：克制靛蓝（主控强调）
 * - 获取/数据：清透天青/中性
 * - 处理/分流：中性石板 / 琥珀决策
 * - 执行/买卖：A 股红买、天青蓝卖、靛蓝调仓、警示红撤单
 */
const KIND_VISUAL: Record<string, { icon: LucideIcon; tone: string }> = {
  trigger: { icon: Zap, tone: "bg-primary/12 text-primary" },
  source: { icon: Database, tone: "bg-sell/10 text-sell-fg" },
  watchlist: { icon: Bookmark, tone: "bg-sell/10 text-sell-fg" },
  positions: { icon: Briefcase, tone: "bg-sell/10 text-sell-fg" },
  open_orders: { icon: Clock, tone: "bg-sell/10 text-sell-fg" },
  securities: { icon: List, tone: "bg-sell/10 text-sell-fg" },
  compute: { icon: Calculator, tone: "bg-inset text-foreground" },
  route: { icon: GitFork, tone: "bg-warn-surface text-warn-fg" },
  set: { icon: Merge, tone: "bg-inset text-foreground" },
  sort: { icon: ListOrdered, tone: "bg-inset text-foreground" },
  take: { icon: Scissors, tone: "bg-inset text-foreground" },
  watchlist_write: { icon: BookmarkPlus, tone: "bg-inset text-body" },
  buy: { icon: CirclePlus, tone: "bg-buy/12 text-buy-fg" },
  sell: { icon: CircleMinus, tone: "bg-sell/12 text-sell-fg" },
  rebalance: { icon: CircleEqual, tone: "bg-primary/12 text-info-fg" },
  trade: { icon: ArrowLeftRight, tone: "bg-inset text-body" },
  cancel: { icon: CircleX, tone: "bg-fail-surface text-fail-fg" },
};

export function KindIcon({
  kind,
  action,
  className,
  iconClassName,
}: {
  kind: string;
  action?: string | null;
  className?: string;
  iconClassName?: string;
}) {
  const key = kind === "trade" && action ? action : kind;
  const visual = KIND_VISUAL[key] ?? { icon: GitFork, tone: "bg-inset text-muted-foreground" };
  const Icon = visual.icon;
  return (
    <span
      aria-hidden
      className={cn(
        "grid size-7 flex-none place-items-center rounded-md ring-1 ring-inset ring-overlay/[0.04]",
        visual.tone,
        className,
      )}
    >
      <Icon className={cn("size-3.5", iconClassName)} strokeWidth={2} />
    </span>
  );
}
