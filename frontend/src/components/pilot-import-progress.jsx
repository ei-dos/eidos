import React, { useEffect, useState } from "react";
import { readApiJson } from "../api/client.js";
import { committedPreviewMarkers, importProgressState } from "./import-progress-state.js";

export default function PilotImportProgress() {
  const [job, setJob] = useState(null);
  const [message, setMessage] = useState("Loading committed import progress…");
  const [preview, setPreview] = useState(null);

  useEffect(() => {
    let active = true;
    let timer;
    let controller;
    async function refresh() {
      controller = new AbortController();
      let nextDelay = 30_000;
      try {
        const response = await fetch("/v1/pilot/import-progress", {
          credentials: "same-origin", headers: { Accept: "application/json" },
          cache: "no-store", signal: controller.signal,
        });
        const result = await readApiJson(response, "Import progress is unavailable.");
        if (!active) return;
        const latest = Array.isArray(result.jobs) ? result.jobs[0] || null : null;
        let committedPreview = null;
        if (latest?.state === "completed" && latest.accepted_items > 0) {
          const previewResponse = await fetch(`/v1/pilot/import-progress/${encodeURIComponent(latest.job_id)}/preview`, {
            credentials: "same-origin", headers: { Accept: "application/json" },
            cache: "no-store", signal: controller.signal,
          });
          committedPreview = await readApiJson(previewResponse, "Partial Moonphase is unavailable.");
        }
        if (!active) return;
        setJob(latest);
        setPreview(committedPreview?.status === "partial" ? committedPreview : null);
        setMessage(latest ? "" : "No import job is registered for this account.");
        if (latest && ["pending", "running"].includes(latest.state)) nextDelay = 5_000;
        if (latest?.state === "completed") nextDelay = 15_000;
      } catch (error) {
        if (!active || error.name === "AbortError") return;
        setJob(null);
        setPreview(null);
        setMessage(error.message || "Import progress is unavailable.");
      } finally {
        if (active) timer = window.setTimeout(refresh, nextDelay);
      }
    }
    void refresh();
    return () => { active = false; window.clearTimeout(timer); controller?.abort(); };
  }, []);

  const completed = job?.items_completed;
  const total = job?.items_total;
  const { partial, label } = importProgressState(job);
  const markers = committedPreviewMarkers(preview);
  return <section className="e101-import-progress" aria-label="Your import progress">
    <h3>Import progress</h3>
    {job ? <div role="status">
      <p>{label}</p>
      <p>{Number.isInteger(completed) ? completed : "Unknown"} of {Number.isInteger(total) ? total : "unknown"} items committed · {job.accepted_items ?? "unknown"} accepted · {job.quarantined_items ?? "unknown"} quarantined.</p>
      {partial && <p>The partial Moonphase is not published yet. A previously completed Moonphase, if shown, remains separate from this import.</p>}
      {job.state === "failed" && <p>Import stopped. The previous completed Moonphase remains available; ask the local Admin to review or retry this job.</p>}
      {job.state === "completed" && <p>The completed import and final Moonphase snapshot are separate steps.</p>}
      {preview && <div className="e101-partial-preview" aria-label="Committed partial Moonphase preview">
        <p><strong>Partial Moonphase preview</strong> · {preview.projected_items} of {preview.accepted_items} accepted imports projected · {preview.active_cell_count} active cells. This is not the final snapshot; source evidence opens only from the confirmed Moonphase.</p>
        <svg viewBox="0 0 280 280" role="img" aria-label={`${preview.active_cell_count} active cells from committed projections`}>
          <circle cx="140" cy="140" r="124" fill="none" stroke="currentColor" opacity="0.25" />
          {markers.map((point) => <circle key={point.slotId} cx={point.cx} cy={point.cy}
            r="1.6" fill="currentColor" opacity={point.opacity} />)}
        </svg>
      </div>}
    </div> : <p role="status">{message}</p>}
  </section>;
}
