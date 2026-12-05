/**
 * 折叠面板（基于 Radix Collapsible）：替代原生 <details> 与手写 aria-expanded 折叠块。
 */
import { Collapsible as CollapsiblePrimitive } from "radix-ui";

export const Collapsible = CollapsiblePrimitive.Root;
export const CollapsibleTrigger = CollapsiblePrimitive.Trigger;
export const CollapsibleContent = CollapsiblePrimitive.Content;
