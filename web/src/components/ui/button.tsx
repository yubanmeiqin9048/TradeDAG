/**
 * 按钮原语：支持 primary / secondary / ghost / danger 变体、按压阻尼反馈（:active）、
 * 统一加载中状态（pending）与 Radix Slot（asChild）多态组合。
 */
import { cva, type VariantProps } from "class-variance-authority";
import { Loader2 } from "lucide-react";
import { Slot } from "radix-ui";
import type { ButtonHTMLAttributes, ReactNode } from "react";

import { cn } from "@/lib/utils";

const button = cva(
  "inline-flex cursor-pointer select-none items-center justify-center gap-1.5 rounded-md border font-medium whitespace-nowrap transition-[color,background-color,border-color,transform,box-shadow] duration-100 active:translate-y-[0.5px] active:scale-[0.98] disabled:pointer-events-none disabled:opacity-45 [&_svg]:size-3.5 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        primary:
          "border-primary-edge bg-primary font-semibold text-primary-foreground hover:bg-primary-hover active:bg-primary-edge",
        secondary: "border-border bg-secondary text-body hover:bg-accent active:bg-border/75",
        ghost:
          "border-border bg-transparent text-muted-foreground hover:border-input hover:bg-overlay/[.025] hover:text-foreground active:bg-overlay/[.06]",
        danger:
          "border-destructive/80 bg-destructive font-semibold text-primary-foreground hover:bg-destructive/90 active:bg-destructive",
      },
      size: {
        lg: "h-9 px-4 text-[12.5px]",
        md: "h-8 px-3 text-xs",
        sm: "h-7 px-2.5 text-2xs",
        icon: "size-7 px-0",
      },
    },
    defaultVariants: { variant: "secondary", size: "md" },
  },
);

export interface ButtonProps
  extends ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof button> {
  asChild?: boolean;
  /** 写操作执行中：自动禁用、标注 aria-busy 并渲染旋转加载图标。 */
  pending?: boolean;
  /** 执行中时的替换文案（省略则沿用 children）。 */
  pendingText?: ReactNode;
}

export function Button({
  variant,
  size,
  asChild = false,
  pending = false,
  pendingText,
  disabled,
  children,
  className,
  type = "button",
  ...props
}: ButtonProps) {
  if (asChild) {
    return (
      <Slot.Root className={cn(button({ variant, size }), className)} {...props}>
        {children}
      </Slot.Root>
    );
  }
  return (
    <button
      type={type}
      disabled={disabled || pending}
      aria-busy={pending || undefined}
      className={cn(button({ variant, size }), className)}
      {...props}
    >
      {pending && <Loader2 aria-hidden className="animate-spin" />}
      {pending && pendingText !== undefined ? pendingText : children}
    </button>
  );
}
