import { Toggle as TogglePrimitive } from "@base-ui/react/toggle";
import { ToggleGroup as ToggleGroupPrimitive } from "@base-ui/react/toggle-group";

import { cnState } from "@/shared/lib/utils";

export const Toggle = TogglePrimitive;

export function ToggleGroup<Value extends string>({
  className,
  ...props
}: ToggleGroupPrimitive.Props<Value>) {
  return (
    <ToggleGroupPrimitive
      className={cnState(
        className,
        "inline-flex items-center gap-0.5 rounded-lg border border-border-soft/75 bg-inset p-0.5",
      )}
      {...props}
    />
  );
}

export function ToggleGroupItem({
  className,
  ...props
}: TogglePrimitive.Props) {
  return (
    <TogglePrimitive
      className={cnState(
        className,
        "inline-flex cursor-pointer items-center justify-center gap-1 rounded-md px-2 py-1 text-2xs text-muted-foreground transition-[color,background-color,box-shadow] duration-150 outline-none hover:text-foreground focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-45 data-disabled:pointer-events-none data-disabled:opacity-45 data-pressed:bg-card data-pressed:font-medium data-pressed:text-foreground data-pressed:shadow-control data-pressed:ring-1 data-pressed:ring-border-soft dark:data-pressed:bg-accent dark:data-pressed:ring-border",
      )}
      {...props}
    />
  );
}
