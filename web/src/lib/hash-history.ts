import { createHashHistory, type HistoryLocation } from "@tanstack/react-router";

export function createWorkbenchHistory() {
  const replace = window.history.replaceState.bind(window.history);
  const history = createHashHistory();
  const destroy = history.destroy;
  const indexNativeFragment = () => {
    const state: HistoryLocation["state"] | null = window.history.state;
    const current = history.location;
    if (state?.__TSR_key && state.__TSR_key !== current.state.__TSR_key) return;
    if ((window.location.hash.slice(1) || "/") === current.href) return;
    const key = crypto.randomUUID();
    const indexed: HistoryLocation["state"] = {
      ...state, key, __TSR_key: key, __TSR_index: current.state.__TSR_index + 1,
    };
    replace(indexed, "");
  };
  window.addEventListener("popstate", indexNativeFragment, true);
  history.destroy = () => {
    window.removeEventListener("popstate", indexNativeFragment, true);
    destroy();
  };
  return history;
}
