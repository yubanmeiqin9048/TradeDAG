import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { createWorkbenchRouter } from "@/app/App";
import { syncFieldCatalogQueryOptions } from "@/shared/lib/field-catalog";
import { createWorkbenchQueryClient } from "@/shared/lib/query";
import "./index.css";

const queryClient = createWorkbenchQueryClient();
void queryClient.prefetchQuery(syncFieldCatalogQueryOptions());
const router = createWorkbenchRouter();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);
