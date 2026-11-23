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
import { Icon, type IconName } from "./Icon";

export function cx(...values: Array<string | false | null | undefined>): string {
  return values.filter(Boolean).join(" ");
}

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
  variant?: "primary" | "secondary" | "ghost" | "danger" | "link";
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
      className={cx("btn", `btn-${variant}`, size === "sm" && "btn-sm", className)}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      {...rest}
    >
      {loading ? <span className="spinner" aria-hidden="true" /> : icon ? <Icon name={icon} size={14} /> : null}
      {children}
    </button>
  );
}

type IconButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  icon: IconName;
  label: string;
  size?: number;
  tone?: "default" | "danger" | "muted";
};

export function IconButton({ icon, label, size = 16, tone = "default", className, type = "button", ...rest }: IconButtonProps) {
  return (
    <button
      type={type}
      className={cx("icon-btn", `icon-btn-${tone}`, className)}
      aria-label={label}
      title={label}
      {...rest}
    >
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
    <label className={cx("field", className)}>
      <span className="field-label">{label}</span>
      {children}
      {hint ? <span className="field-hint">{hint}</span> : null}
      {error ? <span className="field-error">{error}</span> : null}
    </label>
  );
}

export function TextInput({ className, ...rest }: InputHTMLAttributes<HTMLInputElement>) {
  return <input className={cx("input", className)} {...rest} />;
}

export function TextArea({ className, ...rest }: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea className={cx("input", "textarea", className)} {...rest} />;
}

export function Select({ className, children, ...rest }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select className={cx("input", "select", className)} {...rest}>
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
    <label className={cx("checkbox", disabled && "is-disabled")}>
      <input
        type="checkbox"
        name={name}
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.currentTarget.checked)}
      />
      <span className="checkbox-box" aria-hidden="true">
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
      className={cx("switch", checked && "is-on")}
      onClick={() => onChange(!checked)}
      disabled={disabled}
    >
      <span className="switch-knob" />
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
    <div ref={listRef} className={cx("tabs", className)} role="tablist" aria-label={label} onKeyDown={handleKeyDown}>
      {items.map((item) => (
        <button
          key={item.id}
          type="button"
          role="tab"
          data-tab-id={item.id}
          aria-selected={item.id === value}
          tabIndex={item.id === focusId ? 0 : -1}
          className={cx("tab", item.id === value && "is-active")}
          onClick={() => onChange(item.id)}
          disabled={item.disabled}
        >
          {item.label}
          {item.count !== undefined ? <span className="tab-count">{item.count}</span> : null}
        </button>
      ))}
    </div>
  );
}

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
    <span className={cx("pill", `pill-${tone}`, className)} title={title}>
      {icon ? <Icon name={icon} size={12} /> : null}
      <span>{children}</span>
    </span>
  );
}

export function StateDot({ tone = "neutral", title }: { tone?: Tone; title?: string }) {
  return <span className={cx("state-dot", `state-dot-${tone}`)} title={title} aria-hidden={title ? undefined : true} />;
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
    <section className={cx("panel", className)}>
      {title || actions ? (
        <header className="panel-head">
          <div className="panel-title">
            {title ? <h2>{title}</h2> : null}
            {subtitle ? <p>{subtitle}</p> : null}
          </div>
          {actions ? <div className="panel-actions">{actions}</div> : null}
        </header>
      ) : null}
      <div className={cx("panel-body", flush && "is-flush", bodyClassName)}>{children}</div>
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
    <header className="page-head">
      <div>
        <h1>{title}</h1>
        {description ? <p className="page-desc">{description}</p> : null}
        {meta ? <div className="page-meta">{meta}</div> : null}
      </div>
      {actions ? <div className="page-actions">{actions}</div> : null}
    </header>
  );
}

export function TableWrap({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cx("table-wrap", className)}>{children}</div>;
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
    <div className="pagination">
      <span className="pagination-text">
        {total === 0 ? "0 条" : `${start}–${end} / 共 ${total} 条`}
      </span>
      <div className="pagination-actions">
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
    <div className="skeleton-table" aria-label="正在加载" role="status">
      {Array.from({ length: rows }, (_, row) => (
        <div className="skeleton-row" key={row} style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}>
          {Array.from({ length: columns }, (_, column) => (
            <span className="skeleton" key={column} style={{ width: `${50 + ((row + column) % 4) * 12}%` }} />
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
    <div className="empty">
      <Icon name={icon} size={22} className="empty-icon" />
      <h3>{title}</h3>
      {description ? <p>{description}</p> : null}
      {action ? <div className="empty-action">{action}</div> : null}
    </div>
  );
}

export function Notice({
  tone = "info",
  title,
  children,
  actions,
  icon,
}: {
  tone?: Tone;
  title?: ReactNode;
  children?: ReactNode;
  actions?: ReactNode;
  icon?: IconName;
}) {
  return (
    <div className={cx("notice", `notice-${tone}`)} role={tone === "danger" || tone === "warning" ? "alert" : "status"}>
      <Icon name={icon ?? toneIcon[tone]} size={16} className="notice-icon" />
      <div className="notice-body">
        {title ? <strong>{title}</strong> : null}
        {children ? <div>{children}</div> : null}
        {actions ? <div className="notice-actions">{actions}</div> : null}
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
}: {
  error: unknown;
  onRetry?: () => void;
  retryLabel?: string;
  children?: ReactNode;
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
      {hint ? <div className="notice-hint">{hint}</div> : null}
      {context.length > 0 ? (
        <ul className="notice-context">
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
      dialog.querySelector<HTMLElement>(".dialog-body :is(input, select, textarea):not(:disabled)") ??
      dialog.querySelector<HTMLElement>(".dialog-foot .btn-primary:not(:disabled)");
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
      className="dialog"
      aria-labelledby={titleId}
      aria-describedby={description ? descriptionId : undefined}
      style={{ width }}
      onClick={(event) => {
        if (dismissible && event.target === ref.current) onClose();
      }}
    >
      <div className="dialog-head">
        <div>
          <h2 id={titleId}>{title}</h2>
          {description ? <p id={descriptionId}>{description}</p> : null}
        </div>
        {dismissible ? <IconButton icon="close" label="关闭" onClick={onClose} /> : null}
      </div>
      {children ? <div className="dialog-body">{children}</div> : null}
      {footer ? <footer className="dialog-foot">{footer}</footer> : null}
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
      {children ? <div className="confirm-body">{children}</div> : null}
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
      <div className="toast-stack" aria-live="polite">
        {toasts.map((toast) => (
          <div key={toast.id} className={cx("toast", `toast-${toast.tone ?? "neutral"}`)} role="status">
            <Icon name={toneIcon[toast.tone ?? "neutral"]} size={16} className="toast-icon" />
            <div className="toast-body">
              <strong>{toast.title}</strong>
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
  if (!value) return <span className="muted">—</span>;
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
    <span className="id-text">
      <code title={value}>{shortId(value, length)}</code>
      <IconButton
        icon={copied ? "check" : "copy"}
        label={copied ? "已复制" : `复制${label}`}
        size={12}
        onClick={copy}
      />
    </span>
  );
}

export function Kv({ items }: { items: Array<[ReactNode, ReactNode]> }) {
  return (
    <dl className="kv">
      {items.map(([label, value], index) => (
        <div className="kv-row" key={index}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function CountBadge({ value }: { value: number | string }) {
  return <span className="count-badge">{value}</span>;
}
