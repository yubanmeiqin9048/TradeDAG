/**
 * 标签页（基于 Base UI Tabs）：替代手写 role="tablist" / role="tab"，提供完整方向键与 Home/End 导航。
 */
import { Tabs as TabsPrimitive } from "@base-ui/react/tabs";

import { cnState } from "@/shared/lib/utils";

export const Tabs = TabsPrimitive.Root;

export function TabsList({
  className,
  ...props
}: TabsPrimitive.List.Props) {
  return (
    <TabsPrimitive.List
      className={cnState(
        className,
        "relative inline-flex items-center gap-0.5 rounded-lg border border-border-soft/75 bg-inset p-0.5",
      )}
      {...props}
    />
  );
}

export function TabsTrigger({
  className,
  ...props
}: TabsPrimitive.Tab.Props) {
  return (
    <TabsPrimitive.Tab
      className={cnState(
        className,
        "inline-flex cursor-pointer items-center justify-center gap-1.5 rounded-md px-2.5 py-1 text-xs text-muted-foreground transition-[color,background-color,box-shadow] duration-150 outline-none hover:text-foreground focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-45 aria-disabled:pointer-events-none aria-disabled:opacity-45 data-active:bg-card data-active:font-medium data-active:text-foreground data-active:shadow-control data-active:ring-1 data-active:ring-border-soft dark:data-active:bg-accent dark:data-active:ring-border",
      )}
      {...props}
    />
  );
}

export function TabsContent({
  className,
  ...props
}: TabsPrimitive.Panel.Props) {
  return (
    <TabsPrimitive.Panel
      className={cnState(className, "rounded-md outline-none focus-visible:ring-1 focus-visible:ring-ring focus-visible:ring-inset")}
      {...props}
    />
  );
}
