import React from "react";
import { createRoot } from "react-dom/client";
import EvidenceExplorer from "./components/evidence-explorer.jsx";
import MoonphasePanel from "./moonphase/panel.jsx";
import WelcomeGuide from "./components/welcome-guide.jsx";
import { installNavigation } from "./navigation.js";

installNavigation();

createRoot(document.querySelector("#eidos-app")).render(
  <MoonphasePanel/>
);

createRoot(document.querySelector("#evidence-explorer")).render(<EvidenceExplorer/>);

createRoot(document.querySelector("#welcome-screen")).render(<WelcomeGuide/>);
