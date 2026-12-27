import { Radio } from "@base-ui/react/radio";

import { cnState } from "@/shared/lib/utils";

export { RadioGroup } from "@base-ui/react/radio-group";

export const RadioGroupIndicator = Radio.Indicator;

export function RadioGroupItem({
  className,
  ...props
}: Radio.Root.Props) {
  return (
    <Radio.Root
      className={cnState(
        className,
        "cursor-pointer outline-none focus-visible:ring-1 focus-visible:ring-ring data-disabled:cursor-not-allowed data-disabled:opacity-45",
      )}
      {...props}
    />
  );
}
