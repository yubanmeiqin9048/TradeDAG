/**
 * 折叠面板（基于 Base UI Collapsible）：替代原生 <details> 与手写 aria-expanded 折叠块，
 * 支持基于 --collapsible-panel-height 的原生高度过渡。
 */
import { Collapsible as CollapsiblePrimitive } from "@base-ui/react/collapsible";

import { cnState } from "@/shared/lib/utils";

export function Collapsible({
  className,
  ...props
}: CollapsiblePrimitive.Root.Props) {
  return <CollapsiblePrimitive.Root className={cnState(className, "shrink-0")} {...props} />;
}

export const CollapsibleTrigger = CollapsiblePrimitive.Trigger;

export function CollapsibleContent({
  className,
  ...props
}: CollapsiblePrimitive.Panel.Props) {
  return (
    <CollapsiblePrimitive.Panel
      className={cnState(
        className,
        "h-(--collapsible-panel-height) overflow-hidden transition-[height,opacity] duration-150 data-ending-style:h-0 data-ending-style:opacity-0 data-starting-style:h-0 data-starting-style:opacity-0",
      )}
      {...props}
    />
  );
}
