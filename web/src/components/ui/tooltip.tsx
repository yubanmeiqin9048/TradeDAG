/**
 * 气泡提示（基于 Base UI Tooltip）：替代延迟高且风格割裂的原生 HTML title 提示。
 * 若组件在未包裹全局 TooltipProvider 的单测环境中单独渲染，Tip 会自动补齐 Provider。
 */
import { Tooltip as TooltipPrimitive } from "@base-ui/react/tooltip";
import { createContext, useContext, type ReactElement, type ReactNode } from "react";

import { cn } from "@/lib/utils";

const HasProvider = createContext(false);

export function TooltipProvider({
  delay = 280,
  children,
  ...props
}: TooltipPrimitive.Provider.Props) {
  return (
    <HasProvider.Provider value={true}>
      <TooltipPrimitive.Provider delay={delay} {...props}>
        {children}
      </TooltipPrimitive.Provider>
    </HasProvider.Provider>
  );
}

export type TooltipContentProps = TooltipPrimitive.Popup.Props &
  Pick<TooltipPrimitive.Positioner.Props, "align" | "alignOffset" | "side" | "sideOffset">;

export function TooltipContent({
  className,
  align = "center",
  alignOffset = 0,
  side = "top",
  sideOffset = 6,
  ...props
}: TooltipContentProps) {
  return (
    <TooltipPrimitive.Portal>
      <TooltipPrimitive.Positioner
        positionMethod="fixed"
        align={align}
        alignOffset={alignOffset}
        side={side}
        sideOffset={sideOffset}
        className="isolate z-50 outline-none"
      >
        <TooltipPrimitive.Popup
          role="tooltip"
          className={cn(
            "z-50 max-w-xs origin-(--transform-origin) rounded-md border bg-popover px-2.5 py-1.5 text-2xs leading-relaxed text-popover-foreground shadow-popover select-none transition-[opacity,transform] duration-150 data-ending-style:scale-95 data-ending-style:opacity-0 data-instant:transition-none data-starting-style:scale-95 data-starting-style:opacity-0",
            className,
          )}
          {...props}
        />
      </TooltipPrimitive.Positioner>
    </TooltipPrimitive.Portal>
  );
}

/** 轻量气泡包装：content 为空时原样返回子节点，不引入多余 DOM。 */
export function Tip({
  content,
  side = "top",
  align = "center",
  children,
  className,
}: {
  content: ReactNode;
  side?: "top" | "right" | "bottom" | "left";
  align?: "start" | "center" | "end";
  children: ReactElement;
  className?: string;
}) {
  const hasProvider = useContext(HasProvider);
  if (!content) return children;
  const node = (
    <TooltipPrimitive.Root>
      <TooltipPrimitive.Trigger render={children} />
      <TooltipContent side={side} align={align} className={className}>
        {content}
      </TooltipContent>
    </TooltipPrimitive.Root>
  );
  return hasProvider ? node : <TooltipProvider>{node}</TooltipProvider>;
}
