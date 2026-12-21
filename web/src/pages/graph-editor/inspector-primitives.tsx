/**
 * 节点属性检查器共享表单原语：统一所有节点表单与子编辑器的视觉层级、控件体系与交互节奏。
 * 独立于 node-form.tsx，供 node-form / compute-form / value-spec-editor / dry-run-panel 共用，避免循环依赖。
 */
import { ArrowDown, ArrowUp, ChevronRight, CircleHelp, Plus, Trash2 } from "lucide-react";
import { useMemo, type ReactNode } from "react";

import type { Definition } from "@/api/resources";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import {
  Combobox,
  ComboboxContent,
  ComboboxEmpty,
  ComboboxInput,
  ComboboxInputGroup,
  ComboboxItem,
  ComboboxList,
  ComboboxTrigger,
} from "@/components/ui/combobox";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import {
  Select as SelectPrimitive,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

export function HelpTip({ content, label = "说明" }: { content?: ReactNode; label?: string }) {
  if (!content) return null;
  return (
    <Tip content={content} side="top">
      <button
        type="button"
        aria-label={label}
        className="inline-flex size-4 shrink-0 cursor-help items-center justify-center rounded-full text-faint transition-colors hover:bg-overlay/[.06] hover:text-foreground focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none"
      >
        <CircleHelp aria-hidden className="size-3" />
      </button>
    </Tip>
  );
}

export function Field({
  label,
  aside,
  tip,
  hint,
  className,
  children,
}: {
  label: string;
  aside?: ReactNode;
  tip?: ReactNode;
  hint?: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div className={cn("flex min-w-0 flex-col gap-1", className)}>
      <div className="flex items-center justify-between gap-2">
        <span className="inline-flex min-w-0 items-center gap-1 text-2xs font-medium text-muted-foreground">
          <span className="truncate">{label}</span>
          {tip && <HelpTip content={tip} label={`${label}说明`} />}
        </span>
        {aside && <span className="truncate font-mono text-2xs text-faint">{aside}</span>}
      </div>
      {children}
      {hint && <span className="text-2xs leading-snug text-faint">{hint}</span>}
    </div>
  );
}

/** 基于 Base UI Select 的统一表单下拉框，替代原生 `<select>`。 */
export function Select<T extends string>({
  value,
  options,
  onChange,
  placeholder,
  disabled,
  ariaLabel,
  size = "md",
  className,
}: {
  value: T | "";
  options: readonly [T, string][];
  onChange: (v: T) => void;
  ariaLabel?: string;
  placeholder?: string;
  disabled?: boolean;
  size?: "sm" | "md";
  className?: string;
}) {
  const items = [
    ...(value && !options.some(([v]) => v === value)
      ? [{ value, label: `${value}（不可用）` }]
      : []),
    ...options.map(([v, label]) => ({ value: v, label })),
  ];
  return (
    <SelectPrimitive<T>
      value={value || null}
      items={items}
      disabled={disabled}
      onValueChange={(next) => {
        if (next != null) onChange(next);
      }}
    >
      <SelectTrigger aria-label={ariaLabel} size={size} className={cn("bg-card", className)}>
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent>
        <SelectGroup>
          {items.map(({ value: v, label }) => (
            <SelectItem key={v} value={v}>
              {label}
            </SelectItem>
          ))}
        </SelectGroup>
      </SelectContent>
    </SelectPrimitive>
  );
}

/** 互斥小选项（基于 Base UI RadioGroup）：圆角滑槽 + 卡片高光态，支持方向键漫游。 */
export function Segmented<T extends string>({
  value,
  options,
  onChange,
  disabled,
  label,
}: {
  value: T;
  options: readonly [T, string][];
  onChange: (v: T) => void;
  disabled?: boolean;
  label?: string;
}) {
  return (
    <RadioGroup
      aria-label={label}
      value={value}
      disabled={disabled}
      onValueChange={onChange}
      className="grid h-8 min-w-0 auto-cols-fr grid-flow-col gap-0.5 rounded-lg bg-overlay/[.06] p-0.5"
    >
      {options.map(([v, text]) => (
        <RadioGroupItem
          key={v}
          value={v}
          className="flex min-w-0 items-center justify-center rounded-md px-2 text-2xs text-muted-foreground transition-colors hover:text-foreground data-checked:bg-card data-checked:font-medium data-checked:text-foreground data-checked:shadow-xs data-checked:ring-1 data-checked:ring-border"
        >
          <span className="truncate">{text}</span>
        </RadioGroupItem>
      ))}
    </RadioGroup>
  );
}

export function Check({
  label,
  checked,
  onChange,
  disabled,
  ariaLabel,
}: {
  label: string;
  checked: boolean;
  onChange: (v: boolean) => void;
  disabled?: boolean;
  ariaLabel?: string;
}) {
  return (
    <Label className="flex cursor-pointer items-center gap-2 text-xs font-normal text-body has-disabled:opacity-45">
      <Checkbox
        aria-label={ariaLabel}
        className="size-3.5"
        checked={checked}
        disabled={disabled}
        onCheckedChange={onChange}
      />
      {label}
    </Label>
  );
}

/** 分组信息卡片：清晰界定配置块，标题右侧附带当前配置的实时摘要胶囊。 */
export function Section({
  title,
  aside,
  tip,
  children,
}: {
  title: string;
  aside?: ReactNode;
  tip?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="flex flex-col gap-2.5 rounded-xl border border-border-soft bg-inset/45 p-3">
      <div className="flex min-w-0 items-center gap-1.5">
        <h4 className="shrink-0 text-xs font-semibold text-foreground">{title}</h4>
        {tip && <HelpTip content={tip} label={`${title}说明`} />}
        {aside && (
          <span className="ml-auto max-w-[65%] truncate rounded-md border border-border-soft bg-card px-1.5 py-0.5 font-mono text-2xs text-muted-foreground">
            {aside}
          </span>
        )}
      </div>
      {children}
    </section>
  );
}

/** 统一折叠区块：默认收起低频/高级设置，头部右侧展示非默认摘要。 */
export function CollapsibleSection({
  title,
  icon,
  summary,
  open,
  defaultOpen = false,
  onOpenChange,
  triggerAriaLabel,
  children,
}: {
  title: string;
  icon?: ReactNode;
  summary?: ReactNode;
  open?: boolean;
  defaultOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
  triggerAriaLabel?: string;
  children: ReactNode;
}) {
  return (
    <Collapsible
      open={open}
      defaultOpen={defaultOpen}
      onOpenChange={onOpenChange}
      className="group overflow-hidden rounded-xl border border-border-soft bg-inset/35"
    >
      <CollapsibleTrigger
        aria-label={triggerAriaLabel}
        className="flex w-full cursor-pointer items-center justify-between gap-2 px-3 py-2.5 text-left text-xs font-medium text-foreground transition-colors select-none hover:bg-overlay/[.03] focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none"
      >
        <span className="flex shrink-0 items-center gap-1.5">
          <ChevronRight
            aria-hidden
            className="size-3.5 text-faint transition-transform group-data-open:rotate-90"
          />
          {icon}
          <span>{title}</span>
        </span>
        {summary != null && (
          <span className="min-w-0 truncate font-mono text-2xs font-normal text-muted-foreground tabular-nums">
            {summary}
          </span>
        )}
      </CollapsibleTrigger>
      <CollapsibleContent className="flex flex-col gap-3 border-t border-border-soft bg-card p-3">
        {children}
      </CollapsibleContent>
    </Collapsible>
  );
}

/** 可折叠、可排序、可删除的规则/计算项卡片：收起时以紧凑胶囊展示完整摘要。 */
export function Item({
  index,
  title,
  summary,
  warning,
  open,
  onToggle,
  removeLabel,
  moveUpLabel,
  moveDownLabel,
  onRemove,
  onMoveUp,
  onMoveDown,
  children,
}: {
  index: number;
  title: string;
  summary: string;
  warning?: string;
  open: boolean;
  onToggle: () => void;
  removeLabel: string;
  moveUpLabel?: string;
  moveDownLabel?: string;
  onRemove?: () => void;
  onMoveUp?: () => void;
  onMoveDown?: () => void;
  children: ReactNode;
}) {
  return (
    <Collapsible
      open={open}
      onOpenChange={onToggle}
      className={cn(
        "overflow-hidden rounded-xl border transition-colors",
        warning
          ? "border-destructive/55 bg-card"
          : open
            ? "border-primary/35 bg-card shadow-xs ring-1 ring-primary/10"
            : "border-border-soft bg-card/70 hover:border-input hover:bg-card",
      )}
    >
      <div className={cn("flex min-h-9 items-center gap-1 pr-1.5", open && "bg-inset/40")}>
        <CollapsibleTrigger className="flex min-h-9 min-w-0 flex-1 cursor-pointer items-center gap-2 pl-2.5 text-left focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none">
          <ChevronRight
            className={cn(
              "size-3.5 shrink-0 text-faint transition-transform",
              open && "rotate-90 text-foreground",
            )}
          />
          <span
            className={cn(
              "grid size-5 shrink-0 place-items-center rounded-md font-mono text-2xs font-semibold",
              open ? "bg-primary/14 text-foreground" : "bg-overlay/[.06] text-muted-foreground",
            )}
          >
            {index + 1}
          </span>
          <span className="shrink-0 text-xs font-medium text-foreground">{title}</span>
          {warning && (
            <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-2xs font-medium text-fail-fg">
              {warning}
            </span>
          )}
          {!open && (
            <Tip content={summary}>
              <span className="min-w-0 truncate rounded bg-inset px-1.5 py-0.5 font-mono text-2xs text-muted-foreground">
                {summary}
              </span>
            </Tip>
          )}
        </CollapsibleTrigger>
        <div className="ml-auto flex shrink-0 items-center gap-0.5">
          {onMoveUp && (
            <Tip content="上移优先级">
              <button
                type="button"
                aria-label={moveUpLabel ?? `上移${title}`}
                className="grid size-6 place-items-center rounded-md text-faint hover:bg-overlay/[.06] hover:text-foreground"
                onClick={onMoveUp}
              >
                <ArrowUp className="size-3" />
              </button>
            </Tip>
          )}
          {onMoveDown && (
            <Tip content="下移优先级">
              <button
                type="button"
                aria-label={moveDownLabel ?? `下移${title}`}
                className="grid size-6 place-items-center rounded-md text-faint hover:bg-overlay/[.06] hover:text-foreground"
                onClick={onMoveDown}
              >
                <ArrowDown className="size-3" />
              </button>
            </Tip>
          )}
          {onRemove && (
            <Tip content={removeLabel}>
              <button
                type="button"
                aria-label={removeLabel}
                className="grid size-6 place-items-center rounded-md text-faint hover:bg-accent hover:text-fail-fg focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none"
                onClick={onRemove}
              >
                <Trash2 className="size-3.5" />
              </button>
            </Tip>
          )}
        </div>
      </div>
      <CollapsibleContent className="flex flex-col gap-3 border-t border-border-soft p-3">
        {children}
      </CollapsibleContent>
    </Collapsible>
  );
}

export function AddButtonRow({
  children,
  stickyAtPanelBottom = true,
}: {
  children: ReactNode;
  stickyAtPanelBottom?: boolean;
}) {
  return (
    <div
      className={cn(
        "grid auto-cols-fr grid-flow-col gap-2",
        stickyAtPanelBottom &&
          "sticky -bottom-3.5 z-10 -mx-4 -mb-3.5 bg-gradient-to-t from-background via-background to-transparent px-4 pt-2 pb-3.5",
      )}
    >
      {children}
    </div>
  );
}

export function AddButton({ onClick, children }: { onClick: () => void; children: ReactNode }) {
  return (
    <Button
      size="sm"
      variant="ghost"
      className="w-full rounded-lg border-dashed border-input bg-card hover:border-foreground/35 hover:bg-accent/55 hover:text-foreground"
      onClick={onClick}
    >
      <Plus />
      {children}
    </Button>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return (
    <p className="rounded-xl border border-dashed border-border-soft bg-inset/30 px-3 py-4 text-center text-2xs text-faint">
      {children}
    </p>
  );
}

/** 可输入搜索的公式选择器（基于 Base UI Combobox）：支持按名称/ID/输出过滤与键盘导航。 */
export function FormulaCombobox({
  value,
  formulas,
  onChange,
  placeholder = "选择公式",
  ariaLabel = "公式",
}: {
  value: string;
  formulas: readonly Definition[];
  onChange: (id: string) => void;
  placeholder?: string;
  ariaLabel?: string;
}) {
  const items = useMemo(() => {
    const selected = formulas.find((f) => f.formula_id === value);
    const list: { value: string; label: string; hay: string; unavailable?: boolean }[] = [];
    if (value && !selected) {
      list.push({
        value,
        label: `${value}（不可用）`,
        hay: value.toLowerCase(),
        unavailable: true,
      });
    }
    for (const f of formulas) {
      list.push({
        value: f.formula_id,
        label: f.name,
        hay: [f.name, f.formula_id, ...f.outputs.map((o) => o.name)].join(" ").toLowerCase(),
      });
    }
    return list;
  }, [formulas, value]);

  const selectedItem = useMemo(
    () => items.find((item) => item.value === value) ?? null,
    [items, value],
  );

  return (
    <Combobox
      items={items}
      value={selectedItem}
      openOnInputClick
      autoHighlight
      isItemEqualToValue={(a, b) => a.value === b.value}
      itemToStringLabel={(item) => item.label}
      itemToStringValue={(item) => item.value}
      filter={(item, query) => {
        const needle = query.trim().toLowerCase();
        return !needle || item.hay.includes(needle);
      }}
      onValueChange={(next) => {
        if (next && !next.unavailable) onChange(next.value);
      }}
    >
      <ComboboxInputGroup>
        <ComboboxInput aria-label={ariaLabel} placeholder={placeholder} />
        <ComboboxTrigger aria-label={`展开${ariaLabel}列表`} />
      </ComboboxInputGroup>
      <ComboboxContent>
        <ComboboxEmpty>没有匹配的公式</ComboboxEmpty>
        <ComboboxList aria-label={ariaLabel} className="max-h-64 overflow-y-auto">
          {(item: (typeof items)[number]) => (
            <ComboboxItem key={item.value} value={item} disabled={item.unavailable}>
              {item.label}
            </ComboboxItem>
          )}
        </ComboboxList>
      </ComboboxContent>
    </Combobox>
  );
}
