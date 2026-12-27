/** 跨页跳转后的返回条：回到来源页并恢复原选中项。 */
import { ArrowLeft } from "lucide-react";

import { Link, useRouter } from "@tanstack/react-router";
import { returnTarget } from "@/shared/lib/return-link";

export function ReturnBar({ from }: { from: string }) {
  const target = returnTarget(useRouter(), from);
  if (!target) return null;
  return (
    <nav
      aria-label="返回来源"
      className="flex h-9 flex-none items-center border-b border-border-soft bg-inset px-3 sm:px-5"
    >
      <Link
        to={target.to}
        search={target.search}
        className="inline-flex items-center gap-1.5 rounded-md text-xs font-medium text-body hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
      >
        <ArrowLeft aria-hidden className="size-3.5" />
        返回 {target.label}
      </Link>
    </nav>
  );
}
