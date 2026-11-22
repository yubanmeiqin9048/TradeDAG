import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";

const root = document.getElementById("root");
if (!root) throw new Error("管理页面缺少根节点");

createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
