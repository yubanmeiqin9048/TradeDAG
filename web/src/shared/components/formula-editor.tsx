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
  type CompositionEvent,
  type KeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type ReactNode,
  type Ref,
} from "react";

import { Popover, PopoverContent } from "@/shared/ui/popover";
import { useFieldCatalog } from "@/shared/lib/field-catalog";
import {
  completionContext,
  completionsFor,
  lineColumnAt,
  offsetAt,
  signatureAt,
  tokenizeFormula,
  type Completion,
  type CompletionKind,
  type ExternalFieldSpec,
  type Token,
  type TokenKind,
  type TokenizeFormulaOptions,
} from "@/shared/lib/formula-language";
import { cn } from "@/shared/lib/utils";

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

const LINE_HEIGHT = 20;
const PADDING_Y = 16;
const COMPACT_PADDING_Y = 12;
const MIN_VISIBLE_LINES = 3;
const MAX_VISIBLE_LINES = 16;
const COMPACT_MIN_VISIBLE_LINES = 2;
const COMPACT_MAX_VISIBLE_LINES = 6;
const WORD_CHAR = /[\p{L}\p{N}_]/u;

const LAYER_TEXT =
  "m-0 whitespace-pre font-mono text-xs leading-5 tracking-normal [tab-size:4] [font-variant-ligatures:none]";
const LAYER_FULL_PADDING = "px-3 py-2";
const LAYER_COMPACT_PADDING = "px-2.5 py-1.5";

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

function editorHeightForLines(
  lineCount: number,
  minLines: number,
  maxLines: number,
  paddingY: number,
): number {
  if (lineCount > maxLines) {
    return maxLines * LINE_HEIGHT + paddingY / 2;
  }
  return Math.max(lineCount, minLines) * LINE_HEIGHT + paddingY;
}

function completionPopupPosition(marker: HTMLElement, editor: HTMLTextAreaElement) {
  return {
    top: marker.offsetTop - editor.scrollTop + LINE_HEIGHT,
    left: Math.max(marker.offsetLeft - editor.scrollLeft - 6, 0),
  };
}

function problemLineScrollTop(editor: HTMLTextAreaElement, line: number): number {
  return Math.max(0, (line - 1) * LINE_HEIGHT - editor.clientHeight / 2);
}

function completionTriggerForEdit(
  previousText: string,
  nextText: string,
  caret: number,
  inputType?: string,
): "open" | "close" | "preserve" {
  const isDeletion = inputType ? inputType.startsWith("delete") : nextText.length < previousText.length;
  if (isDeletion) return "preserve";
  return WORD_CHAR.test(nextText[caret - 1] ?? "") ? "open" : "close";
}

function completionInsertion(item: Completion, value: string, caret: number, from: number) {
  const reuseExistingCallParen = item.kind === "function" && value[caret] === "(";
  const insert = reuseExistingCallParen ? item.label : item.insert;
  const target = from + insert.length + (reuseExistingCallParen ? 1 : item.caretOffset);
  return { insert, target };
}

function currentProblemForText(
  problem: FormulaProblem | null | undefined,
  located: { problem: FormulaProblem; text: string } | null,
  text: string,
): FormulaProblem | null {
  if (!problem?.line || located?.problem !== problem || located.text !== text) return null;
  return problem;
}

