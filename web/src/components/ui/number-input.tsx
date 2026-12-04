import { useState } from "react";

import { Input } from "./input";
import { cn } from "@/lib/utils";

/** 文本输入的数值框：输入合法时才回写，失焦恢复为当前值。 */
export function NumberInput({
  value,
  onChange,
  integer,
  ...rest
}: {
  value: number;
  onChange: (v: number) => void;
  integer?: boolean;
  disabled?: boolean;
  className?: string;
  "aria-label"?: string;
}) {
  const [text, setText] = useState(String(value));
  const [prevValue, setPrevValue] = useState(value);
  const ok = (t: string) =>
    (integer ? /^-?\d+$/ : /^-?\d+(\.\d+)?$/).test(t.trim());
  // 外部受控值变化（如还原、套用预设、重置默认）时同步显示文本；保留输入中途等价原文（如 "1.0"）。
  if (value !== prevValue) {
    setPrevValue(value);
    if (!ok(text) || Number(text) !== value) {
      setText(String(value));
    }
  }
  return (
    <Input
      {...rest}
      inputMode="decimal"
      className={cn("font-mono", !ok(text) && "border-warn", rest.className)}
      value={text}
      onChange={(e) => {
        setText(e.target.value);
        if (ok(e.target.value)) onChange(Number(e.target.value));
      }}
      onBlur={() => setText(String(value))}
    />
  );
}
