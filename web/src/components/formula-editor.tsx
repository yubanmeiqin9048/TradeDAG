/**
 * 公式编辑器：透明 textarea 叠在着色层上，保留原生选择、输入法与撤销。
 * 提供行号、补全（输入标识符自动弹出，Ctrl+空格列出全部）、函数签名提示、前端诊断波浪线，
 * 以及服务端错误的行列定位。着色层与输入层必须共用同一套字体、字号、行高与内边距。
 */
import {
  useEffect,
  useId,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type KeyboardEvent,
  type ReactNode,
  type Ref,
} from "react";

import { Popover, PopoverAnchor, PopoverContent } from "@/components/ui/popover";
import {
  analyzeFormula,
  completionContext,
  completionsFor,
  lineColumnAt,
  offsetAt,
  signatureAt,
  type Completion,
  type CompletionKind,
  type Token,
  type TokenKind,
} from "@/lib/formula-language";
import { cn } from "@/lib/utils";

/** 服务端返回的公式文本问题；line、column 为一基行列，缺失时不定位。 */
export interface FormulaProblem {
  message: string;
  line?: number | null;
  column?: number | null;
}

export interface FormulaEditorHandle {
  /** 在当前光标（或选区）处插入片段并聚焦编辑器；caretDelta 可将光标回移（如 -1 进入函数括号内）。 */
  insertSnippet: (snippet: string, caretDelta?: number) => void;
  focus: () => void;
}

// 行高与 leading-5 一致；高度按行数伸缩，超过上限后在框内滚动。
const LINE_HEIGHT = 20;
const PADDING_Y = 16;
const MIN_ROWS = 3;
const MAX_ROWS = 16;
const WORD_CHAR = /[\p{L}\p{N}_]/u;

const LAYER = "absolute inset-0 m-0 whitespace-pre px-3 py-2 font-mono text-xs leading-5 tracking-normal [tab-size:4]";

const COLOR: Record<TokenKind, string> = {
  space: "",
  comment: "text-faint italic",
  string: "text-syntax-string",
  number: "text-syntax-number",
  function: "text-syntax-function",
  field: "text-syntax-field",
  keyword: "text-syntax-keyword font-semibold",
  parameter: "text-syntax-parameter",
  output: "text-syntax-output font-semibold",
  variable: "text-syntax-variable",
  operator: "text-body",
  punctuation: "text-faint",
  unknown: "text-foreground",
};

const WAVY = "underline decoration-wavy decoration-warn underline-offset-[3px]";
const ERROR = "rounded-[2px] bg-destructive/15 underline decoration-wavy decoration-destructive underline-offset-[3px]";

const BADGE: Record<CompletionKind, [text: string, color: string]> = {
  function: ["函", "text-syntax-function"],
  field: ["字", "text-syntax-field"],
  keyword: ["关", "text-syntax-keyword"],
  parameter: ["参", "text-syntax-parameter"],
  output: ["出", "text-syntax-output"],
  variable: ["变", "text-syntax-variable"],
};

interface Marker {
  pos: number;
  node: (key: string) => ReactNode;
}

/** 按记号着色，并在指定偏移处插入零宽标记（补全锚点、无记号处的错误光标）。 */
function renderTokens(tokens: Token[], markers: Marker[], decorate: (token: Token) => string | undefined): ReactNode[] {
  const sorted = [...markers].sort((a, b) => a.pos - b.pos);
  const nodes: ReactNode[] = [];
  let next = 0;
  let key = 0;
  for (const token of tokens) {
    const className = token.kind === "space" ? undefined : cn(COLOR[token.kind], decorate(token));
    let cursor = token.start;
    for (; next < sorted.length && sorted[next]!.pos < token.end; next += 1) {
      const pos = Math.max(sorted[next]!.pos, cursor);
      if (pos > cursor) {
        nodes.push(
          <span key={key++} className={className}>
            {token.text.slice(cursor - token.start, pos - token.start)}
          </span>,
        );
        cursor = pos;
      }
      nodes.push(sorted[next]!.node(`m${next}`));
    }
    if (cursor < token.end) {
      nodes.push(
        <span key={key++} className={className}>
          {token.text.slice(cursor - token.start)}
        </span>,
      );
    }
  }
  for (; next < sorted.length; next += 1) nodes.push(sorted[next]!.node(`m${next}`));
  // 末尾换行在 pre 中不占行高，补一个空格让着色层与 textarea 的滚动高度对齐。
  nodes.push(<span key="tail"> </span>);
  return nodes;
}

