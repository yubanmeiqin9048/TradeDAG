/**
 * 共享 Tailwind 样式配方。组件和页面里需要相同外观的元素（如作为按钮的链接、裸表格）都从这里取类名，
 * 保证同一外观只有一个来源。
 */

import { extendTailwindMerge, type ClassNameValue } from "tailwind-merge";

// 自定义字号须登记为 text 主题值，否则 text-micro 会被当作颜色，与 text-muted 合并时误删。
const merge = extendTailwindMerge({
  extend: {
    theme: {
      text: ["micro", "meta", "body"],
    },
  },
});

/**
 * 合并类名并消解冲突的 utility：后出现的覆盖先出现的，便于调用方用 className 覆盖组件默认值。
 */
export function cx(...values: ClassNameValue[]): string {
  return merge(values);
}

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger" | "link";

const BUTTON_BASE =
  "inline-flex items-center justify-center gap-1.5 h-[30px] px-2.5 border border-line-strong rounded-md bg-panel " +
  "text-ink-2 text-body font-medium whitespace-nowrap no-underline cursor-pointer " +
  "hover:not-disabled:bg-panel-subtle hover:not-disabled:border-neutral-dot hover:no-underline " +
  "active:not-disabled:translate-y-px disabled:opacity-55 disabled:cursor-not-allowed";

const BUTTON_VARIANTS: Record<ButtonVariant, string> = {
  secondary: "",
  primary:
    "border-primary bg-primary text-white hover:not-disabled:border-primary-hover hover:not-disabled:bg-primary-hover",
  ghost:
    "border-transparent bg-transparent text-muted hover:not-disabled:border-transparent hover:not-disabled:bg-hover hover:not-disabled:text-ink",
  danger:
    "border-danger-border-strong bg-panel text-danger hover:not-disabled:bg-danger-bg hover:not-disabled:border-[#f04438]",
  link:
    "h-auto px-0.5 border-transparent bg-transparent text-primary hover:not-disabled:bg-transparent hover:not-disabled:border-transparent hover:not-disabled:underline",
};

/** 按钮外观；`<a>` 等非 button 元素也可直接使用。 */
export function buttonClass(variant: ButtonVariant = "secondary", size: "sm" | "md" = "md"): string {
  return cx(BUTTON_BASE, BUTTON_VARIANTS[variant], size === "sm" && "h-[26px] px-2 text-meta");
}

export type IconButtonTone = "default" | "danger" | "muted";

export function iconButtonClass(tone: IconButtonTone = "default"): string {
  return cx(
    "inline-flex flex-none items-center justify-center size-[26px] p-0 border-0 rounded-md bg-transparent text-muted cursor-pointer",
    "hover:not-disabled:bg-hover hover:not-disabled:text-ink active:not-disabled:translate-y-px",
    "disabled:opacity-45 disabled:cursor-not-allowed",
    tone === "danger" && "hover:not-disabled:bg-danger-bg hover:not-disabled:text-danger",
    tone === "muted" && "text-neutral-dot",
  );
}

/** 单行输入、下拉和多行文本共用的边框、聚焦与禁用外观。 */
export const inputClass =
  "w-full h-[30px] px-[9px] border border-line-strong rounded-md bg-white text-ink text-body outline-none " +
  "placeholder:text-muted focus:border-primary focus:shadow-[0_0_0_3px_rgba(37,99,235,0.12)] " +
  "disabled:bg-panel-subtle disabled:text-muted disabled:cursor-not-allowed";

export const textareaClass = cx(
  inputClass,
  "h-auto min-h-[120px] py-2 resize-y font-code text-body leading-[1.55]",
);

// 下拉箭头由两段渐变拼成，垂直居中，避免不同控件高度下错位。
export const selectClass = cx(
  inputClass,
  "appearance-none pr-[26px] bg-no-repeat " +
    "bg-[linear-gradient(45deg,transparent_50%,var(--muted)_50%),linear-gradient(135deg,var(--muted)_50%,transparent_50%)] " +
    "bg-[position:calc(100%-14px)_center,calc(100%-10px)_center] bg-[size:4px_4px,4px_4px]",
);

export const fieldClass = "flex flex-col gap-1 min-w-0";
export const fieldLabelClass = "text-micro text-muted";
export const fieldHintClass = "text-micro text-muted";
export const fieldErrorClass = "text-micro text-danger";

export const panelClass = "min-w-0 rounded-md border border-line bg-panel";
export const panelHeadClass = "flex items-start justify-between gap-3 px-3.5 py-3 border-b border-line";
export const panelTitleClass = "[&_h2]:text-base [&_h2]:font-semibold [&_p]:mt-0.5 [&_p]:text-meta [&_p]:text-muted";
export const panelActionsClass = "flex flex-none items-center gap-1.5";

