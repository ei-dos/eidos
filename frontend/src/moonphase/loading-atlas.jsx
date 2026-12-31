import React from "react";
import { GalleryRail } from "./gallery-frame.jsx";
import { allAxisIds } from "./view.js";
import { loadingAtlasState } from "../components/import-progress-state.js";

// The same 1×12 / 4×3 atlas footprint as the animal picker. Indeterminate
// loads animate without inventing a percentage; known counts fill completed slots.
export default function LoadingAtlas({ completed, total, label = "월상을 불러오는 중…" }) {
  const ids = allAxisIds();
  const state = loadingAtlasState(completed, total, ids.length);
  const aria = state.determinate ? {role:"progressbar", "aria-valuemin":0, "aria-valuemax":total, "aria-valuenow":completed} : {role:"status"};
  return <GalleryRail as="div" slot="axes" variant="atlas" className="reflection-axis-grid gallery-loading-atlas" data-determinate={state.determinate} aria-label={label} {...aria}>
    {ids.map((id,index)=><span className="loading-moon-slot" key={id} aria-hidden="true" data-lit={state.determinate && index < state.lit} style={{"--step":index}}><span className="loading-moon-orb"/></span>)}
  </GalleryRail>;
}
