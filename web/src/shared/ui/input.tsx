import { Input as InputPrimitive } from "@base-ui/react/input";

import { cnState } from "@/shared/lib/utils";

export function Input({ className, ...props }: InputPrimitive.Props) {
  return (
    <InputPrimitive
      className={cnState(
        className,
        "h-8 w-full min-w-0 rounded-md border border-input bg-card px-2.5 text-xs text-foreground shadow-control placeholder:text-faint transition-[border-color,box-shadow] duration-150 focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/15 focus-visible:outline-none disabled:opacity-45 data-disabled:opacity-45",
      )}
      {...props}
    />
  );
}