/** 表单两列网格与纵向表单栈，字段间距统一 10px。 */
export const formGridClass = "grid grid-cols-2 gap-2.5";
export const formStackClass = "flex flex-col gap-2.5";

/** 汇总格：浅底细边框；标签为元数据字号，数值字号由调用方追加（如 text-[17px]）。 */
export const summaryCellClass = "rounded-md border border-line bg-panel-subtle px-2.5 py-2";
export const summaryLabelClass = "block text-micro text-muted";
export const summaryValueClass = "block mt-px font-num font-semibold tracking-[-0.02em] tabular-nums";

/** 侧栏与配置区的小标题。 */
export const sideTitleClass =
  "flex items-center justify-between gap-2 text-micro font-semibold tracking-[0.05em] text-muted";

/** 键值列表：标签左对齐、值右对齐并允许任意断行。 */
export const kvClass = "m-0 flex flex-col gap-1.5";
export const kvRowClass =
  "flex items-baseline justify-between gap-3 text-meta [&_dd]:m-0 [&_dd]:min-w-0 [&_dd]:text-right [&_dd]:[overflow-wrap:anywhere] [&_dt]:flex-none [&_dt]:text-muted";

/** 运行台右侧检查器；≤1359px 变为右侧覆盖层，由 deck 上的 data-insp-open 控制滑入。 */
export const deckInspectorClass =
  "flex min-h-0 flex-col border-l border-line bg-panel [grid-area:insp] " +
  "max-[1359px]:fixed max-[1359px]:top-14 max-[1359px]:right-0 max-[1359px]:bottom-0 max-[1359px]:z-30 max-[1359px]:w-[360px] " +
  "max-[1359px]:translate-x-full max-[1359px]:shadow-overlay max-[1359px]:transition-transform max-[1359px]:duration-[180ms] max-[1359px]:ease-out " +
  "max-[1359px]:group-data-[insp-open]:translate-x-0";

export const sectionTitleClass = "flex items-center justify-between gap-2 mb-2 text-body font-semibold";

/**
 * 数据表格。th/td 等子元素样式通过任意变体集中在 table 上，页面只需给 table 这一个类名。
 * 数字列加 data-num（或 className="num" 由 numClass 提供），选中行加 data-selected。
 */
export const tableClass = cx(
  "w-full border-collapse text-body",
  "[&_th]:sticky [&_th]:top-0 [&_th]:z-[1] [&_th]:h-8 [&_th]:px-2.5 [&_th]:border-b [&_th]:border-line [&_th]:bg-panel",
  "[&_th]:text-micro [&_th]:font-semibold [&_th]:tracking-[0.04em] [&_th]:text-muted [&_th]:text-left [&_th]:whitespace-nowrap",
  "[&_td]:h-[38px] [&_td]:px-2.5 [&_td]:border-b [&_td]:border-line-soft [&_td]:align-middle [&_td]:whitespace-nowrap",
  "[&_tbody_tr:hover]:bg-panel-subtle [&_tbody_tr[data-selected]]:bg-primary-soft",
  "[&_.num]:text-right [&_.num]:font-num [&_.num]:tabular-nums",
  "[&_tbody_tr[data-clickable]]:cursor-pointer [&_tbody_tr[data-clickable]:active]:brightness-[0.97]",
);

export const tableWrapClass = "w-full min-w-0 overflow-auto";
export const tableToolbarClass = "flex flex-wrap items-center gap-2 px-3 py-2.5 border-b border-line";

export const pageClass = "h-full overflow-auto px-6 pt-5 pb-8 max-[1199px]:p-4";
export const pageHeadClass = "flex items-start justify-between gap-4 mb-4";
export const pageTitleClass = "text-[20px] font-semibold tracking-[-0.02em]";
export const pageDescClass = "mt-1 max-w-[74ch] text-body text-muted-strong";
export const pageMetaClass = "flex flex-wrap gap-3 mt-1.5 text-meta text-muted";
export const pageActionsClass = "flex flex-none items-start gap-2";

/** 左侧列表 + 右侧主体的两栏布局；窄屏下堆叠。 */
export const layoutTwoClass = "grid grid-cols-[280px_minmax(0,1fr)] items-start gap-4";
export const sectionStackClass = "flex flex-col gap-4";

export const countBadgeClass =
  "inline-flex items-center justify-center min-w-[18px] h-4 px-[5px] rounded-full bg-hover text-muted font-num text-micro";

export const confirmBodyClass = "flex flex-col gap-2.5 text-body";

export const codeClass = "font-code";
export const numClass = "font-num tabular-nums";
export const linkButtonClass =
  "p-0 border-0 bg-transparent text-primary underline underline-offset-2 cursor-pointer [font:inherit]";
