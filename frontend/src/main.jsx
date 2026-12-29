import React from "react";
import { createRoot } from "react-dom/client";
import EvidenceExplorer from "./components/evidence-explorer.jsx";
import MoonphasePanel from "./moonphase/panel.jsx";
import { installNavigation } from "./navigation.js";

installNavigation();

createRoot(document.querySelector("#eidos-app")).render(
  <><MoonphasePanel/><div id="evidence-explorer"><EvidenceExplorer/></div></>
);
