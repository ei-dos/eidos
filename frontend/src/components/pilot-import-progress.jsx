import React, { useEffect, useState } from "react";
import { readApiJson } from "../api/client.js";
import { importProgressState } from "./import-progress-state.js";

export default function PilotImportProgress() {
  const [job, setJob] = useState(null);
  const [message, setMessage] = useState("Loading committed import progress…");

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
        setJob(latest);
        setMessage(latest ? "" : "No import job is registered for this account.");
        if (latest && ["pending", "running"].includes(latest.state)) nextDelay = 5_000;
      } catch (error) {
        if (!active || error.name === "AbortError") return;
        setJob(null);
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
  return <section className="e101-import-progress" aria-label="Your import progress">
    <h3>Import progress</h3>
    {job ? <div role="status">
      <p>{label}</p>
      <p>{Number.isInteger(completed) ? completed : "Unknown"} of {Number.isInteger(total) ? total : "unknown"} items committed · {job.accepted_items ?? "unknown"} accepted · {job.quarantined_items ?? "unknown"} quarantined.</p>
      {partial && <p>The partial Moonphase is not published yet. A previously completed Moonphase, if shown, remains separate from this import.</p>}
      {job.state === "failed" && <p>Import stopped. The previous completed Moonphase remains available; ask the local Admin to review or retry this job.</p>}
      {job.state === "completed" && <p>The completed import and final Moonphase snapshot are separate steps.</p>}
    </div> : <p role="status">{message}</p>}
  </section>;
}
