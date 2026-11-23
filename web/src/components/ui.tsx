import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type InputHTMLAttributes,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from "react";
import { createPortal } from "react-dom";
import { errorCode, errorContext, errorMessage, shortId } from "../lib/format";
import {
  buttonClass,
  countBadgeClass,
  cx,
  fieldClass,
  fieldErrorClass,
  fieldHintClass,
  fieldLabelClass,
  iconButtonClass,
  inputClass,
  kvClass,
  kvRowClass,
  pageActionsClass,
  pageClass,
  pageDescClass,
  pageHeadClass,
  pageMetaClass,
  pageTitleClass,
  panelActionsClass,
  panelClass,
  panelHeadClass,
  panelTitleClass,
  selectClass,
  tableWrapClass,
  textareaClass,
  confirmBodyClass,
  type ButtonVariant,
  type IconButtonTone,
} from "../lib/styles";
import { Icon, type IconName } from "./Icon";

export { cx };

export type Tone = "neutral" | "info" | "success" | "warning" | "danger" | "unknown" | "muted";

const toneIcon: Record<Tone, IconName> = {
  neutral: "info",
  info: "info",
  success: "checkCircle",
  warning: "alertCircle",
  danger: "warning",
  unknown: "alertCircle",
  muted: "info",
};

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: ButtonVariant;
  size?: "sm" | "md";
  loading?: boolean;
  icon?: IconName;
};

export function Button({
  variant = "secondary",
  size = "md",
  loading = false,
  icon,
  children,
  className,
  disabled,
  type = "button",
  ...rest
}: ButtonProps) {
  return (
    <button
      type={type}
      className={cx(buttonClass(variant, size), className)}
      data-variant={variant}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      {...rest}
    >
      {loading ? (
        <span className="size-3 animate-spin rounded-full border-2 border-current border-r-transparent" aria-hidden="true" />
      ) : icon ? (
        <Icon name={icon} size={14} />
      ) : null}
      {children}
    </button>
  );
}

type IconButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  icon: IconName;
  label: string;
  size?: number;
  tone?: IconButtonTone;
};

export function IconButton({ icon, label, size = 16, tone = "default", className, type = "button", ...rest }: IconButtonProps) {
  return (
    <button type={type} className={cx(iconButtonClass(tone), className)} aria-label={label} title={label} {...rest}>
      <Icon name={icon} size={size} />
    </button>
  );
}

export function Field({
  label,
  hint,
  error,
  children,
  className,
}: {
  label: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <label className={cx(fieldClass, className)}>
      <span className={fieldLabelClass}>{label}</span>
      {children}
      {hint ? <span className={fieldHintClass}>{hint}</span> : null}
      {error ? <span className={fieldErrorClass}>{error}</span> : null}
    </label>
  );
}

export function TextInput({ className, ...rest }: InputHTMLAttributes<HTMLInputElement>) {
  return <input className={cx(inputClass, className)} {...rest} />;
}

export function TextArea({ className, ...rest }: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea className={cx(textareaClass, className)} {...rest} />;
}

export function Select({ className, children, ...rest }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select className={cx(selectClass, className)} {...rest}>
      {children}
    </select>
  );
}

export function Checkbox({
  label,
  checked,
  onChange,
  disabled,
  name,
}: {
  label: ReactNode;
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
  name?: string;
}) {
  return (
    <label
      className={cx(
        "relative inline-flex cursor-pointer select-none items-center gap-1.5 text-meta text-ink-2",
        disabled && "cursor-not-allowed opacity-55",
      )}
    >
      <input
        type="checkbox"
        className="peer absolute size-px opacity-0"
        name={name}
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.currentTarget.checked)}
      />
      <span
        className={cx(
          "inline-flex size-3.5 flex-none items-center justify-center rounded-sm border border-line-strong bg-white text-white",
          "peer-checked:border-primary peer-checked:bg-primary",
          "peer-focus-visible:outline-2 peer-focus-visible:outline-offset-1 peer-focus-visible:outline-primary",
        )}
        aria-hidden="true"
      >
        {checked ? <Icon name="check" size={11} /> : null}
      </span>
      <span>{label}</span>
    </label>
  );
}

