import { createContext, useCallback, useContext, useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { setNavigationBlocker } from "@/lib/navigation";

type Registration = { label: string; discard?: () => void };
type Guard = { register: (id: string, value?: Registration) => void };
const Context = createContext<Guard | null>(null);

export function UnsavedGuardProvider({ children }: { children: ReactNode }) {
  const entries = useRef(new Map<string, Registration>());
  const [pending, setPending] = useState<{ proceed: () => void; label: string }>();
  const register = useCallback((id: string, value?: Registration) => {
    if (value) entries.current.set(id, value);
    else entries.current.delete(id);
  }, []);
  useLayoutEffect(() => setNavigationBlocker((proceed) => {
    if (!entries.current.size) return false;
    setPending({ proceed, label: [...new Set([...entries.current.values()].map((v) => v.label))].join("、") });
    return true;
  }), []);
  const value = useMemo(() => ({ register }), [register]);
  return (
    <Context.Provider value={value}>
      {children}
      <ConfirmDialog
        open={!!pending}
        onOpenChange={(open) => { if (!open) setPending(undefined); }}
        title="放弃未保存的修改并离开？"
        description={`${pending?.label ?? "当前页面"}存在尚未保存的编辑内容，离开后这些改动将丢失。`}
        tone="warn"
        confirmLabel="放弃并离开"
        cancelLabel="继续编辑"
        onConfirm={() => {
          const next = pending;
          const discarded = [...entries.current.values()];
          entries.current.clear();
          discarded.forEach((item) => item.discard?.());
          setPending(undefined);
          next?.proceed();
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
    const beforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", beforeUnload);
    return () => {
      release();
      window.removeEventListener("beforeunload", beforeUnload);
    };
  }, [dirty, guard, id, label, release]);
  return release;
}