/**
 * 受控公式编辑器；参数与输出由文本推导，不需要调用方传入。
 * 支持 `mode="expression"` + `externalFields` + `compact` 以在工作流侧栏内联表达式中复用。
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
  mode = "formula",
  externalFields,
  compact = false,
  minLines,
  maxLines,
  className,
}: {
  value: string;
  onChange: (value: string) => void;
  readOnly?: boolean;
  placeholder?: string;
  problem?: FormulaProblem | null;
  ariaLabel?: string;
  editorRef?: Ref<FormulaEditorHandle>;
  mode?: "formula" | "expression";
  externalFields?: readonly ExternalFieldSpec[];
  compact?: boolean;
  minLines?: number;
  maxLines?: number;
  className?: string;
}) {
  const areaRef = useRef<HTMLTextAreaElement>(null);
  const backdropRef = useRef<HTMLDivElement>(null);
  const preRef = useRef<HTMLPreElement>(null);
  const gutterClipRef = useRef<HTMLDivElement>(null);
  const gutterRef = useRef<HTMLDivElement>(null);
  const completionAnchorRef = useRef<HTMLSpanElement>(null);
  const completionPopupAnchorRef = useRef<HTMLSpanElement>(null);
  const pendingCaret = useRef<number | null>(null);
  const suppressOpen = useRef(false);
  const composingRef = useRef(false);
  const compositionEndedRef = useRef(false);
  const hasInteracted = useRef(false);
  const id = useId();
  const listId = `${id}-list`;
  const statusId = `${id}-status`;

  const [caret, setCaret] = useState(0);
  const [focused, setFocused] = useState(false);
  const [completionPopup, setCompletionPopup] = useState<{ forced: boolean } | null>(null);
  const [active, setActive] = useState(0);
  const [completionPopupPos, setCompletionPopupPos] = useState<{ top: number; left: number } | null>(null);
  const [problemAnchor, setProblemAnchor] = useState<{ problem: FormulaProblem; text: string } | null>(null);

  const catalog = useFieldCatalog();
  const lexOptions = useMemo<TokenizeFormulaOptions>(
    () => ({ mode, externalFields }),
    [mode, externalFields],
  );
  const lex = useMemo(() => tokenizeFormula(value, lexOptions), [value, lexOptions, catalog]);
  const context = completionPopup && !readOnly ? completionContext(lex, value, caret) : null;
  const items: Completion[] =
    context && completionPopup ? completionsFor(lex, context, completionPopup.forced, 60, lexOptions) : [];
  const showing = focused && items.length > 0;
  const activeIndex = Math.min(active, Math.max(items.length - 1, 0));
  const activeItem = showing ? items[activeIndex] : undefined;
  const signature = focused ? signatureAt(lex, caret) : null;
  const position = lineColumnAt(value, caret);
  const lineCount = value.split("\n").length;

  const activeProblem = currentProblemForText(problem, problemAnchor, value);
  const errorOffset = activeProblem?.line ? offsetAt(value, activeProblem.line, activeProblem.column ?? 1) : null;
  const errorToken =
    errorOffset === null
      ? undefined
      : lex.tokens.find((t) => t.kind !== "space" && t.kind !== "comment" && t.start <= errorOffset && errorOffset < t.end);

  const markers: Marker[] = [];
  if (showing && context) {
    markers.push({ pos: context.from, node: (key) => <span key={key} ref={completionAnchorRef} className="inline-block w-0" /> });
  }
  if (errorOffset !== null && !errorToken) {
    markers.push({
      pos: errorOffset,
      node: (key) => <span key={key} className="-mr-0.5 inline-block h-5 w-0.5 bg-destructive align-top" />,
    });
  }
  const decorate = (token: Token) => (token === errorToken ? ERROR : undefined);

  const effectiveMinLines = minLines ?? (compact ? COMPACT_MIN_VISIBLE_LINES : MIN_VISIBLE_LINES);
  const effectiveMaxLines = maxLines ?? (compact ? COMPACT_MAX_VISIBLE_LINES : MAX_VISIBLE_LINES);
  const layerPadding = compact ? LAYER_COMPACT_PADDING : LAYER_FULL_PADDING;
  const height = editorHeightForLines(
    lineCount,
    effectiveMinLines,
    effectiveMaxLines,
    compact ? COMPACT_PADDING_Y : PADDING_Y,
  );
  const showLineCol = !compact || lineCount > 1 || Boolean(activeProblem);

  const updateCompletionPopupPos = () => {
    const marker = completionAnchorRef.current;
    const el = areaRef.current;
    if (!marker || !el) return;
    const next = completionPopupPosition(marker, el);
    setCompletionPopupPos((prev) => (prev && prev.top === next.top && prev.left === next.left ? prev : next));
  };

  const syncScroll = () => {
    const el = areaRef.current;
    if (!el) return;
    const tx = el.scrollLeft ? -el.scrollLeft : 0;
    const ty = el.scrollTop ? -el.scrollTop : 0;
    const scrollbarRight = Math.max(0, el.offsetWidth - el.clientWidth);
    const scrollbarBottom = Math.max(0, el.offsetHeight - el.clientHeight);
    if (backdropRef.current) {
      backdropRef.current.style.right = `${scrollbarRight}px`;
      backdropRef.current.style.bottom = `${scrollbarBottom}px`;
    }
    if (preRef.current) preRef.current.style.transform = `translate3d(${tx}px, ${ty}px, 0)`;
    if (gutterClipRef.current) {
      gutterClipRef.current.style.height = scrollbarBottom > 0 ? `calc(100% - ${scrollbarBottom}px)` : "";
    }
    if (gutterRef.current) gutterRef.current.style.transform = `translateY(${ty}px)`;
    updateCompletionPopupPos();
  };

  useLayoutEffect(() => {
    const el = areaRef.current;
    if (el && pendingCaret.current !== null) {
      el.setSelectionRange(pendingCaret.current, pendingCaret.current);
      pendingCaret.current = null;
    }
    syncScroll();
  }, [value, height]);

  useEffect(() => {
    const el = areaRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => syncScroll());
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  useLayoutEffect(() => {
    if (showing) updateCompletionPopupPos();
  }, [showing, value, caret]);

  useEffect(() => {
    if (showing) document.getElementById(`${listId}-${activeIndex}`)?.scrollIntoView?.({ block: "nearest" });
  }, [showing, activeIndex, listId]);

  useEffect(() => {
    if (!problem?.line) {
      setProblemAnchor(null);
      return;
    }
    const el = areaRef.current;
    const currentEditorText = el?.value ?? value;
    setProblemAnchor({ problem, text: currentEditorText });
    if (!el) return;
    const offset = offsetAt(currentEditorText, problem.line, problem.column ?? 1);
    el.focus();
    el.setSelectionRange(offset, offset);
    setCaret(offset);
    setCompletionPopup(null);
    el.scrollTop = problemLineScrollTop(el, problem.line);
    syncScroll();
  }, [problem]);

  const readCaret = () => {
    hasInteracted.current = true;
    setCaret(areaRef.current?.selectionStart ?? 0);
  };

  useImperativeHandle(
    editorRef,
    () => ({
      focus: () => areaRef.current?.focus(),
      insertSnippet: (snippet: string, caretDelta = 0) => {
        if (readOnly) return;
        const el = areaRef.current;
        const rawStart = el ? el.selectionStart : value.length;
        const rawEnd = el ? el.selectionEnd : value.length;
        const appendAtEnd = !hasInteracted.current && rawStart === 0 && rawEnd === 0 && value.length > 0;
        const start = appendAtEnd ? value.length : rawStart;
        const end = appendAtEnd ? value.length : rawEnd;
        const sep = appendAtEnd && !/[\s(+\-*/=<>]$/.test(value) ? " " : "";
        const inserted = `${sep}${snippet}`;
        const next = value.slice(0, start) + inserted + value.slice(end);
        const target = Math.max(0, Math.min(next.length, start + inserted.length + caretDelta));
        hasInteracted.current = true;
        setCompletionPopup(null);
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
    const nativeEvent = event.nativeEvent as InputEvent;
    setCaret(pos);
    setActive(0);
    if (!suppressOpen.current) {
      if (composingRef.current || nativeEvent.isComposing) {
        setCompletionPopup(null);
      } else if (compositionEndedRef.current) {
        compositionEndedRef.current = false;
        if (WORD_CHAR.test(next[pos - 1] ?? "")) setCompletionPopup({ forced: false });
        else setCompletionPopup(null);
      } else {
        const trigger = completionTriggerForEdit(value, next, pos, nativeEvent.inputType);
        if (trigger === "open") setCompletionPopup((prev) => prev ?? { forced: false });
        else if (trigger === "close") setCompletionPopup(null);
      }
    }
    onChange(next);
  };

  const handleCompositionStart = () => {
    composingRef.current = true;
    compositionEndedRef.current = false;
    setCompletionPopup(null);
  };

  const handleCompositionEnd = (event: CompositionEvent<HTMLTextAreaElement>) => {
    const el = event.currentTarget;
    const pos = el.selectionStart;
    composingRef.current = false;
    compositionEndedRef.current = true;
    setCaret(pos);
    setActive(0);
    if (!readOnly && !suppressOpen.current) {
      if (WORD_CHAR.test(el.value[pos - 1] ?? "")) setCompletionPopup({ forced: false });
      else setCompletionPopup(null);
    }
  };

  const accept = (item: Completion) => {
    const el = areaRef.current;
    if (!el || !context) return;
    const end = caret;
    const { insert, target } = completionInsertion(item, value, end, context.from);
    setCompletionPopup(null);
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

  const acceptCompletionWithoutEditorBlur = (
    event: ReactMouseEvent<HTMLLIElement>,
    item: Completion,
  ) => {
    event.preventDefault();
    accept(item);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.nativeEvent.isComposing || readOnly) return;
    if ((event.ctrlKey || event.metaKey) && (event.key === " " || event.code === "Space")) {
      event.preventDefault();
      readCaret();
      setActive(0);
      setCompletionPopup({ forced: true });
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
        setCompletionPopup(null);
        break;
      case "ArrowLeft":
      case "ArrowRight":
      case "Home":
      case "End":
      case "PageUp":
      case "PageDown":
        setCompletionPopup(null);
        break;
    }
  };

  return (
    <div
      className={cn(
        "grid rounded-md border border-input bg-card shadow-control transition-[border-color,box-shadow] duration-150 focus-within:border-ring focus-within:ring-2 focus-within:ring-ring/15",
        compact ? "grid-cols-1" : "mt-1 grid-cols-[auto_minmax(0,1fr)] bg-inset shadow-none focus-within:border-primary focus-within:ring-0",
        activeProblem && "border-destructive focus-within:border-destructive",
        className,
      )}
    >
      {!compact && (
        <div
          aria-hidden
          style={{ height }}
          className="min-w-9 select-none overflow-hidden rounded-tl-md border-r border-border-soft bg-overlay/[.03] text-right font-mono text-xs leading-5 text-faint"
        >
          <div ref={gutterClipRef} className="h-full overflow-hidden py-2 pr-2 pl-1.5">
            <div ref={gutterRef} className="will-change-transform">
              {Array.from({ length: lineCount }, (_, index) => (
                <div
                  key={index}
                  className={cn(
                    "h-5 tabular-nums",
                    activeProblem?.line === index + 1 && "font-bold text-fail-fg",
                  )}
                >
                  {index + 1}
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
      <div className="relative min-w-0" style={{ height }}>
        <div ref={backdropRef} aria-hidden className="pointer-events-none absolute inset-0 overflow-hidden">
          <pre ref={preRef} className={cn(LAYER_TEXT, layerPadding, "min-w-full w-max text-foreground will-change-transform")}>
            {renderTokens(lex.tokens, markers, decorate)}
          </pre>
        </div>
        <textarea
          ref={areaRef}
          className={cn(
            LAYER_TEXT,
            layerPadding,
            "absolute inset-0 size-full resize-none overflow-auto bg-transparent text-transparent caret-foreground outline-none",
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
          aria-invalid={activeProblem ? true : undefined}
          aria-describedby={statusId}
          onChange={handleChange}
          onCompositionStart={handleCompositionStart}
          onCompositionEnd={handleCompositionEnd}
          onKeyDown={handleKeyDown}
          onKeyUp={readCaret}
          onSelect={readCaret}
          onClick={() => {
            readCaret();
            setCompletionPopup(null);
          }}
          onScroll={syncScroll}
          onFocus={() => {
            hasInteracted.current = true;
            setFocused(true);
          }}
          onBlur={() => {
            setFocused(false);
            setCompletionPopup(null);
          }}
        />
        <span
          ref={completionPopupAnchorRef}
          aria-hidden
          className="pointer-events-none absolute size-0"
          style={completionPopupPos ?? { top: 0, left: 0 }}
        />
        <Popover open={showing && !!completionPopupPos} modal={false}>
          <PopoverContent
            anchor={completionPopupAnchorRef}
            side="bottom"
            align="start"
            sideOffset={0}
            initialFocus={false}
            finalFocus={false}
            className={cn("border-input text-xs", compact ? "w-64 max-w-[calc(100vw-2rem)]" : "w-72")}
          >
            <ul id={listId} role="listbox" aria-label="补全候选" className="m-0 max-h-56 list-none overflow-y-auto p-1">
              {items.map((item, index) => (
                <li
                  key={`${item.kind}:${item.label}`}
                  id={`${listId}-${index}`}
                  role="option"
                  aria-selected={index === activeIndex}
                  className={cn("flex cursor-pointer items-center gap-2 rounded-sm px-1.5 py-1", index === activeIndex && "bg-primary/15")}
                  onMouseDown={(event) => acceptCompletionWithoutEditorBlur(event, item)}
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
        className={cn(
          "flex min-h-6 items-center justify-between gap-2 rounded-b-md border-t border-border-soft bg-overlay/[.03] py-0.5 text-2xs text-faint",
          compact ? "px-2.5" : "col-span-2 gap-3 px-3",
        )}
      >
        {activeProblem ? (
          <span role="status" className="truncate font-medium text-fail-fg">
            第 {activeProblem.line} 行第 {activeProblem.column ?? 1} 列 · {activeProblem.message}
          </span>
        ) : signature ? (
          <span className="truncate font-mono text-body">
            <span className="font-semibold text-syntax-function">{signature.spec.name}</span>(
            {signature.spec.params.map((param, index) => (
              <span key={index}>
                {index > 0 && ","}
                <span className={cn(index === signature.argument && "font-bold text-foreground underline underline-offset-2")}>{param}</span>
              </span>
            ))}
            )<span className="ml-2 font-sans text-faint">{signature.spec.summary}</span>
            {signature.argument >= signature.spec.params.length && (
              <span className="ml-2 font-sans text-body">参数超过 {signature.spec.params.length} 个</span>
            )}
          </span>
        ) : (
          <span className="truncate">
            {readOnly ? "只读" : compact ? "Ctrl+空格 补全函数与字段" : "Ctrl+空格 补全 · Enter/Tab 接受 · Esc 关闭"}
          </span>
        )}
        {showLineCol && (
          <span className="flex-none font-mono tabular-nums">
            行 {position.line}，列 {position.column}
          </span>
        )}
      </div>
    </div>
  );
}