/**
 * 受控公式编辑器；参数与输出由文本推导，不需要调用方传入。
 *
 * :param problem: 最近一次校验或保存返回的文本问题；每个新对象定位一次光标，文本改动后标记自动消失
 */
export function FormulaEditor({
  value,
  onChange,
  readOnly,
  placeholder,
  problem,
  ariaLabel = "公式文本",
  editorRef,
}: {
  value: string;
  onChange: (value: string) => void;
  readOnly?: boolean;
  placeholder?: string;
  problem?: FormulaProblem | null;
  ariaLabel?: string;
  editorRef?: Ref<FormulaEditorHandle>;
}) {
  const areaRef = useRef<HTMLTextAreaElement>(null);
  const preRef = useRef<HTMLPreElement>(null);
  const gutterRef = useRef<HTMLDivElement>(null);
  const anchorRef = useRef<HTMLSpanElement>(null);
  const pendingCaret = useRef<number | null>(null);
  const suppressOpen = useRef(false);
  const id = useId();
  const listId = `${id}-list`;
  const statusId = `${id}-status`;

  const [caret, setCaret] = useState(0);
  const [focused, setFocused] = useState(false);
  const [popup, setPopup] = useState<{ forced: boolean } | null>(null);
  const [active, setActive] = useState(0);
  const [scroll, setScroll] = useState({ top: 0, left: 0 });
  const [popupPos, setPopupPos] = useState<{ top: number; left: number } | null>(null);
  const [anchor, setAnchor] = useState<{ problem: FormulaProblem; text: string } | null>(null);

  const analysis = useMemo(() => analyzeFormula(value), [value]);
  const { diagnostics } = analysis;
  const context = popup && !readOnly ? completionContext(analysis, value, caret) : null;
  const items: Completion[] = context && popup ? completionsFor(analysis, context, popup.forced) : [];
  const showing = focused && items.length > 0;
  const activeIndex = Math.min(active, Math.max(items.length - 1, 0));
  const activeItem = showing ? items[activeIndex] : undefined;
  const signature = focused ? signatureAt(analysis, caret) : null;
  const position = lineColumnAt(value, caret);
  const lineCount = value.split("\n").length;
  const warnLines = useMemo(
    () => new Set(analysis.diagnostics.map((d) => lineColumnAt(value, d.start).line)),
    [analysis, value],
  );

  // 只在文本仍是出错时的原文时标记，避免编辑后错位。
  const marked = problem?.line && anchor?.problem === problem && anchor.text === value ? problem : null;
  const errorOffset = marked?.line ? offsetAt(value, marked.line, marked.column ?? 1) : null;
  const errorToken =
    errorOffset === null
      ? undefined
      : analysis.tokens.find((t) => t.kind !== "space" && t.kind !== "comment" && t.start <= errorOffset && errorOffset < t.end);
  const here = focused ? diagnostics.find((d) => d.start <= caret && caret <= d.end) : undefined;
  const first = diagnostics[0];

  const markers: Marker[] = [];
  if (showing && context) {
    markers.push({ pos: context.from, node: (key) => <span key={key} ref={anchorRef} className="inline-block w-0" /> });
  }
  if (errorOffset !== null && !errorToken) {
    markers.push({
      pos: errorOffset,
      node: (key) => <span key={key} className="-mr-0.5 inline-block h-5 w-0.5 bg-destructive align-top" />,
    });
  }
  const decorate = (token: Token) =>
    token === errorToken ? ERROR : diagnostics.some((d) => d.start < token.end && token.start < d.end) ? WAVY : undefined;

  const syncScroll = () => {
    const el = areaRef.current;
    if (!el) return;
    if (preRef.current) {
      preRef.current.scrollTop = el.scrollTop;
      preRef.current.scrollLeft = el.scrollLeft;
    }
    if (gutterRef.current) gutterRef.current.style.transform = `translateY(${-el.scrollTop}px)`;
    setScroll((prev) => (prev.top === el.scrollTop && prev.left === el.scrollLeft ? prev : { top: el.scrollTop, left: el.scrollLeft }));
  };

  useLayoutEffect(() => {
    const el = areaRef.current;
    if (el && pendingCaret.current !== null) {
      el.setSelectionRange(pendingCaret.current, pendingCaret.current);
      pendingCaret.current = null;
    }
    syncScroll();
  }, [value]);

  // 补全框放在替换起点的下一行，位置取自着色层中的锚点。
  useLayoutEffect(() => {
    const mark = anchorRef.current;
    const el = areaRef.current;
    if (!showing || !mark || !el) return;
    const next = { top: mark.offsetTop - el.scrollTop + LINE_HEIGHT, left: Math.max(mark.offsetLeft - el.scrollLeft - 6, 0) };
    setPopupPos((prev) => (prev && prev.top === next.top && prev.left === next.left ? prev : next));
  }, [showing, value, caret, scroll]);

  useEffect(() => {
    if (showing) document.getElementById(`${listId}-${activeIndex}`)?.scrollIntoView?.({ block: "nearest" });
  }, [showing, activeIndex, listId]);

  // 每个新问题对象只定位一次；读取 textarea 当前值，不随后续输入重复抢占光标。
  useEffect(() => {
    if (!problem?.line) {
      setAnchor(null);
      return;
    }
    const el = areaRef.current;
    const text = el?.value ?? value;
    setAnchor({ problem, text });
    if (!el) return;
    const offset = offsetAt(text, problem.line, problem.column ?? 1);
    el.focus();
    el.setSelectionRange(offset, offset);
    setCaret(offset);
    setPopup(null);
    el.scrollTop = Math.max(0, (problem.line - 1) * LINE_HEIGHT - el.clientHeight / 2);
    syncScroll();
  }, [problem]);

  const readCaret = () => setCaret(areaRef.current?.selectionStart ?? 0);

  useImperativeHandle(
    editorRef,
    () => ({
      focus: () => areaRef.current?.focus(),
      insertSnippet: (snippet: string, caretDelta = 0) => {
        if (readOnly) return;
        const el = areaRef.current;
        const start = el ? el.selectionStart : value.length;
        const end = el ? el.selectionEnd : value.length;
        const next = value.slice(0, start) + snippet + value.slice(end);
        const target = Math.max(0, Math.min(next.length, start + snippet.length + caretDelta));
        setPopup(null);
        pendingCaret.current = target;
        setCaret(target);
        onChange(next);
        requestAnimationFrame(() => {
          el?.focus();
          el?.setSelectionRange(target, target);
        });
      },
    }),
    [onChange, readOnly, value],
  );

  const handleChange = (event: ChangeEvent<HTMLTextAreaElement>) => {
    const el = event.currentTarget;
    const next = el.value;
    const pos = el.selectionStart;
    setCaret(pos);
    setActive(0);
    if (!suppressOpen.current) {
      // 输入单词字符时弹出；删除时保持现状；输入其他字符时关闭。
      const typedWord = next.length > value.length && WORD_CHAR.test(next[pos - 1] ?? "");
      if (typedWord) setPopup((prev) => prev ?? { forced: false });
      else if (next.length >= value.length) setPopup(null);
    }
    onChange(next);
  };

  const accept = (item: Completion) => {
    const el = areaRef.current;
    if (!el || !context) return;
    const end = caret;
    // 光标后已有左括号时只补函数名，并把光标移入括号。
    const reuseParen = item.kind === "function" && value[end] === "(";
    const insert = reuseParen ? item.label : item.insert;
    const target = context.from + insert.length + (reuseParen ? 1 : item.caretOffset);
    setPopup(null);
    el.focus();
    el.setSelectionRange(context.from, end);
    // 优先走浏览器原生插入以保留撤销栈；不支持时退回受控替换。
    let native = false;
    suppressOpen.current = true;
    try {
      native = typeof document.execCommand === "function" && document.execCommand("insertText", false, insert);
    } catch {
      native = false;
    } finally {
      suppressOpen.current = false;
    }
    if (native) el.setSelectionRange(target, target);
    else {
      pendingCaret.current = target;
      onChange(value.slice(0, context.from) + insert + value.slice(end));
    }
    setCaret(target);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.nativeEvent.isComposing || readOnly) return;
    if ((event.ctrlKey || event.metaKey) && (event.key === " " || event.code === "Space")) {
      event.preventDefault();
      readCaret();
      setActive(0);
      setPopup({ forced: true });
      return;
    }
    if (!showing) return;
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        setActive((activeIndex + 1) % items.length);
        break;
      case "ArrowUp":
        event.preventDefault();
        setActive((activeIndex - 1 + items.length) % items.length);
        break;
      case "Enter":
      case "Tab": {
        const item = items[activeIndex];
        if (!item) return;
        event.preventDefault();
        accept(item);
        break;
      }
      case "Escape":
        event.preventDefault();
        event.stopPropagation();
        setPopup(null);
        break;
      case "ArrowLeft":
      case "ArrowRight":
      case "Home":
      case "End":
      case "PageUp":
      case "PageDown":
        setPopup(null);
        break;
    }
  };

  const height = Math.min(Math.max(lineCount, MIN_ROWS), MAX_ROWS) * LINE_HEIGHT + PADDING_Y;

  return (
    <div
      className={cn(
        "mt-1 grid grid-cols-[auto_minmax(0,1fr)] rounded-md border border-input bg-inset focus-within:border-primary",
        marked && "border-destructive focus-within:border-destructive",
      )}
    >
      <div
        aria-hidden
        className="min-w-9 select-none overflow-hidden rounded-tl-md border-r border-border-soft bg-overlay/[.03] py-2 pr-2 pl-1.5 text-right font-mono text-xs leading-5 text-faint"
      >
        <div ref={gutterRef}>
          {Array.from({ length: lineCount }, (_, index) => (
            <div
              key={index}
              className={cn(
                "h-5 tabular-nums",
                warnLines.has(index + 1) && "text-warn-fg",
                marked?.line === index + 1 && "font-bold text-fail-fg",
              )}
            >
              {index + 1}
            </div>
          ))}
        </div>
      </div>
      <div className="relative min-w-0" style={{ height }}>
        <pre ref={preRef} aria-hidden className={cn(LAYER, "pointer-events-none overflow-hidden text-foreground")}>
          {renderTokens(analysis.tokens, markers, decorate)}
        </pre>
        <textarea
          ref={areaRef}
          className={cn(
            LAYER,
            "size-full resize-none overflow-auto bg-transparent text-transparent caret-foreground outline-none",
            "selection:bg-primary/30 placeholder:text-faint",
          )}
          value={value}
          readOnly={readOnly}
          placeholder={placeholder}
          wrap="off"
          spellCheck={false}
          autoCapitalize="off"
          autoComplete="off"
          autoCorrect="off"
          aria-label={ariaLabel}
          aria-autocomplete="list"
          aria-controls={showing ? listId : undefined}
          aria-activedescendant={showing ? `${listId}-${activeIndex}` : undefined}
          aria-invalid={marked ? true : undefined}
          aria-describedby={statusId}
          onChange={handleChange}
          onKeyDown={handleKeyDown}
          onKeyUp={readCaret}
          onSelect={readCaret}
          onClick={() => {
            readCaret();
            setPopup(null);
          }}
          onScroll={syncScroll}
          onFocus={() => setFocused(true)}
          onBlur={() => {
            setFocused(false);
            setPopup(null);
          }}
        />
        <Popover open={showing && !!popupPos} modal={false}>
          {popupPos && (
            <PopoverAnchor asChild>
              <span
                aria-hidden
                className="pointer-events-none absolute size-0"
                style={{ top: popupPos.top, left: popupPos.left }}
              />
            </PopoverAnchor>
          )}
          <PopoverContent
            side="bottom"
            align="start"
            sideOffset={0}
            onOpenAutoFocus={(event) => event.preventDefault()}
            onCloseAutoFocus={(event) => event.preventDefault()}
            onInteractOutside={(event) => {
              if (event.target === areaRef.current) event.preventDefault();
            }}
            className="w-72 border-input text-xs"
          >
            <ul id={listId} role="listbox" aria-label="补全候选" className="m-0 max-h-56 list-none overflow-y-auto p-1">
              {items.map((item, index) => (
                <li
                  key={`${item.kind}:${item.label}`}
                  id={`${listId}-${index}`}
                  role="option"
                  aria-selected={index === activeIndex}
                  className={cn("flex cursor-pointer items-center gap-2 rounded-sm px-1.5 py-1", index === activeIndex && "bg-primary/15")}
                  onMouseDown={(event) => {
                    // 保持 textarea 焦点，避免 blur 先关闭弹层。
                    event.preventDefault();
                    accept(item);
                  }}
                  onMouseEnter={() => setActive(index)}
                >
                  <span
                    aria-hidden
                    className={cn("inline-grid size-[18px] flex-none place-items-center rounded-sm bg-overlay/[.06] text-2xs font-bold", BADGE[item.kind][1])}
                  >
                    {BADGE[item.kind][0]}
                  </span>
                  <span className="truncate font-mono text-foreground">{item.label}</span>
                </li>
              ))}
            </ul>
            {activeItem && <div className="border-t border-border-soft px-2.5 py-1.5 text-2xs text-faint">{activeItem.detail}</div>}
          </PopoverContent>
        </Popover>
      </div>
      <div
        id={statusId}
        className="col-span-2 flex min-h-6 items-center justify-between gap-3 rounded-b-md border-t border-border-soft bg-overlay/[.03] px-3 py-0.5 text-2xs text-faint"
      >
        {marked ? (
          <span role="status" className="truncate font-medium text-fail-fg">
            第 {marked.line} 行第 {marked.column ?? 1} 列 · {marked.message}
          </span>
        ) : here ? (
          <span className="truncate text-warn-fg">{here.message}</span>
        ) : signature ? (
          <span className="truncate font-mono text-body">
            <span className="font-semibold text-syntax-function">{signature.spec.name}</span>(
            {signature.spec.params.map((param, index) => (
              <span key={index}>
                {index > 0 && ","}
                <span className={cn(index === signature.argument && "font-bold text-info underline underline-offset-2")}>{param}</span>
              </span>
            ))}
            )<span className="ml-2 font-sans text-faint">{signature.spec.summary}</span>
            {signature.argument >= signature.spec.params.length && (
              <span className="ml-2 font-sans text-warn-fg">参数超过 {signature.spec.params.length} 个</span>
            )}
          </span>
        ) : first ? (
          <span className="truncate text-warn-fg">
            第 {lineColumnAt(value, first.start).line} 行 · {first.message}
            {diagnostics.length > 1 && ` 等 ${diagnostics.length} 处`}（提示，以服务端校验为准）
          </span>
        ) : (
          <span>{readOnly ? "只读" : "Ctrl+空格 补全 · Enter/Tab 接受 · Esc 关闭"}</span>
        )}
        <span className="flex-none font-mono tabular-nums">
          行 {position.line}，列 {position.column}
        </span>
      </div>
    </div>
  );
}
