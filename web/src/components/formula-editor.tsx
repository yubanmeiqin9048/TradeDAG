/**
 * 公式编辑器：透明 textarea 叠在着色层上，保留原生输入、撤销与输入法；
 * 输入标识符自动弹出补全，Ctrl+空格列出全部，↑↓ 选择，Enter/Tab 确认，Esc 关闭。
 */
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";

import { completions, tokenize, type Completion, type TokenKind } from "@/lib/formula-language";
import { cn } from "@/lib/utils";

const COLOR: Record<TokenKind, string> = {
  plain: "",
  comment: "text-faint italic",
  string: "text-lime-300",
  number: "text-orange-300",
  function: "text-syntax-function",
  field: "text-syntax-field",
  keyword: "text-violet-400",
  parameter: "text-syntax-parameter",
  declare: "font-semibold",
};

const LAYER = "m-0 whitespace-pre px-3 py-2 font-mono text-xs leading-relaxed text-foreground";
/** 输入框随内容增高：最少三行，最多与原先固定高度相当（10rem），超出后在框内滚动。 */
const MIN_HEIGHT = 75;
const MAX_HEIGHT = 160;

interface Popup {
  from: number;
  items: Completion[];
  index: number;
}

export function FormulaEditor({
  value,
  onChange,
  parameters,
  readOnly,
  placeholder,
}: {
  value: string;
  onChange: (value: string) => void;
  parameters: string[];
  readOnly?: boolean;
  placeholder?: string;
}) {
  const area = useRef<HTMLTextAreaElement>(null);
  const layer = useRef<HTMLPreElement>(null);
  const caret = useRef<HTMLSpanElement>(null);
  const [popup, setPopup] = useState<Popup | null>(null);
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);

  const open = (text: string, at: number, all = false) => {
    const hit = readOnly ? null : completions(text, at, parameters, all);
    setPopup(hit?.items.length ? { ...hit, index: 0 } : null);
  };

  const grow = () => {
    const a = area.current;
    if (!a) return;
    a.style.height = "auto";
    a.style.height = `${Math.min(Math.max(a.scrollHeight, MIN_HEIGHT), MAX_HEIGHT)}px`;
  };

  // 内容变化后重算高度；wrap=off 不自动换行，行数只取决于换行符。
  useLayoutEffect(grow, [value]);

  const sync = () => {
    if (area.current && layer.current) {
      layer.current.scrollTop = area.current.scrollTop;
      layer.current.scrollLeft = area.current.scrollLeft;
    }
  };

  // 补全框放在替换起点下一行，位置取自着色层中的锚点。
  useLayoutEffect(() => {
    sync();
    const a = area.current;
    const c = caret.current;
    setPos(popup && a && c ? { top: c.offsetTop - a.scrollTop + c.offsetHeight, left: c.offsetLeft - a.scrollLeft } : null);
  }, [popup, value]);

  const accept = (item: Completion) => {
    const a = area.current;
    if (!a || !popup) return;
    a.focus();
    a.setSelectionRange(popup.from, a.selectionEnd);
    // insertText 保留原生撤销栈；不支持时直接替换。
    if (!document.execCommand?.("insertText", false, item.insert)) {
      const at = popup.from + item.insert.length;
      onChange(value.slice(0, popup.from) + item.insert + value.slice(a.selectionEnd));
      requestAnimationFrame(() => a.setSelectionRange(at, at));
    }
    setPopup(null);
  };

  const spans: ReactNode[] = [];
  const anchor = popup?.from ?? -1;
  const mark = <span key="caret" ref={caret}>{"​"}</span>;
  for (const t of tokenize(value, parameters)) {
    const cls = COLOR[t.kind];
    if (anchor >= t.start && anchor < t.end) {
      const cut = anchor - t.start;
      spans.push(<span key={t.start} className={cls}>{t.text.slice(0, cut)}{mark}{t.text.slice(cut)}</span>);
    } else spans.push(<span key={t.start} className={cls}>{t.text}</span>);
  }
  if (anchor >= value.length) spans.push(mark);

  return (
    <div className="relative mt-1 rounded-md border border-input bg-inset focus-within:border-primary">
      <pre ref={layer} aria-hidden className={cn(LAYER, "pointer-events-none absolute inset-0 overflow-hidden")}>
        {spans}
        {"\n"}
      </pre>
      <textarea
        ref={area}
        aria-label="公式文本"
        aria-autocomplete="list"
        spellCheck={false}
        autoComplete="off"
        wrap="off"
        readOnly={readOnly}
        value={value}
        placeholder={placeholder}
        onChange={(e) => {
          onChange(e.target.value);
          open(e.target.value, e.target.selectionStart);
        }}
        onScroll={sync}
        onBlur={() => setPopup(null)}
        onKeyDown={(e) => {
          if (e.ctrlKey && e.key === " ") {
            e.preventDefault();
            return open(value, e.currentTarget.selectionStart, true);
          }
          if (!popup) return;
          const n = popup.items.length;
          if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            setPopup({ ...popup, index: (popup.index + (e.key === "ArrowDown" ? 1 : n - 1)) % n });
          } else if (e.key === "Enter" || e.key === "Tab") {
            e.preventDefault();
            accept(popup.items[popup.index]!);
          } else if (e.key === "Escape") setPopup(null);
        }}
        className={cn(
          LAYER,
          "relative block w-full overflow-auto bg-transparent text-transparent caret-foreground selection:bg-primary/30 placeholder:text-faint focus-visible:outline-none",
        )}
      />
      {popup && pos && (
        <ul
          role="listbox"
          style={{ top: pos.top + 8, left: pos.left + 12 }}
          className="absolute z-20 max-h-56 w-64 overflow-auto rounded-md border border-input bg-popover py-1 text-xs shadow-lg"
        >
          {popup.items.map((item, i) => (
            <li
              key={item.label}
              role="option"
              aria-selected={i === popup.index}
              onMouseDown={(e) => (e.preventDefault(), accept(item))}
              className={cn("flex cursor-pointer items-baseline gap-2 px-2 py-1", i === popup.index && "bg-primary/15")}
            >
              <span className="flex-none font-mono text-foreground">{item.label}</span>
              <span className="truncate text-2xs text-faint">{item.detail}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
