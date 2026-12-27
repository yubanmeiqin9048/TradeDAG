import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { RouterContextProvider, RouterProvider, useMatches } from "@tanstack/react-router";
import { render } from "@testing-library/react";
import { useLayoutEffect, type ReactElement, type ReactNode } from "react";
import { beforeEach } from "vitest";

import { createWorkbenchRouter } from "@/app/App";
import { createWorkbenchQueryClient } from "@/shared/lib/query";
import type { PagePath } from "@/shared/lib/workspaces";

export function startAt(path: PagePath) {
  beforeEach(() => { window.history.replaceState(null, "", `#${path}`); });
}

export function renderApp() {
  const queryClient = createWorkbenchQueryClient();
  const router = createWorkbenchRouter();
  function App() {
    useLayoutEffect(() => () => {
      router.history.destroy();
      queryClient.clear();
    }, []);
    return (
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>
    );
  }
  return { ...render(<App />), queryClient };
}

function Ready({ children }: { children: ReactNode }) {
  const ready = useMatches({ select: matches => matches.length > 0 });
  return ready ? children : null;
}

export function renderWithQuery(view: ReactElement, queryClient: QueryClient = createWorkbenchQueryClient()) {
  function Wrapper({ children }: { children: ReactNode }) {
    useLayoutEffect(() => () => queryClient.clear(), []);
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
  }
  return { ...render(view, { wrapper: Wrapper }), queryClient };
}

export function renderWithRouter(view: ReactElement, waitForMatch = false) {
  const queryClient = createWorkbenchQueryClient();
  const router = createWorkbenchRouter();
  if (waitForMatch) void router.load({ sync: true });
  function Context({ children }: { children: ReactNode }) {
    useLayoutEffect(() => {
      const unsubscribe = router.history.subscribe(router.load);
      return () => {
        unsubscribe();
        router.history.destroy();
        queryClient.clear();
      };
    }, []);
    return (
      <QueryClientProvider client={queryClient}>
        <RouterContextProvider router={router}>{waitForMatch ? <Ready>{children}</Ready> : children}</RouterContextProvider>
      </QueryClientProvider>
    );
  }
  return { ...render(view, { wrapper: Context }), router, queryClient };
}

export function renderPage(view: ReactElement) {
  return renderWithRouter(view, true);
}
