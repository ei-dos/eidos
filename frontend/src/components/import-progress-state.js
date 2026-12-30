import { spherePosition } from "../moonphase/view.js";

export function importProgressState(job) {
  if (!job) return { label: "No import job", partial: false };
  const completed = job.items_completed;
  const total = job.items_total;
  const partial = Number.isInteger(completed) && Number.isInteger(total)
    && completed > 0 && completed < total;
  return {
    partial,
    label: partial ? "Partial import · committed items only"
      : job.state === "completed" ? "Import complete" : `Import ${job.state}`,
  };
}

export function committedPreviewMarkers(preview) {
  if (preview?.status !== "partial" || !Array.isArray(preview.cell_states)
      || preview.active_cell_count !== preview.cell_states.length) return [];
  const seen = new Set();
  const markers = [];
  for (const cell of preview.cell_states) {
    if (typeof cell.slot_id !== "string" || !cell.slot_id || seen.has(cell.slot_id)
        || !Array.isArray(cell.coordinates) || cell.coordinates.length !== 3
        || !cell.coordinates.every((value) => Number.isFinite(value))
        || !Number.isInteger(cell.display_brightness)
        || cell.display_brightness < 1 || cell.display_brightness > 99
        || !Number.isInteger(cell.observation_count) || cell.observation_count < 1) return [];
    seen.add(cell.slot_id);
    markers.push({ slotId: cell.slot_id, ...spherePosition(cell.coordinates),
      opacity: cell.display_brightness / 100 });
  }
  return markers;
}

export function loadingAtlasState(completed, total, slots = 12) {
  const determinate = Number.isInteger(completed) && Number.isInteger(total)
    && total > 0 && completed >= 0 && completed <= total;
  return {determinate, lit: determinate ? Math.floor(slots * (completed / total)) : 0};
}
