import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Capacitor } from "@capacitor/core";

import App from "./App";
import "./styles.css";
import "./iosViewport.css";

document.documentElement.dataset.nativePlatform = Capacitor.getPlatform();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
