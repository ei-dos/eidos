let approvedGeometryState = null;

export function openCurrentCellEvidence(slotId) {
  if (typeof slotId !== "string" || !slotId) return;
  document.dispatchEvent(new CustomEvent("eidos:open-current-cell", { detail: { slotId } }));
}

export function publishApprovedMoonphaseGeometry(geometry, error = "") {
  approvedGeometryState = { geometry, error };
  document.dispatchEvent(new CustomEvent("eidos:approved-moonphase-geometry", { detail: approvedGeometryState }));
}

export function getApprovedMoonphaseGeometry() {
  return approvedGeometryState;
}

export function publishVisibleMoonphase(snapshot) {
  document.dispatchEvent(new CustomEvent("eidos:visible-moonphase", { detail: snapshot }));
}

export function publishDirectionalMoonphaseGeometry(geometry, error = "") {
  document.dispatchEvent(new CustomEvent("eidos:directional-moonphase-geometry", { detail: { geometry, error } }));
}

export function publishDirectionalMoonphaseCurrent(current) {
  document.dispatchEvent(new CustomEvent("eidos:directional-moonphase-current", { detail: current }));
}

export function clearVisibleMoonphase(message = "The current selection changed. Choose a conversation and time again.", preserveSelection = false) {
  document.dispatchEvent(new CustomEvent("eidos:clear-visible-moonphase", { detail: { message, preserveSelection } }));
  publishDirectionalMoonphaseCurrent({ status: "empty", selection_generation: null, lights: [] });
}
