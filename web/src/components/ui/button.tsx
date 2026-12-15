/**
 * 按钮（基于 Base UI Button）：支持 primary / secondary / ghost / danger 变体、
 * 按压阻尼反馈（:active）、统一加载中状态（pending）与原生 render 多态组合。
 */
import { Button as ButtonPrimitive } from "@base-ui/react/button";
import { cva, type VariantProps } from "class-variance-authority";
import { Loader2 } from "lucide-react";
import { cloneElement, isValidElement, type ReactElement, type ReactNode } from "react";

import { cn } from "@/lib/utils";

const button = cva(
  "inline-flex cursor-pointer select-none items-center justify-center gap-1.5 rounded-md border font-medium whitespace-nowrap transition-[color,background-color,border-color,transform,box-shadow] duration-150 active:translate-y-[0.5px] active:scale-[0.98] disabled:pointer-events-none disabled:opacity-45 data-disabled:pointer-events-none data-disabled:opacity-45 [&_svg]:size-3.5 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        primary:
          "border-primary bg-primary font-medium text-primary-foreground shadow-control hover:bg-primary-hover active:bg-primary-edge",
        secondary:
          "border-border bg-card text-foreground shadow-control hover:bg-accent active:bg-overlay/[.07]",
        ghost:
          "border-transparent bg-transparent text-muted-foreground hover:bg-accent hover:text-foreground active:bg-overlay/[.08]",
        danger:
          "border-destructive bg-destructive font-medium text-destructive-foreground shadow-control hover:bg-destructive/90 active:bg-destructive",
      },
      size: {
        lg: "h-9 px-4 text-[13px]",
        md: "h-8 px-3 text-xs",
        sm: "h-7 px-2.5 text-2xs",
        icon: "size-7 px-0",
      },
    },
    defaultVariants: { variant: "secondary", size: "md" },
  },
);

export interface ButtonProps
  extends ButtonPrimitive.Props,
    VariantProps<typeof button> {
  /** 写操作执行中：自动禁用、标注 aria-busy 并渲染旋转加载图标。 */
  pending?: boolean;
  /** 执行中时的替换文案（省略则沿用 children）。 */
  pendingText?: ReactNode;
}

export function Button({
  variant,
  size,
  pending = false,
  pendingText,
  disabled,
  children,
  className,
  render,
  nativeButton,
  type,
  ...props
}: ButtonProps) {
  const isNative = nativeButton ?? !render;
  const resolvedRender =
    isValidElement<{ role?: string }>(render) && render.type === "a" && render.props.role === undefined
      ? cloneElement(render as ReactElement<{ role?: string }>, { role: "link" })
      : render;
  return (
    <ButtonPrimitive
      render={resolvedRender}
      nativeButton={isNative}
      type={isNative ? (type ?? "button") : type}
      disabled={disabled || pending}
      aria-busy={pending || undefined}
      className={cn(button({ variant, size }), className)}
      {...props}
    >
      {pending && <Loader2 aria-hidden className="animate-spin" />}
      {pending && pendingText !== undefined ? pendingText : children}
    </ButtonPrimitive>
  );
}
