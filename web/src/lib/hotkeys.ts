import { useEffect, useRef } from "react";

export type HotkeyMap = {
  /** Ctrl/Cmd+S；返回 false 表示本次不处理，浏览器默认行为照常 */
  save?: () => boolean | void;
  /** Esc；返回 false 表示本次不处理 */
  escape?: () => boolean | void;
};

/**
 * 登记页面级快捷键。有模态对话框打开、或事件已被内部控件处理（如补全弹层的 Esc）时不响应。
 * 处理函数每次渲染都可更新，无需稳定引用。
 */
export function useHotkeys(map: HotkeyMap): void {
  const latest = useRef(map);
  latest.current = map;

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing) return;
      if (document.querySelector("dialog[open]")) return;
      const isSave = (event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "s";
      const action = isSave ? latest.current.save : event.key === "Escape" ? latest.current.escape : undefined;
      if (!action) return;
      if (action() === false) return;
      event.preventDefault();
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, []);
}
