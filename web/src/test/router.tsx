import { RouterContextProvider, RouterProvider, useMatches } from "@tanstack/react-router";
import { render } from "@testing-library/react";
import { useLayoutEffect, type ReactElement, type ReactNode } from "react";
import { beforeEach } from "vitest";

import { createWorkbenchRouter } from "@/App";
import type { PagePath } from "@/lib/workspaces";

export function startAt(path: PagePath) {
  beforeEach(() => { window.history.replaceState(null, "", `#${path}`); });
}

export function renderApp() {
  const router = createWorkbenchRouter();
  function App() {
    useLayoutEffect(() => () => router.history.destroy(), []);
    return <RouterProvider router={router} />;
  }
  return render(<App />);
}

function Ready({ children }: { children: ReactNode }) {
  const ready = useMatches({ select: matches => matches.length > 0 });
  return ready ? children : null;
}

export function renderWithRouter(view: ReactElement, waitForMatch = false) {
  const router = createWorkbenchRouter();
  if (waitForMatch) void router.load({ sync: true });
  function Context({ children }: { children: ReactNode }) {
    useLayoutEffect(() => {
      const unsubscribe = router.history.subscribe(router.load);
      return () => {
        unsubscribe();
        router.history.destroy();
      };
    }, []);
    return <RouterContextProvider router={router}>{waitForMatch ? <Ready>{children}</Ready> : children}</RouterContextProvider>;
  }
  return { ...render(view, { wrapper: Context }), router };
}

export function renderPage(view: ReactElement) {
  return renderWithRouter(view, true);
}