export function Switch({
  checked,
  onChange,
  label,
  disabled,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
  label: string;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      title={label}
      className={cx(
        "relative h-4 w-7 flex-none cursor-pointer rounded-full border-0 p-0 disabled:cursor-not-allowed disabled:opacity-50",
        checked ? "bg-primary" : "bg-line-strong",
      )}
      onClick={() => onChange(!checked)}
      disabled={disabled}
    >
      <span
        className={cx(
          "absolute top-0.5 size-3 rounded-full bg-white shadow-[0_1px_2px_rgba(16,24,40,0.18)] transition-[left] duration-150",
          checked ? "left-3.5" : "left-0.5",
        )}
      />
    </button>
  );
}

export type TabItem = {
  id: string;
  label: ReactNode;
  count?: number;
  disabled?: boolean;
};

export function Tabs({
  items,
  value,
  onChange,
  label,
  className,
}: {
  items: TabItem[];
  value: string;
  onChange: (id: string) => void;
  label: string;
  className?: string;
}) {
  const listRef = useRef<HTMLDivElement>(null);
  const enabled = items.filter((item) => !item.disabled);
  // 只有当前标签进入 Tab 序列；当前值不可用时退回第一个可用标签。
  const focusId = enabled.some((item) => item.id === value) ? value : enabled[0]?.id;

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    const index = enabled.findIndex((item) => item.id === value);
    let next: TabItem | undefined;
    if (event.key === "ArrowRight") next = enabled[(index + 1) % enabled.length];
    else if (event.key === "ArrowLeft") next = enabled[(index - 1 + enabled.length) % enabled.length];
    else if (event.key === "Home") next = enabled[0];
    else if (event.key === "End") next = enabled[enabled.length - 1];
    if (!next) return;
    event.preventDefault();
    onChange(next.id);
    listRef.current?.querySelector<HTMLElement>(`[data-tab-id="${CSS.escape(next.id)}"]`)?.focus();
  };

  return (
    <div
      ref={listRef}
      className={cx("flex items-center gap-4 overflow-x-auto border-b border-line", className)}
      role="tablist"
      aria-label={label}
      onKeyDown={handleKeyDown}
    >
      {items.map((item) => (
        <button
          key={item.id}
          type="button"
          role="tab"
          data-tab-id={item.id}
          aria-selected={item.id === value}
          tabIndex={item.id === focusId ? 0 : -1}
          className={cx(
            "inline-flex cursor-pointer items-center gap-[5px] whitespace-nowrap border-0 border-b-2 border-transparent bg-transparent pt-2 pb-[7px] text-[11.5px] text-muted",
            "hover:text-ink disabled:cursor-not-allowed disabled:opacity-50",
            "aria-selected:border-primary aria-selected:font-medium aria-selected:text-ink",
          )}
          onClick={() => onChange(item.id)}
          disabled={item.disabled}
        >
          {item.label}
          {item.count !== undefined ? (
            <span className="inline-flex h-[15px] min-w-4 items-center justify-center rounded-full bg-hover px-1 font-num text-micro text-muted">
              {item.count}
            </span>
          ) : null}
        </button>
      ))}
    </div>
  );
}

const PILL_TONES: Record<Tone, string> = {
  neutral: "border-line bg-hover text-[#475467]",
  info: "border-info-border bg-info-bg text-info",
  success: "border-success-border bg-success-bg text-success",
  warning: "border-warning-border bg-warning-bg text-warning",
  danger: "border-danger-border bg-danger-bg text-danger",
  unknown: "border-dashed border-danger-border-strong bg-white text-danger",
  muted: "border-line bg-transparent text-muted",
};

export function StatusPill({
  tone = "neutral",
  children,
  icon,
  title,
  className,
}: {
  tone?: Tone;
  children: ReactNode;
  icon?: IconName;
  title?: string;
  className?: string;
}) {
  return (
    <span
      className={cx(
        "inline-flex h-5 items-center gap-1 whitespace-nowrap rounded-full border px-[7px] text-micro leading-none font-medium",
        PILL_TONES[tone],
        className,
      )}
      title={title}
    >
      {icon ? <Icon name={icon} size={12} /> : null}
      <span>{children}</span>
    </span>
  );
}

