/**
 * 按钮原语：支持 primary / secondary / ghost / danger 变体与 Radix Slot（asChild）多态组合。
 */
import { cva, type VariantProps } from "class-variance-authority";
import { Slot } from "radix-ui";
import type { ButtonHTMLAttributes } from "react";

import { cn } from "@/lib/utils";

const button = cva(
  "inline-flex items-center justify-center gap-1.5 rounded-md border font-medium whitespace-nowrap transition-colors disabled:pointer-events-none disabled:opacity-45 [&_svg]:size-3.5 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        primary: "border-primary-edge bg-primary font-semibold text-primary-foreground hover:bg-primary-hover",
        secondary: "border-border bg-secondary text-body hover:bg-accent",
        ghost: "border-border bg-transparent text-muted-foreground hover:border-input hover:text-foreground",
        danger: "border-destructive/80 bg-destructive font-semibold text-primary-foreground hover:bg-destructive/90",
      },
      size: {
        lg: "h-9 px-4 text-[12.5px]",
        md: "h-8 px-3 text-xs",
        sm: "h-7 px-2.5 text-2xs",
      },
    },
    defaultVariants: { variant: "secondary", size: "md" },
  },
);

export function Button({
  variant,
  size,
  asChild = false,
  className,
  type = "button",
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & VariantProps<typeof button> & { asChild?: boolean }) {
  if (asChild) {
    return <Slot.Root className={cn(button({ variant, size }), className)} {...props} />;
  }
  return <button type={type} className={cn(button({ variant, size }), className)} {...props} />;
}
