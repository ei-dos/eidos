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

export function loadingAtlasState(completed, total, slots = 12) {
  const determinate = Number.isInteger(completed) && Number.isInteger(total)
    && total > 0 && completed >= 0 && completed <= total;
  return {determinate, lit: determinate ? Math.floor(slots * (completed / total)) : 0};
}