const DOT_TONES: Record<Tone, string> = {
  neutral: "bg-neutral-dot",
  muted: "bg-neutral-dot",
  info: "bg-primary",
  success: "bg-[#12b76a]",
  warning: "bg-[#f79009]",
  danger: "bg-[#f04438]",
  unknown: "border border-neutral-dot bg-transparent",
};

export function StateDot({ tone = "neutral", title }: { tone?: Tone; title?: string }) {
  return (
    <span
      className={cx("inline-block size-[7px] flex-none rounded-full", DOT_TONES[tone])}
      title={title}
      aria-hidden={title ? undefined : true}
    />
  );
}

export function Panel({
  title,
  subtitle,
  actions,
  children,
  className,
  bodyClassName,
  flush = false,
}: {
  title?: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
  flush?: boolean;
}) {
  return (
    <section className={cx(panelClass, className)}>
      {title || actions ? (
        <header className={panelHeadClass}>
          <div className={panelTitleClass}>
            {title ? <h2>{title}</h2> : null}
            {subtitle ? <p>{subtitle}</p> : null}
          </div>
          {actions ? <div className={panelActionsClass}>{actions}</div> : null}
        </header>
      ) : null}
      <div className={cx(!flush && "p-3.5", bodyClassName)}>{children}</div>
    </section>
  );
}

export function PageHeader({
  title,
  description,
  meta,
  actions,
}: {
  title: ReactNode;
  description?: ReactNode;
  meta?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <header className={pageHeadClass}>
      <div>
        <h1 className={pageTitleClass}>{title}</h1>
        {description ? <p className={pageDescClass}>{description}</p> : null}
        {meta ? <div className={pageMetaClass}>{meta}</div> : null}
      </div>
      {actions ? <div className={pageActionsClass}>{actions}</div> : null}
    </header>
  );
}

/** 页面滚动容器；页面根元素使用，统一内边距与滚动行为。 */
export function Page({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cx(pageClass, className)}>{children}</div>;
}

export function TableWrap({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cx(tableWrapClass, className)}>{children}</div>;
}

export function Pagination({
  offset,
  limit,
  total,
  onChange,
  disabled,
}: {
  offset: number;
  limit: number;
  total: number;
  onChange: (offset: number) => void;
  disabled?: boolean;
}) {
  // 起点收敛到最后一条之内，避免偏移落在总数之后时出现「101–5」这类倒挂文案。
  const first = Math.min(offset, Math.max(total - 1, 0));
  const start = total === 0 ? 0 : first + 1;
  const end = Math.min(first + limit, total);
  return (
    <div className="flex items-center justify-between gap-3 border-t border-line px-3 py-2 text-meta text-muted">
      <span className="font-num tabular-nums">{total === 0 ? "0 条" : `${start}–${end} / 共 ${total} 条`}</span>
      <div className="flex gap-1.5">
        <Button size="sm" disabled={disabled || offset <= 0} onClick={() => onChange(Math.max(0, offset - limit))}>
          上一页
        </Button>
        <Button size="sm" disabled={disabled || offset + limit >= total} onClick={() => onChange(offset + limit)}>
          下一页
        </Button>
      </div>
    </div>
  );
}

export function TableSkeleton({ rows = 5, columns = 6 }: { rows?: number; columns?: number }) {
  return (
    <div className="px-3 py-2.5" aria-label="正在加载" role="status">
      {Array.from({ length: rows }, (_, row) => (
        <div
          className="grid gap-3 border-b border-line-soft py-[9px]"
          key={row}
          style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}
        >
          {Array.from({ length: columns }, (_, column) => (
            <span
              className="inline-block h-2.5 animate-shimmer rounded-sm bg-[linear-gradient(90deg,#eef1f4_25%,#e4e7ec_37%,#eef1f4_63%)] bg-size-[400%_100%]"
              key={column}
              style={{ width: `${50 + ((row + column) % 4) * 12}%` }}
            />
          ))}
        </div>
      ))}
    </div>
  );
}

