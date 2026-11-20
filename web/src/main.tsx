import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import Workbench from "./Workbench";
import "./styles.css";

const root = document.getElementById("root");
if (!root) throw new Error("缺少页面根节点。");

createRoot(root).render(
  <StrictMode>
    <Workbench />
  </StrictMode>,
);
