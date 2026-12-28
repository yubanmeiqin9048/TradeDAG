/**
 * 原位反馈复制组件：点击后直接在光标处将复制图标切换为对勾并轻高亮，
 * 避免全站复制粘贴 `copyText` 并在右下角弹出远离视线的 Toast。
 */
import { Check, Copy } from "lucide-react";
import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from "react";

import { copyText } from "@/shared/lib/clipboard";
import { Tip } from "./tooltip";
import { shortId } from "@/shared/lib/format";
import { cn } from "@/shared/lib/utils";

export interface CopyableIdProps {
  /** 要写入剪贴板的完整原始值。 */
  value: string;
  /** 语义名称（用于无障碍与悬浮提示，如“计划编号”）。 */
  label: string;
  /** 短编号前缀（如 "P-"）；若传入 display 则优先展示 display。 */
  prefix?: string;
  /** 自定义展示文本或节点。 */
  display?: ReactNode;
  /** 是否阻止冒泡（用于嵌套在可点击表格行或卡片内）。 */
  stopPropagation?: boolean;
  className?: string;
}

export function CopyableId({
  value,
  label,
  prefix,
  display,
  stopPropagation = false,
  className,
}: CopyableIdProps) {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => () => clearTimeout(timerRef.current), []);

  const handleCopy = async (event: MouseEvent<HTMLButtonElement>) => {
    if (stopPropagation) event.stopPropagation();
    if (await copyText(label, value, false)) {
      clearTimeout(timerRef.current);
      setCopied(true);
      timerRef.current = setTimeout(() => setCopied(false), 1200);
    }
  };

  const shown = display ?? shortId(value, prefix);

  return (
    <Tip content={copied ? `已复制${label}：${value}` : `完整${label}：${value}（点击复制）`}>
      <button
        type="button"
        aria-label={`复制${label}`}
        data-copied={copied ? "true" : undefined}
        onClick={(e) => void handleCopy(e)}
        className={cn(
          "inline-flex cursor-pointer select-none items-center gap-1 rounded px-1.5 py-0.5 font-mono text-2xs text-muted-foreground transition-[color,background-color,transform] duration-100 hover:bg-overlay/[.06] hover:text-foreground active:scale-[0.97]",
          copied && "bg-muted text-foreground hover:bg-accent hover:text-foreground",
          className,
        )}
      >
        <span>{shown}</span>
        {copied ? (
          <Check aria-hidden className="size-2.5 text-foreground animate-in zoom-in-75 duration-150" />
        ) : (
          <Copy aria-hidden className="size-2.5 opacity-65" />
        )}
      </button>
    </Tip>
  );
}
