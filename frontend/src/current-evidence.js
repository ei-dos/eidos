export function openCurrentCellEvidence(slotId) {
  if (typeof slotId !== "string" || !slotId) return;
  document.dispatchEvent(new CustomEvent("eidos:open-current-cell", { detail: { slotId } }));
}

export function publishVisibleMoonphase(snapshot) {
  document.dispatchEvent(new CustomEvent("eidos:visible-moonphase", { detail: snapshot }));
}

export function clearVisibleMoonphase(message = "The current selection changed. Choose a conversation and time again.", preserveSelection = false) {
  document.dispatchEvent(new CustomEvent("eidos:clear-visible-moonphase", { detail: { message, preserveSelection } }));
}