export function EmptyState({
  icon = "info",
  title,
  description,
  action,
}: {
  icon?: IconName;
  title: ReactNode;
  description?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="px-4 py-7 text-center text-muted">
      <Icon name={icon} size={22} className="text-neutral-dot" />
      <h3 className="mt-2 text-base font-semibold text-ink">{title}</h3>
      {description ? <p className="mx-auto mt-1 max-w-[44ch] text-[11.5px] leading-[1.55]">{description}</p> : null}
      {action ? <div className="mt-3">{action}</div> : null}
    </div>
  );
}

const NOTICE_TONES: Record<Tone, string> = {
  info: "border-info-border bg-info-bg text-info",
  success: "border-success-border bg-success-bg text-success",
  warning: "border-warning-border bg-warning-bg text-warning",
  danger: "border-danger-border bg-danger-bg text-danger",
  neutral: "border-line bg-panel-subtle text-ink-2",
  muted: "border-line bg-panel-subtle text-ink-2",
  unknown: "border-dashed border-danger-border-strong bg-danger-bg text-danger",
};

// 彩色提示的正文沿用提示色；中性与未知提示的正文用正文色，标题保留提示色。
const NOTICE_BODY_INHERITS = new Set<Tone>(["info", "success", "warning", "danger"]);

export function Notice({
  tone = "info",
  title,
  children,
  actions,
  icon,
  className,
}: {
  tone?: Tone;
  title?: ReactNode;
  children?: ReactNode;
  actions?: ReactNode;
  icon?: IconName;
  /** 仅用于外边距等布局调整；色调由 tone 决定 */
  className?: string;
}) {
  return (
    <div
      className={cx("flex gap-2 rounded-md border px-3 py-2.5 text-[11.5px] leading-[1.55]", NOTICE_TONES[tone], className)}
      role={tone === "danger" || tone === "warning" ? "alert" : "status"}
    >
      <Icon name={icon ?? toneIcon[tone]} size={16} className="mt-px flex-none" />
      <div className="min-w-0">
        {title ? <strong className="block text-[11.5px] font-semibold">{title}</strong> : null}
        {children ? <div className={NOTICE_BODY_INHERITS.has(tone) ? undefined : "text-ink-2"}>{children}</div> : null}
        {actions ? <div className="mt-2 flex gap-2">{actions}</div> : null}
      </div>
    </div>
  );
}

const problemHints: Record<string, string> = {
  commit_unknown: "不要重复提交；按原身份重新查询或核对。",
  revision_conflict: "载入当前修订后再保存，不覆盖他人更改。",
  reference_conflict: "先处理引用该对象的保存修订，再继续。",
  unauthorized: "需要人工确认或显式提交授权。",
  insufficient_evidence: "证据不足时不释放预占，也不记为成交。",
  insufficient_assets: "核对单元现金、持仓与名额后再试。",
  paused: "工作流已暂停；恢复后再触发或提交。",
  expired: "期限已过；重新生成计划或重新查询。",
  busy: "本机目录被占用；退出另一实例后重试。",
};

