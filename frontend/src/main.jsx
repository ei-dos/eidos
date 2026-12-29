import React from "react";
import { createRoot } from "react-dom/client";
import EvidenceExplorer from "./components/evidence-explorer.jsx";
import MoonphasePanel from "./moonphase/panel.jsx";
import WelcomeGuide from "./components/welcome-guide.jsx";
import AnalyticsExplorer from "./components/analytics.jsx";
import BatchOperations from "./components/batch-operations.jsx";
import { installNavigation } from "./navigation.js";

installNavigation();

createRoot(document.querySelector("#eidos-app")).render(
  <><MoonphasePanel/><div id="evidence-explorer"><EvidenceExplorer/></div></>
);

createRoot(document.querySelector("#welcome-screen")).render(<WelcomeGuide/>);
createRoot(document.querySelector("#developer-app")).render(<BatchOperations/>);
createRoot(document.querySelector("#analytics-app")).render(<AnalyticsExplorer/>);
