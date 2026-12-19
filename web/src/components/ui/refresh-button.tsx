import { AlertTriangle, Check, RefreshCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button, type ButtonProps } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

type FeedbackPhase = "idle" | "spinning" | "done" | "error";

export interface RefreshButtonProps {
  /** 触发刷新；若返回 false 或抛出异常则进入错误反馈态。 */
  onRefresh: () => unknown | Promise<unknown>;
  /** 外部重读状态（如 poll.refreshing）。 */
  refreshing?: boolean;
  /** 按钮可见文字；省略时渲染为紧凑纯图标按钮。 */
  label?: string;
  /** 悬浮提示文案。 */
  tip?: string;
  "aria-label"?: string;
  size?: ButtonProps["size"];
  variant?: ButtonProps["variant"];
  /** 最小旋转持续时间（毫秒），默认 360ms。 */
  minSpinMs?: number;
  disabled?: boolean;
  className?: string;
}

export function RefreshButton({
  onRefresh,
  refreshing = false,
  label,
  tip = "刷新",
  "aria-label": ariaLabel,
  size,
  variant = "ghost",
  minSpinMs = 360,
  disabled,
  className,
}: RefreshButtonProps) {
  const [phase, setPhase] = useState<FeedbackPhase>("idle");
  const timerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearTimeout(timerRef.current);
    };
  }, []);

  const isSpinning = phase === "spinning" || (phase === "idle" && refreshing);

  const handleClick = async () => {
    if (phase === "spinning" || disabled) return;
    clearTimeout(timerRef.current);
    setPhase("spinning");
    const startedAt = Date.now();
    let ok = true;
    try {
      const result = await onRefresh();
      if (result === false) ok = false;
    } catch {
      ok = false;
    }
    const remaining = Math.max(0, minSpinMs - (Date.now() - startedAt));
    if (remaining > 0) {
      await new Promise<void>((resolve) => {
        timerRef.current = setTimeout(resolve, remaining);
      });
    }
    if (!mountedRef.current) return;
    setPhase(ok ? "done" : "error");
    timerRef.current = setTimeout(() => {
      if (mountedRef.current) setPhase("idle");
    }, ok ? 650 : 850);
  };

  const effectiveSize = size ?? (label ? "sm" : "icon");
  const resolvedAriaLabel = ariaLabel ?? label ?? tip;

  const btn = (
    <Button
      size={effectiveSize}
      variant={variant}
      disabled={disabled || isSpinning}
      aria-label={label ? ariaLabel : resolvedAriaLabel}
      aria-busy={isSpinning || undefined}
      onClick={() => void handleClick()}
      className={cn(
        !label && "border-transparent hover:border-border",
        phase === "done" && "border-ok/35 bg-ok/10 text-ok-fg hover:border-ok/40 hover:text-ok-fg",
        phase === "error" && "animate-shake border-border-soft bg-muted text-body",
        className,
      )}
    >
      {phase === "done" ? (
        <Check aria-hidden className="text-ok-fg animate-in zoom-in-75 duration-150" />
      ) : phase === "error" ? (
        <AlertTriangle aria-hidden className="text-body" />
      ) : (
        <RefreshCw aria-hidden className={cn(isSpinning && "animate-spin text-info")} />
      )}
      {label && <span>{phase === "done" ? "已刷新" : isSpinning ? "刷新中…" : label}</span>}
    </Button>
  );

  if (label && !tip) return btn;
  const tipContent = phase === "done" ? "已完成刷新" : phase === "error" ? "刷新未完成，请检查错误提示" : tip;
  return <Tip content={tipContent}>{btn}</Tip>;
}