export function ErrorState({
  error,
  onRetry,
  retryLabel = "重试",
  children,
  className,
}: {
  error: unknown;
  onRetry?: () => void;
  retryLabel?: string;
  children?: ReactNode;
  className?: string;
}) {
  const code = errorCode(error);
  const hint = code ? problemHints[code] : undefined;
  const title =
    code === "commit_unknown" || code === "timeout"
      ? "结果未知"
      : code === "revision_conflict"
        ? "修订冲突"
        : code === "unauthorized"
          ? "未获授权"
          : code === "read_failed"
            ? "读取失败"
            : code === "missing_input"
              ? "缺少必要配置"
              : "操作未完成";
  const context = errorContext(error);
  return (
    <Notice
      tone={code === "commit_unknown" || code === "timeout" ? "warning" : "danger"}
      title={title}
      className={className}
      actions={
        <>
          {onRetry ? (
            <Button size="sm" onClick={onRetry}>
              {retryLabel}
            </Button>
          ) : null}
          {children}
        </>
      }
    >
      <div>{errorMessage(error)}</div>
      {hint ? <div className="mt-[3px] text-muted">{hint}</div> : null}
      {context.length > 0 ? (
        <ul className="mt-1 ml-3.5 list-disc p-0 text-micro text-muted">
          {context.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      ) : null}
    </Notice>
  );
}

export function Dialog({
  open,
  onClose,
  title,
  description,
  children,
  footer,
  width = 520,
  dismissible = true,
}: {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  description?: ReactNode;
  children?: ReactNode;
  footer?: ReactNode;
  width?: number;
  dismissible?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const descriptionId = useId();
  const wasOpen = useRef(false);
  const triggerRef = useRef<HTMLElement | null>(null);
  // 在提交前记下触发元素；子元素的 autoFocus 会在副作用之前抢走焦点。
  if (open && !wasOpen.current) {
    triggerRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  }
  wasOpen.current = open;

  useEffect(() => {
    if (!open) return;
    const dialog = ref.current;
    if (!dialog) return;
    const trigger = triggerRef.current;
    if (!dialog.open) dialog.showModal();
    // 原生 showModal 会聚焦首个可聚焦元素（右上角关闭）；改为显式标记、首个表单控件或主操作。
    const initial =
      dialog.querySelector<HTMLElement>("[data-autofocus]:not(:disabled)") ??
      dialog.querySelector<HTMLElement>("[data-dialog-body] :is(input, select, textarea):not(:disabled)") ??
      dialog.querySelector<HTMLElement>('[data-dialog-foot] [data-variant="primary"]:not(:disabled)');
    initial?.focus();
    return () => {
      if (dialog.open) dialog.close();
      if (trigger?.isConnected) trigger.focus();
    };
  }, [open]);

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    const cancel = (event: Event) => {
      event.preventDefault();
      if (dismissible) onClose();
    };
    dialog.addEventListener("cancel", cancel);
    return () => dialog.removeEventListener("cancel", cancel);
  }, [dismissible, onClose]);

  if (!open) return null;

  return createPortal(
    <dialog
      ref={ref}
      className="m-auto max-w-[calc(100vw-32px)] rounded-lg border border-line bg-panel p-0 text-ink shadow-overlay backdrop:bg-[rgba(16,24,40,0.42)]"
      aria-labelledby={titleId}
      aria-describedby={description ? descriptionId : undefined}
      style={{ width }}
      onClick={(event) => {
        if (dismissible && event.target === ref.current) onClose();
      }}
    >
      <div className="flex items-start justify-between gap-3 px-4 pt-4">
        <div>
          <h2 id={titleId} className="text-[15px] font-semibold">
            {title}
          </h2>
          {description ? (
            <p id={descriptionId} className="mt-[3px] text-[11.5px] text-muted">
              {description}
            </p>
          ) : null}
        </div>
        {dismissible ? <IconButton icon="close" label="关闭" onClick={onClose} /> : null}
      </div>
      {children ? (
        <div data-dialog-body className="flex max-h-[calc(100vh-220px)] flex-col gap-3 overflow-auto p-4">
          {children}
        </div>
      ) : null}
      {footer ? (
        <footer data-dialog-foot className="flex justify-end gap-2 border-t border-line px-4 py-3">
          {footer}
        </footer>
      ) : null}
    </dialog>,
    document.body,
  );
}

