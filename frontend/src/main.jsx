import React from "react";
import { createRoot } from "react-dom/client";
import EvidenceExplorer from "./components/evidence-explorer.jsx";
import MoonphasePanel from "./moonphase/panel.jsx";
import WelcomeGuide from "./components/welcome-guide.jsx";
import GalleryNavigation from "./components/gallery-navigation.jsx";
import { installNavigation } from "./navigation.js";

installNavigation();
createRoot(document.querySelector("#navigation-root")).render(<GalleryNavigation/>);

createRoot(document.querySelector("#eidos-app")).render(
  <MoonphasePanel/>
);

createRoot(document.querySelector("#account-root")).render(<EvidenceExplorer/>);

createRoot(document.querySelector("#welcome-screen")).render(<WelcomeGuide/>);
