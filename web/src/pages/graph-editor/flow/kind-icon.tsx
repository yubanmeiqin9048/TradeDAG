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

const KIND_VISUAL: Record<string, { icon: LucideIcon; tone: string }> = {
  trigger: { icon: Zap, tone: "bg-primary/12 text-primary" },
  source: { icon: Database, tone: "bg-inset text-muted-foreground" },
  watchlist: { icon: Bookmark, tone: "bg-inset text-muted-foreground" },
  positions: { icon: Briefcase, tone: "bg-inset text-muted-foreground" },
  open_orders: { icon: Clock, tone: "bg-inset text-muted-foreground" },
  securities: { icon: List, tone: "bg-inset text-muted-foreground" },
  compute: { icon: Calculator, tone: "bg-inset text-foreground" },
  route: { icon: GitFork, tone: "bg-secondary text-foreground" },
  set: { icon: Merge, tone: "bg-inset text-foreground" },
  sort: { icon: ListOrdered, tone: "bg-inset text-foreground" },
  take: { icon: Scissors, tone: "bg-inset text-foreground" },
  watchlist_write: { icon: BookmarkPlus, tone: "bg-inset text-body" },
  buy: { icon: CirclePlus, tone: "bg-buy/12 text-buy-fg" },
  sell: { icon: CircleMinus, tone: "bg-sell/12 text-sell-fg" },
  rebalance: { icon: CircleEqual, tone: "bg-primary/10 text-info-fg" },
  trade: { icon: ArrowLeftRight, tone: "bg-secondary text-foreground" },
  cancel: { icon: CircleX, tone: "bg-secondary text-body" },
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
