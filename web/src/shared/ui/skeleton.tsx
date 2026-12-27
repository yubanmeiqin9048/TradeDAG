/**
 * 骨架屏占位：避免异步数据加载期间大片纯文字或高度跳动。
 */
import type { ComponentProps } from "react";

import { cn } from "@/shared/lib/utils";

export function Skeleton({ className, ...props }: ComponentProps<"div">) {
  return <div aria-hidden className={cn("animate-pulse rounded-md bg-overlay/[.07]", className)} {...props} />;
}
