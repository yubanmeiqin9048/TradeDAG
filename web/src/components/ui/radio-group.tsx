/**
 * 单选组（基于 Base UI RadioGroup + Radio）：提供方向键漫游焦点与标准 role="radiogroup" / role="radio" 语义，
 * 既支持常规圆点单选，也支持分段控件与选项卡片等自定义外观。
 */
import { Radio as RadioPrimitive } from "@base-ui/react/radio";
import { RadioGroup as RadioGroupPrimitive } from "@base-ui/react/radio-group";

import { cn } from "@/lib/utils";

export function RadioGroup({
  className,
  ...props
}: RadioGroupPrimitive.Props) {
  return <RadioGroupPrimitive className={cn("grid gap-2", className)} {...props} />;
}

export function RadioGroupItem({
  className,
  ...props
}: RadioPrimitive.Root.Props) {
  return (
    <RadioPrimitive.Root
      className={cn(
        "cursor-pointer outline-none focus-visible:ring-1 focus-visible:ring-ring data-disabled:cursor-not-allowed data-disabled:opacity-45",
        className,
      )}
      {...props}
    />
  );
}

export const RadioGroupIndicator = RadioPrimitive.Indicator;