export function ConfirmDialog({
  open,
  title,
  description,
  children,
  confirmLabel = "确认",
  cancelLabel = "取消",
  tone = "primary",
  pending = false,
  requireText,
  onConfirm,
  onCancel,
}: {
  open: boolean;
  title: ReactNode;
  description?: ReactNode;
  children?: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: "primary" | "danger";
  pending?: boolean;
  requireText?: string;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const [typed, setTyped] = useState("");
  const inputId = useId();

  useEffect(() => {
    if (open) setTyped("");
  }, [open]);

  const blocked = Boolean(requireText) && typed.trim() !== requireText;

  return (
    <Dialog
      open={open}
      onClose={onCancel}
      title={title}
      description={description}
      width={480}
      dismissible={!pending}
      footer={
        <>
          {/* 危险操作默认聚焦取消，避免回车直接执行；普通确认默认聚焦主操作。 */}
          <Button onClick={onCancel} disabled={pending} data-autofocus={tone === "danger" || undefined}>
            {cancelLabel}
          </Button>
          <Button
            variant={tone === "danger" ? "danger" : "primary"}
            onClick={onConfirm}
            loading={pending}
            disabled={blocked}
            data-autofocus={tone !== "danger" || undefined}
          >
            {confirmLabel}
          </Button>
        </>
      }
    >
      {children ? <div className={confirmBodyClass}>{children}</div> : null}
      {requireText ? (
        <Field label={`输入「${requireText}」以继续`}>
          <TextInput
            id={inputId}
            value={typed}
            onChange={(event) => setTyped(event.currentTarget.value)}
            data-autofocus
            disabled={pending}
          />
        </Field>
      ) : null}
    </Dialog>
  );
}

export type ToastMessage = {
  title: ReactNode;
  description?: ReactNode;
  tone?: Tone;
};

type ToastEntry = ToastMessage & { id: number };

const TOAST_ICON_TONES: Partial<Record<Tone, string>> = {
  success: "text-success",
  warning: "text-warning",
  danger: "text-danger",
  info: "text-info",
};

const ToastContext = createContext<{ push: (message: ToastMessage) => void } | null>(null);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastEntry[]>([]);
  const nextId = useRef(1);

  const remove = useCallback((id: number) => {
    setToasts((current) => current.filter((toast) => toast.id !== id));
  }, []);

  const push = useCallback(
    (message: ToastMessage) => {
      const id = nextId.current++;
      setToasts((current) => [...current, { ...message, id }]);
      window.setTimeout(() => remove(id), 6000);
    },
    [remove],
  );

  return (
    <ToastContext.Provider value={{ push }}>
      {children}
      <div className="pointer-events-none fixed right-4 bottom-4 z-[100] flex w-80 flex-col gap-2" aria-live="polite">
        {toasts.map((toast) => (
          <div
            key={toast.id}
            className="pointer-events-auto flex items-start gap-2 rounded-md border border-line bg-panel px-2.5 py-[9px] text-[11.5px] shadow-overlay"
            role="status"
          >
            <Icon
              name={toneIcon[toast.tone ?? "neutral"]}
              size={16}
              className={cx("mt-px flex-none", TOAST_ICON_TONES[toast.tone ?? "neutral"])}
            />
            <div className="min-w-0 flex-1">
              <strong className="block text-[11.5px] font-semibold">{toast.title}</strong>
              {toast.description ? <div>{toast.description}</div> : null}
            </div>
            <IconButton icon="close" label="关闭提示" size={14} onClick={() => remove(toast.id)} />
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast() {
  const context = useContext(ToastContext);
  if (!context) throw new Error("useToast 必须在 ToastProvider 内使用");
  return context;
}

export function IdText({ value, length = 8, label = "ID" }: { value: string | null | undefined; length?: number; label?: string }) {
  const [copied, setCopied] = useState(false);
  if (!value) return <span className="text-muted">—</span>;
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1200);
    } catch {
      setCopied(false);
    }
  };
  return (
    <span className="inline-flex max-w-full items-center gap-0.5">
      <code title={value} className="overflow-hidden text-ellipsis font-code text-micro text-muted">
        {shortId(value, length)}
      </code>
      <IconButton
        icon={copied ? "check" : "copy"}
        label={copied ? "已复制" : `复制${label}`}
        size={12}
        className="size-5"
        onClick={copy}
      />
    </span>
  );
}

export function Kv({ items }: { items: Array<[ReactNode, ReactNode]> }) {
  return (
    <dl className={kvClass}>
      {items.map(([label, value], index) => (
        <div className={kvRowClass} key={index}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function CountBadge({ value }: { value: number | string }) {
  return <span className={countBadgeClass}>{value}</span>;
}
