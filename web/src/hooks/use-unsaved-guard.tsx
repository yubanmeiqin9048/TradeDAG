import { createContext, useCallback, useContext, useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { useBlocker } from "@tanstack/react-router";

type Registration = { label: string; discard?: () => void };
type Guard = { register: (id: string, value?: Registration) => void };
const Context = createContext<Guard | null>(null);

export function UnsavedGuardProvider({ children }: { children: ReactNode }) {
  const entries = useRef(new Map<string, Registration>());
  const [dirty, setDirty] = useState(false);
  const register = useCallback((id: string, value?: Registration) => {
    if (value) entries.current.set(id, value);
    else entries.current.delete(id);
    setDirty(entries.current.size > 0);
  }, []);
  const blocker = useBlocker({
    disabled: !dirty,
    shouldBlockFn: ({ current, next }) => entries.current.size > 0 && (
      current.pathname !== next.pathname || JSON.stringify(current.search) !== JSON.stringify(next.search)
    ),
    enableBeforeUnload: () => entries.current.size > 0,
    withResolver: true,
  });
  const label = [...new Set([...entries.current.values()].map(item => item.label))].join("、");
  const value = useMemo(() => ({ register }), [register]);
  return (
    <Context.Provider value={value}>
      {children}
      <ConfirmDialog
        open={blocker.status === "blocked"}
        onOpenChange={(open) => { if (!open) blocker.reset?.(); }}
        title="放弃未保存的修改并离开？"
        description={`${label || "当前页面"}存在尚未保存的编辑内容，离开后这些改动将丢失。`}
        tone="danger"
        confirmLabel="放弃并离开"
        cancelLabel="继续编辑"
        onConfirm={() => {
          const discarded = [...entries.current.values()];
          entries.current.clear();
          setDirty(false);
          discarded.forEach((item) => item.discard?.());
          blocker.proceed?.();
        }}
      />
    </Context.Provider>
  );
}

/** Returns a release function for a page's own confirmed leave or successful save. */
export function useUnsavedGuard(dirty: boolean, label: string, onDiscard?: () => void) {
  const guard = useContext(Context);
  const id = useId();
  const discard = useRef(onDiscard);
  discard.current = onDiscard;
  const release = useCallback(() => guard?.register(id), [guard, id]);
  useLayoutEffect(() => {
    if (!dirty) return;
    guard?.register(id, { label, discard: () => discard.current?.() });
    return release;
  }, [dirty, guard, id, label, release]);
  return release;
}
