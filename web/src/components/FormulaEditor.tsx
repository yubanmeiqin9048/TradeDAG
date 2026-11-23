/**
 * 公式文本编辑器：透明 textarea 叠在语法高亮层上，提供补全、函数签名提示和服务端错误行列定位。
 * 编辑行为仍由原生 textarea 承担（选择、输入法、撤销），高亮层只负责着色，两者字体与行高必须一致。
 */

import {
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import {
  analyzeFormula,
  completionContext,
  completionsFor,
  lineColumnAt,
  offsetAt,
  signatureAt,
  type Completion,
  type CompletionKind,
  type FormulaToken,
  type TokenKind,
} from "../lib/formulaLanguage";
import { cx } from "./ui";

/** 服务端返回的公式文本问题；line、column 为一基行列，缺失时不做定位。 */
export type FormulaTextProblem = {
  message: string;
  line?: number | null;
  column?: number | null;
};

// 与编辑区行高（leading-[20px]）保持一致，用于补全弹层定位。
const LINE_HEIGHT = 20;
const WORD_CHAR = /[\p{L}\p{M}\p{N}_]/u;

const KIND_BADGES: Record<CompletionKind, string> = {
  function: "函",
  field: "字",
  keyword: "关",
  parameter: "参",
  output: "出",
  variable: "变",
};

// 编辑区高度随行数伸缩（行高取 LINE_HEIGHT，上下内边距共 16px）；超过上限后在框内滚动。
const MIN_ROWS = 3;
const MAX_ROWS = 24;
const VERTICAL_PADDING = 16;

// 高亮层与输入层必须共享同一套排版：字体、12px 字号、20px 行高、8px 10px 内边距、pre 换行、4 字符 tab 与零字距。
const CODE_LAYER =
  "absolute inset-0 m-0 border-0 px-[10px] py-2 font-code text-[12px] leading-[20px] tracking-[0] " +
  "whitespace-pre [overflow-wrap:normal] tab-4";

const TOKEN_CLASS: Record<TokenKind, string> = {
  space: "",
  comment: "text-neutral-dot italic",
  number: "text-[#c2410c]",
  string: "text-[#15803d]",
  function: "text-[#1d4ed8] font-semibold",
  field: "text-[#0e7490]",
  keyword: "text-[#7c3aed] font-semibold",
  parameter: "text-[#b45309]",
  output: "text-[#047857] font-semibold",
  variable: "text-[#4338ca]",
  operator: "text-[#475467]",
  punctuation: "text-neutral-dot",
  unknown: "underline decoration-wavy decoration-[rgba(181,71,8,0.55)] underline-offset-[3px]",
};

// 出错 token 在原有着色上叠加底色与红色波浪线。
const ERROR_TOKEN_CLASS =
  "rounded-[2px] bg-danger-bg underline decoration-wavy decoration-danger underline-offset-[3px]";

const KIND_CLASS: Record<CompletionKind, string> = {
  function: "bg-[#e0eaff] text-[#1d4ed8]",
  field: "bg-[#e0f2f5] text-[#0e7490]",
  keyword: "bg-[#f1ebff] text-[#7c3aed]",
  parameter: "bg-[#fff4e0] text-[#b45309]",
  output: "bg-[#e3f7ee] text-[#047857]",
  variable: "bg-[#eceefe] text-[#4338ca]",
};

type Marker = { pos: number; render: (key: string) => ReactNode };

function renderTokens(tokens: FormulaToken[], markers: Marker[], errorToken: FormulaToken | undefined): ReactNode[] {
  const sorted = [...markers].sort((a, b) => a.pos - b.pos);
  const nodes: ReactNode[] = [];
  let next = 0;
  let key = 0;
  for (const token of tokens) {
    const className =
      token.kind === "space" ? undefined : cx(TOKEN_CLASS[token.kind], token === errorToken && ERROR_TOKEN_CLASS);
    let cursor = token.start;
    for (; next < sorted.length && (sorted[next]?.pos ?? 0) < token.end; next += 1) {
      const pos = Math.max(sorted[next]?.pos ?? 0, cursor);
      if (pos > cursor) {
        nodes.push(
          <span key={key++} className={className}>
            {token.text.slice(cursor - token.start, pos - token.start)}
          </span>,
        );
        cursor = pos;
      }
      nodes.push(sorted[next]?.render(`m${next}`));
    }
    if (cursor < token.end) {
      nodes.push(
        <span key={key++} className={className}>
          {token.text.slice(cursor - token.start)}
        </span>,
      );
    }
  }
  for (; next < sorted.length; next += 1) nodes.push(sorted[next]?.render(`m${next}`));
  // 末尾换行在 pre 中不占行高，补一个空格让高亮层与 textarea 的滚动高度对齐。
  nodes.push(<span key="tail"> </span>);
  return nodes;
}

/**
 * 受控公式编辑器。
 *
 * :param value: 公式原文
 * :param onChange: 文本变化回调，参数为完整新文本
 * :param parameters: 草稿参数名，用于高亮和补全
 * :param problem: 最近一次校验或保存返回的问题；每个新对象会把光标定位到出错处，文本改动后标记自动消失
 */
export function FormulaEditor({
  value,
  onChange,
  parameters,
  problem,
  disabled,
  ariaLabel,
}: {
  value: string;
  onChange: (next: string) => void;
  parameters: readonly string[];
  problem?: FormulaTextProblem | null;
  disabled?: boolean;
  ariaLabel?: string;
}) {
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const preRef = useRef<HTMLPreElement>(null);
  const gutterRef = useRef<HTMLDivElement>(null);
  const caretMarkRef = useRef<HTMLSpanElement>(null);
  const pendingCaret = useRef<number | null>(null);
  const suppressOpen = useRef(false);
  const baseId = useId();
  const listId = `${baseId}-list`;
  const statusId = `${baseId}-status`;

  const [caret, setCaret] = useState(0);
  const [focused, setFocused] = useState(false);
  const [popup, setPopup] = useState<{ forced: boolean } | null>(null);
  const [active, setActive] = useState(0);
  const [scroll, setScroll] = useState({ top: 0, left: 0 });
  const [markPos, setMarkPos] = useState({ top: 0, left: 0 });
  const [anchor, setAnchor] = useState<{ problem: FormulaTextProblem; text: string } | null>(null);

  const parameterKey = parameters.join("\n");
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const analysis = useMemo(() => analyzeFormula(value, parameters), [value, parameterKey]);
  const context = completionContext(value, caret);
  const items: Completion[] =
    popup && context && (context.prefix || popup.forced) ? completionsFor(analysis, parameters, context) : [];
  const showing = focused && !disabled && items.length > 0;
  const activeIndex = Math.min(active, Math.max(items.length - 1, 0));
  const signature = focused ? signatureAt(analysis, caret) : null;
  const position = lineColumnAt(value, caret);

  // 只在文本仍是出错时的原文时标记，避免编辑后错位。
  const marked = problem?.line && anchor?.problem === problem && anchor.text === value ? problem : null;
  const markedLine = marked?.line ?? null;
  const errorOffset = marked?.line ? offsetAt(value, marked.line, marked.column ?? 1) : null;
  const errorToken =
    errorOffset === null
      ? undefined
      : analysis.tokens.find(
          (token) => token.kind !== "space" && token.kind !== "comment" && token.start <= errorOffset && errorOffset < token.end,
        );

  const markers: Marker[] = [
    { pos: caret, render: (key) => <span key={key} ref={caretMarkRef} className="inline-block w-0" /> },
  ];
  if (errorOffset !== null && !errorToken) {
    markers.push({
      pos: errorOffset,
      render: (key) => <span key={key} className="inline-block -mr-0.5 h-[20px] w-0.5 align-top bg-danger" />,
    });
  }

  const syncScroll = () => {
    const el = textareaRef.current;
    if (!el) return;
    if (preRef.current) {
      preRef.current.scrollTop = el.scrollTop;
      preRef.current.scrollLeft = el.scrollLeft;
    }
    if (gutterRef.current) gutterRef.current.style.transform = `translateY(${-el.scrollTop}px)`;
    setScroll((prev) =>
      prev.top === el.scrollTop && prev.left === el.scrollLeft ? prev : { top: el.scrollTop, left: el.scrollLeft },
    );
  };

  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (el && pendingCaret.current !== null) {
      el.setSelectionRange(pendingCaret.current, pendingCaret.current);
      pendingCaret.current = null;
    }
    syncScroll();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  useLayoutEffect(() => {
    const mark = caretMarkRef.current;
    if (!showing || !mark) return;
    setMarkPos((prev) =>
      prev.top === mark.offsetTop && prev.left === mark.offsetLeft ? prev : { top: mark.offsetTop, left: mark.offsetLeft },
    );
  }, [showing, value, caret]);

  useEffect(() => {
    if (showing) document.getElementById(`${listId}-${activeIndex}`)?.scrollIntoView?.({ block: "nearest" });
  }, [showing, activeIndex, listId]);

  // 每个新问题对象只定位一次；读取 textarea 当前值，不随后续输入重复抢占光标。
  useEffect(() => {
    if (!problem?.line) {
      setAnchor(null);
      return;
    }
    const el = textareaRef.current;
    const text = el?.value ?? value;
    setAnchor({ problem, text });
    if (!el) return;
    const offset = offsetAt(text, problem.line, problem.column ?? 1);
    el.focus();
    el.setSelectionRange(offset, offset);
    setCaret(offset);
    setPopup(null);
    const lineHeight = parseFloat(getComputedStyle(el).lineHeight);
    if (Number.isFinite(lineHeight)) el.scrollTop = Math.max(0, (problem.line - 1) * lineHeight - el.clientHeight / 2);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [problem]);

  const readCaret = () => setCaret(textareaRef.current?.selectionStart ?? 0);

  const handleChange = (event: ChangeEvent<HTMLTextAreaElement>) => {
    const el = event.currentTarget;
    const next = el.value;
    const pos = el.selectionStart;
    setCaret(pos);
    setActive(0);
    if (!suppressOpen.current) {
      const typedWord = next.length > value.length && WORD_CHAR.test(next[pos - 1] ?? "");
      if (typedWord) setPopup((prev) => prev ?? { forced: false });
      else if (next.length >= value.length) setPopup(null);
    }
    onChange(next);
  };

  const accept = (item: Completion) => {
    const el = textareaRef.current;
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
    if (native) {
      el.setSelectionRange(target, target);
    } else {
      pendingCaret.current = target;
      onChange(value.slice(0, context.from) + insert + value.slice(end));
    }
    setCaret(target);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.nativeEvent.isComposing) return;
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

  const lineCount = value.split("\n").length;
  const activeItem = items[activeIndex];

  return (
    <div
      className={cx(
        "grid grid-cols-[auto_minmax(0,1fr)] grid-rows-[auto_auto] overflow-hidden",
        "rounded-md border border-line-strong bg-[#fbfcfe] font-code text-[12px] leading-[20px]",
        "focus-within:border-primary focus-within:shadow-[0_0_0_3px_rgba(37,99,235,0.12)]",
        disabled && "bg-panel-subtle opacity-80",
        marked && "border-danger focus-within:border-danger",
      )}
    >
      <div
        className={cx(
          "min-w-[38px] overflow-hidden border-r border-line bg-panel-subtle py-2 pr-2 pl-1.5",
          "text-right text-neutral-dot select-none",
        )}
        aria-hidden="true"
      >
        <div ref={gutterRef}>
          {Array.from({ length: lineCount }, (_, index) => (
            <div
              key={index}
              className={cx(
                "h-[20px] tabular-nums",
                markedLine === index + 1 && "font-bold text-danger",
              )}
            >
              {index + 1}
            </div>
          ))}
        </div>
      </div>
      <div
        className="relative min-w-0"
        style={{
          height: Math.min(Math.max(lineCount, MIN_ROWS), MAX_ROWS) * LINE_HEIGHT + VERTICAL_PADDING,
        }}
      >
        <pre ref={preRef} className={cx(CODE_LAYER, "pointer-events-none overflow-hidden text-ink")} aria-hidden="true">
          {renderTokens(analysis.tokens, markers, errorToken)}
        </pre>
        <textarea
          ref={textareaRef}
          className={cx(
            CODE_LAYER,
            "size-full resize-none overflow-auto bg-transparent text-transparent caret-ink outline-none",
            "selection:bg-[rgba(37,99,235,0.22)] selection:text-transparent disabled:cursor-not-allowed",
          )}
          value={value}
          disabled={disabled}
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
        {showing ? (
          <div
            className={cx(
              "absolute z-20 w-[300px] overflow-hidden rounded-md border border-line-strong",
              "bg-panel font-ui leading-[1.4] shadow-overlay",
            )}
            style={{
              top: markPos.top - scroll.top + LINE_HEIGHT,
              left: Math.max(markPos.left - scroll.left - 6, 0),
            }}
          >
            <ul id={listId} role="listbox" aria-label="补全候选" className="m-0 max-h-[220px] list-none overflow-y-auto p-1">
              {items.map((item, index) => (
                <li
                  key={`${item.kind}:${item.label}`}
                  id={`${listId}-${index}`}
                  role="option"
                  aria-selected={index === activeIndex}
                  className={cx(
                    "flex cursor-pointer items-center gap-2 rounded-sm px-1.5 py-1",
                    index === activeIndex && "bg-primary-soft",
                  )}
                  onMouseDown={(event) => {
                    // 保持 textarea 焦点，避免 blur 先关闭弹层。
                    event.preventDefault();
                    accept(item);
                  }}
                  onMouseEnter={() => setActive(index)}
                >
                  <span
                    className={cx(
                      "inline-grid size-[18px] flex-none place-items-center rounded-sm text-micro font-bold",
                      KIND_CLASS[item.kind],
                    )}
                    aria-hidden="true"
                  >
                    {KIND_BADGES[item.kind]}
                  </span>
                  <span className="truncate font-code text-[12px] text-ink">{item.label}</span>
                </li>
              ))}
            </ul>
            {activeItem ? (
              <div className="border-t border-line bg-panel-subtle px-2.5 py-1.5 text-meta text-muted-strong">
                {activeItem.detail}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
      <div
        className={cx(
          "col-span-full flex min-h-[26px] items-center justify-between gap-3 border-t border-line",
          "bg-panel-subtle px-[10px] py-[3px] font-ui text-meta leading-[1.4] text-muted",
        )}
        id={statusId}
      >
        {marked ? (
          <span className="font-semibold text-danger" role="status">
            第 {marked.line} 行第 {marked.column ?? 1} 列 · {marked.message}
          </span>
        ) : signature ? (
          <span className="font-code text-ink-2">
            <span className="font-semibold text-[#1d4ed8]">{signature.spec.name}</span>(
            {signature.spec.params.map((param, index) => (
              <span key={param}>
                {index > 0 ? ", " : null}
                <span
                  className={cx(
                    index === signature.argument && "font-bold text-primary underline underline-offset-2",
                  )}
                >
                  {param}
                </span>
              </span>
            ))}
            ) <span className="ml-1.5 font-ui text-muted">{signature.spec.summary}</span>
            {signature.argument >= signature.spec.params.length ? (
              <span className="ml-2 font-ui text-warning">参数超过 {signature.spec.params.length} 个</span>
            ) : null}
          </span>
        ) : (
          <span>Ctrl+空格 补全 · Enter/Tab 接受 · Esc 关闭</span>
        )}
        <span className="flex-none font-num text-neutral-dot tabular-nums">
          行 {position.line}，列 {position.column}
        </span>
      </div>
    </div>
  );
}
