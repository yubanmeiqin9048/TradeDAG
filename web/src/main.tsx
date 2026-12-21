import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { RouterProvider } from "@tanstack/react-router";
import { createWorkbenchRouter } from "./App";
import { ensureFieldCatalog } from "./lib/field-catalog";
import "./index.css";

void ensureFieldCatalog();
const router = createWorkbenchRouter();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <RouterProvider router={router} />
  </StrictMode>,
);
