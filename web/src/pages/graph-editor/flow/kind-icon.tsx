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
  trigger: {
    icon: Zap,
    tone: "bg-node-trigger-bg text-node-trigger-fg ring-node-trigger-ring",
  },
  source: {
    icon: Database,
    tone: "bg-node-fetch-bg text-node-fetch-fg ring-node-fetch-ring",
  },
  watchlist: {
    icon: Bookmark,
    tone: "bg-node-fetch-bg text-node-fetch-fg ring-node-fetch-ring",
  },
  positions: {
    icon: Briefcase,
    tone: "bg-node-fetch-bg text-node-fetch-fg ring-node-fetch-ring",
  },
  open_orders: {
    icon: Clock,
    tone: "bg-node-fetch-bg text-node-fetch-fg ring-node-fetch-ring",
  },
  securities: {
    icon: List,
    tone: "bg-node-fetch-bg text-node-fetch-fg ring-node-fetch-ring",
  },
  compute: {
    icon: Calculator,
    tone: "bg-node-compute-bg text-node-compute-fg ring-node-compute-ring",
  },
  set: {
    icon: Merge,
    tone: "bg-node-compute-bg text-node-compute-fg ring-node-compute-ring",
  },
  route: {
    icon: GitFork,
    tone: "bg-node-route-bg text-node-route-fg ring-node-route-ring",
  },
  sort: {
    icon: ListOrdered,
    tone: "bg-node-order-bg text-node-order-fg ring-node-order-ring",
  },
  take: {
    icon: Scissors,
    tone: "bg-node-order-bg text-node-order-fg ring-node-order-ring",
  },
  watchlist_write: {
    icon: BookmarkPlus,
    tone: "bg-node-order-bg text-node-order-fg ring-node-order-ring",
  },
  buy: {
    icon: CirclePlus,
    tone: "bg-buy/11 text-buy-fg ring-buy/22",
  },
  sell: {
    icon: CircleMinus,
    tone: "bg-sell/11 text-sell-fg ring-sell/22",
  },
  rebalance: {
    icon: CircleEqual,
    tone: "bg-node-trigger-bg text-node-trigger-fg ring-node-trigger-ring",
  },
  trade: {
    icon: ArrowLeftRight,
    tone: "bg-buy/10 text-buy-fg ring-buy/20",
  },
  cancel: {
    icon: CircleX,
    tone: "bg-node-cancel-bg text-node-cancel-fg ring-node-cancel-ring",
  },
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
  const visual = KIND_VISUAL[key] ?? {
    icon: GitFork,
    tone: "bg-inset text-muted-foreground ring-border-soft",
  };
  const Icon = visual.icon;
  return (
    <span
      aria-hidden
      className={cn(
        "grid size-7 flex-none place-items-center rounded-md ring-1 ring-inset",
        visual.tone,
        className,
      )}
    >
      <Icon className={cn("size-3.5", iconClassName)} strokeWidth={2} />
    </span>
  );
}
