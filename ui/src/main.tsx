import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "@xyflow/react/dist/style.css";
import "./styles/global.css";
import "./styles/space.css";
import App from "./App";
import { restoreWidths } from "./state/layout";

restoreWidths(); // before the first draw, so the menus do not jump to the width they were left at
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
