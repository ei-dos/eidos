// Fixed guide stars remain visible even without evidence; observed coverage
// varies intensity, not positions or the authoritative expression-cell count.
const coverage=ratio=>Math.sqrt(Math.max(0,Math.min(1,Number.isFinite(ratio)?ratio:0)));
export const constellationLightIntensity=ratio=>.28+.72*coverage(ratio);
export const constellationAxisMuted=(activeAxes,id)=>Array.isArray(activeAxes)&&!activeAxes.includes(id);
export const mutedConstellationIntensity=ratio=>.06+.04*coverage(ratio);
