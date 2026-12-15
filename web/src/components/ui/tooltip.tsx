/**
 * 气泡提示（基于 Radix Tooltip）：替代延迟高且风格割裂的原生 HTML title 提示。
 * 若组件在未包裹全局 TooltipProvider 的单测环境中单独渲染，Tip 会自动补齐 Provider。
 */
import { Tooltip as TooltipPrimitive } from "radix-ui";
import {
  createContext,
  useContext,
  useEffect,
  useRef,
  type ComponentProps,
  type ReactElement,
  type ReactNode,
} from "react";

import { cn } from "@/lib/utils";

const HasProvider = createContext(false);

/**
 * 窗口失焦后置位、下一次键盘或指针操作后复位；用于区分「切屏回来浏览器重新派发的 focus」
 * 与用户主动的键盘 Tab 聚焦，避免前者再次弹出气泡提示。
 */
const WindowBlurredContext = createContext<{ current: boolean } | null>(null);

export function TooltipProvider({
  delayDuration = 280,
  children,
  ...props
}: ComponentProps<typeof TooltipPrimitive.Provider>) {
  const windowBlurred = useRef(false);
  useEffect(() => {
    const markBlurred = () => {
      windowBlurred.current = true;
    };
    const reset = () => {
      windowBlurred.current = false;
    };
    const onVisibilityChange = () => {
      if (document.visibilityState === "hidden") markBlurred();
    };
    window.addEventListener("blur", markBlurred);
    document.addEventListener("visibilitychange", onVisibilityChange);
    window.addEventListener("pointerdown", reset, true);
    window.addEventListener("keydown", reset, true);
    return () => {
      window.removeEventListener("blur", markBlurred);
      document.removeEventListener("visibilitychange", onVisibilityChange);
      window.removeEventListener("pointerdown", reset, true);
      window.removeEventListener("keydown", reset, true);
    };
  }, []);
  return (
    <HasProvider.Provider value={true}>
      <WindowBlurredContext.Provider value={windowBlurred}>
        <TooltipPrimitive.Provider delayDuration={delayDuration} {...props}>
          {children}
        </TooltipPrimitive.Provider>
      </WindowBlurredContext.Provider>
    </HasProvider.Provider>
  );
}

export function TooltipContent({
  className,
  sideOffset = 6,
  ...props
}: ComponentProps<typeof TooltipPrimitive.Content>) {
  return (
    <TooltipPrimitive.Portal>
      <TooltipPrimitive.Content
        sideOffset={sideOffset}
        className={cn(
          "z-50 max-w-xs rounded-md border bg-popover px-2.5 py-1.5 text-2xs leading-relaxed text-popover-foreground shadow-popover select-none data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=closed]:zoom-out-95 data-[state=open]:animate-in data-[state=open]:fade-in-0 data-[state=open]:zoom-in-95",
          className,
        )}
        {...props}
      />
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
  const windowBlurred = useContext(WindowBlurredContext);
  if (!content) return children;
  const node = (
    <TooltipPrimitive.Root>
      <TooltipPrimitive.Trigger
        asChild
        onFocus={(event) => {
          // 切屏回来时浏览器会对仍聚焦的触发器重发 focus，不应当作键盘导航重新打开气泡。
          if (windowBlurred?.current) event.preventDefault();
        }}
      >
        {children}
      </TooltipPrimitive.Trigger>
      <TooltipContent side={side} align={align} className={className}>
        {content}
      </TooltipContent>
    </TooltipPrimitive.Root>
  );
  return hasProvider ? node : <TooltipProvider>{node}</TooltipProvider>;
}
