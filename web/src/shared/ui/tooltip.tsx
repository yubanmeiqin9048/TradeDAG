/** 气泡提示与相邻触发器的共享延时由 Base UI Tooltip 管理。 */
import { Tooltip } from "@base-ui/react/tooltip";
import { CircleHelp } from "lucide-react";
import type { ReactElement, ReactNode } from "react";

import { cn } from "@/shared/lib/utils";

export function TooltipProvider({ delay = 280, ...props }: Tooltip.Provider.Props) {
  return <Tooltip.Provider delay={delay} {...props} />;
}

type TipProps = Pick<Tooltip.Positioner.Props, "side" | "align"> & {
  content: ReactNode;
  children: ReactElement;
  className?: string;
};

export function Tip({ content, side = "top", align, children, className }: TipProps) {
  if (!content) return children;
  return (
    <Tooltip.Root>
      <Tooltip.Trigger render={children} />
      <Tooltip.Portal>
        <Tooltip.Positioner
          positionMethod="fixed"
          align={align}
          side={side}
          sideOffset={6}
          className="isolate z-50 outline-none"
        >
          <Tooltip.Popup
            role="tooltip"
            className={cn(
              "max-w-xs origin-(--transform-origin) rounded-md border bg-popover px-2.5 py-1.5 text-2xs leading-relaxed text-popover-foreground shadow-popover select-none",
              "transition-[opacity,scale] duration-150 data-ending-style:scale-95 data-ending-style:opacity-0 data-starting-style:scale-95 data-starting-style:opacity-0 data-instant:transition-none motion-reduce:transition-none",
              className,
            )}
          >
            {content}
          </Tooltip.Popup>
        </Tooltip.Positioner>
      </Tooltip.Portal>
    </Tooltip.Root>
  );
}

export function HelpTip({
  content,
  label = "说明",
  side = "top",
}: {
  content?: ReactNode;
  label?: string;
  side?: Tooltip.Positioner.Props["side"];
}) {
  if (!content) return null;
  return (
    <Tip content={content} side={side}>
      <button
        type="button"
        aria-label={label}
        className="inline-flex size-4 shrink-0 cursor-help items-center justify-center rounded-full text-faint transition-colors hover:bg-accent hover:text-foreground focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none"
      >
        <CircleHelp aria-hidden className="size-3" />
      </button>
    </Tip>
  );
}
