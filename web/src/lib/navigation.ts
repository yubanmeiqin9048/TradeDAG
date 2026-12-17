/** Hash navigation owns the accepted URL, so an unconfirmed history traversal cannot unmount a draft. */
type Blocker = (proceed: () => void) => boolean;
type Entry = { index: number; hash: string };
const STATE_KEY = "workbenchNavigation";
let blocker: Blocker | undefined;
let current: Entry | undefined;
let restoring: { proceed?: () => void } | undefined;
const listeners = new Set<() => void>();

function entry(): Entry {
  const saved = window.history.state?.[STATE_KEY] as Entry | undefined;
  if (saved?.hash === window.location.hash) return saved;
  return { index: 0, hash: window.location.hash };
}

function stamp(value: Entry, replace: boolean) {
  const state = { ...window.history.state, [STATE_KEY]: value };
  window.history[replace ? "replaceState" : "pushState"](state, "", value.hash || window.location.pathname);
}

function publish(value: Entry) {
  current = value;
  listeners.forEach((notify) => notify());
}

function onHistoryChange() {
  if (restoring && window.location.hash === current?.hash) {
    const proceed = restoring.proceed;
    restoring = undefined;
    proceed?.();
    return;
  }
  if (restoring || !current) return;
  const saved = window.history.state?.[STATE_KEY] as Entry | undefined;
  if (window.location.hash === current.hash) {
    if (saved?.hash === current.hash) current = saved;
    return;
  }
  // Direct hash assignments create a new history entry but copy the old state.
  const target = saved?.hash === window.location.hash
    ? saved
    : { index: current.index + 1, hash: window.location.hash };
  stamp(target, true);
  const distance = target.index - current.index;
  const proceed = () => {
    const resume = () => window.history.go(distance);
    if (restoring) restoring.proceed = resume;
    else resume();
  };
  if (distance && blocker?.(proceed)) {
    restoring = {};
    window.history.go(-distance);
    return;
  }
  publish(target);
}

function onClick(event: MouseEvent) {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const anchor = event.target instanceof Element ? event.target.closest<HTMLAnchorElement>("a[href]") : null;
  if (!anchor || anchor.hasAttribute("download") || (anchor.target && anchor.target !== "_self")) return;
  const url = new URL(anchor.href, window.location.href);
  if (url.origin !== window.location.origin || url.pathname !== window.location.pathname || url.search !== window.location.search) return;
  if (!url.hash.startsWith("#/")) return;
  event.preventDefault();
  navigateHash(url.hash);
}

export function subscribeNavigation(notify: () => void) {
  if (listeners.size === 0) {
    current = entry();
    restoring = undefined;
    stamp(current, true);
    window.addEventListener("popstate", onHistoryChange);
    window.addEventListener("hashchange", onHistoryChange);
    document.addEventListener("click", onClick);
  }
  listeners.add(notify);
  return () => {
    listeners.delete(notify);
    if (listeners.size === 0) {
      window.removeEventListener("popstate", onHistoryChange);
      window.removeEventListener("hashchange", onHistoryChange);
      document.removeEventListener("click", onClick);
      current = undefined;
      restoring = undefined;
    }
  };
}

export function navigationSnapshot() {
  return current?.hash ?? window.location.hash;
}

export function setNavigationBlocker(next: Blocker) {
  blocker = next;
  return () => { if (blocker === next) blocker = undefined; };
}

export interface NavigateOptions {
  /** 替换当前历史条目而不新增，用于列表选中、筛选等不应占用后退步数的状态变化。 */
  replace?: boolean;
}

export function navigateHash(nextHash: string, onNavigate?: () => void, options?: NavigateOptions) {
  const hash = nextHash.startsWith("#") ? nextHash : `#/${nextHash.replace(/^\/+/, "")}`;
  if (hash === navigationSnapshot()) { onNavigate?.(); return; }
  const replace = options?.replace === true;
  const proceed = () => {
    if (!current) {
      if (replace) window.location.replace(hash);
      else window.location.hash = hash;
      onNavigate?.();
      return;
    }
    const next = { index: replace ? current.index : current.index + 1, hash };
    stamp(next, replace);
    publish(next);
    onNavigate?.();
  };
  if (!blocker?.(proceed)) proceed();
}
