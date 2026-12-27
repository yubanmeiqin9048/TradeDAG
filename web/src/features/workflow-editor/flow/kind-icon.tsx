import { cn } from "@/shared/lib/utils";

import { getNodeVisual } from "../nodes/registry";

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
  const visual = getNodeVisual(kind, action);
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
