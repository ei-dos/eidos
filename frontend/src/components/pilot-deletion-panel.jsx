import React, { useEffect, useRef, useState } from "react";
import { readApiJson } from "../api/client.js";

const IMPACT_FIELDS = [
  ["file_count", "Files"],
  ["request_count", "Requests"],
  ["request_item_count", "Request items"],
  ["import_count", "Imports"],
  ["retained_import_count", "Retained imports"],
  ["quarantine_count", "Quarantined items"],
  ["active_item_count", "Active items"],
  ["job_count", "Jobs"],
  ["pending_outbox_count", "Pending notices"],
];

async function requestJson(path, { method = "GET", body, signal } = {}) {
  const response = await fetch(path, {
    method,
    credentials: "same-origin",
    cache: "no-store",
    signal,
    headers: body === undefined
      ? { Accept: "application/json" }
      : { Accept: "application/json", "Content-Type": "application/json" },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  return readApiJson(response, (status) => status === 409
    ? "The deletion impact changed. Review the impact again before confirming."
    : status === 403
      ? "Deletion access is no longer available."
      : status === 404
        ? "The selected file is no longer available. Refresh the file list."
        : "The deletion service is unavailable.");
}

export default function PilotDeletionPanel({ onDeletionComplete, onAccessLost }) {
  const [files, setFiles] = useState([]);
  const [preview, setPreview] = useState(null);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("Review the impact before removing an imported file or all your pilot data.");
  const [error, setError] = useState("");
  const controllerRef = useRef(null);
  const generationRef = useRef(0);

  function beginRequest(kind) {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    return { controller, generation: ++generationRef.current, kind };
  }

  function clearPreview() {
    setPreview(null);
    setConfirmed(false);
  }

  async function loadFiles({ quiet = false } = {}) {
    const { controller, generation } = beginRequest("files");
    setBusy("files");
    if (!quiet) setError("");
    try {
      const result = await requestJson("/v1/pilot/deletion/files", { signal: controller.signal });
      if (generation !== generationRef.current) return;
      setFiles(Array.isArray(result.files) ? result.files : []);
      if (!quiet) setMessage(result.files?.length ? "Choose a file to review, or review all pilot data." : "No imported files are available to delete.");
    } catch (requestError) {
      if (requestError.name === "AbortError" || generation !== generationRef.current) return;
      setError(requestError.message || "The file list could not be loaded.");
      if ([401, 403].includes(requestError.status)) {
        setFiles([]);
        clearPreview();
        onAccessLost(requestError);
      }
    } finally {
      if (generation === generationRef.current) setBusy("");
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }

  useEffect(() => {
    void loadFiles();
    return () => {
      generationRef.current += 1;
      controllerRef.current?.abort();
    };
  }, []);

  async function previewDeletion(scope, file = null) {
    const path = scope === "all_data"
      ? "/v1/pilot/deletion/all-data/preview"
      : `/v1/pilot/deletion/files/${encodeURIComponent(file.file_id)}/preview`;
    const { controller, generation } = beginRequest("preview");
    clearPreview();
    setBusy("preview");
    setError("");
    try {
      const result = await requestJson(path, { method: "POST", signal: controller.signal });
      if (generation !== generationRef.current) return;
      setPreview({ scope, file, impact: result });
      setMessage("Review every impact count, then confirm explicitly if you still want to continue.");
    } catch (previewError) {
      if (previewError.name === "AbortError" || generation !== generationRef.current) return;
      clearPreview();
      if (previewError.status === 404 && scope === "file") {
        setError("That file is no longer available. The file list has been refreshed.");
        await loadFiles({ quiet: true });
        return;
      }
      if (previewError.status === 409) {
        setError("The deletion impact changed. Review the impact again before confirming.");
        void loadFiles({ quiet: true });
      } else {
        setError(previewError.message || "The deletion impact could not be checked.");
      }
      if ([401, 403].includes(previewError.status)) {
        setFiles([]);
        onAccessLost(previewError);
      }
    } finally {
      if (generation === generationRef.current) setBusy("");
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }

  async function confirmDeletion() {
    if (!preview || !confirmed || busy) return;
    const { scope, file, impact } = preview;
    const path = scope === "all_data"
      ? "/v1/pilot/deletion/all-data/confirm"
      : `/v1/pilot/deletion/files/${encodeURIComponent(file.file_id)}/confirm`;
    const { controller, generation } = beginRequest("confirm");
    setBusy("confirm");
    setError("");
    try {
      const response = await fetch(path, {
        method: "POST", credentials: "same-origin", cache: "no-store", signal: controller.signal,
        headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: JSON.stringify({ confirmation_generation: impact.confirmation_generation }),
      });
      if (response.status === 409) {
        const staleError = Object.assign(new Error("The deletion impact changed. Review the impact again before confirming."), { status: 409 });
        throw staleError;
      }
      if (!response.ok) await readApiJson(response, (status) => status === 403
        ? "Deletion access is no longer available."
        : status === 404
          ? "The selected file is no longer available."
          : "The deletion request could not be confirmed.");
      if (generation !== generationRef.current) return;
      clearPreview();
      setMessage(scope === "all_data" ? "All-data deletion was accepted. Current views are being refreshed." : "File deletion was accepted. Current views are being refreshed.");
      setFiles((current) => scope === "all_data" ? [] : current.filter((item) => item.file_id !== file.file_id));
      await onDeletionComplete();
      await loadFiles();
    } catch (confirmError) {
      if (confirmError.name === "AbortError" || generation !== generationRef.current) return;
      clearPreview();
      if (confirmError.status === 404 && scope === "file") {
        setError("That file is no longer available. The file list has been refreshed.");
        await loadFiles({ quiet: true });
        return;
      }
      if (confirmError.status === 409) {
        setError("The deletion impact changed. Review the impact again before confirming.");
        void loadFiles({ quiet: true });
      } else {
        setError(confirmError.message || "The deletion request could not be confirmed.");
      }
      if ([401, 403].includes(confirmError.status)) {
        setFiles([]);
        onAccessLost(confirmError);
      }
    } finally {
      if (generation === generationRef.current) setBusy("");
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }

  return <section className="e103-deletion-panel" aria-labelledby="e103-deletion-heading">
    <div className="e103-deletion-heading">
      <div><h3 id="e103-deletion-heading">Delete pilot data</h3>
        <p>Review the server-calculated impact for your issued account before confirming. Retained imports are shown separately.</p></div>
      <button className="button button-secondary" type="button" onClick={() => void loadFiles()} disabled={busy !== ""}>Refresh files</button>
    </div>
    <p className="e103-deletion-message" role="status">{message}</p>
    {error && <p className="e103-deletion-error" role="alert">{error}</p>}
    <div className="e103-deletion-actions">
      {files.map((file) => <div className="e103-file-row" key={file.file_id}>
        <span>{file.display_name || "Imported file"}</span>
        <button className="button button-secondary" type="button" onClick={() => void previewDeletion("file", file)} disabled={busy !== ""}>
          {busy === "preview" && preview?.file?.file_id === file.file_id ? "Checking impact…" : "Review file deletion"}
        </button>
      </div>)}
      <button className="button button-secondary" type="button" onClick={() => void previewDeletion("all_data")} disabled={busy !== ""}>
        {busy === "preview" && preview?.scope === "all_data" ? "Checking impact…" : "Review all-data deletion"}
      </button>
    </div>
    {preview && <div className="e103-impact" aria-labelledby="e103-impact-heading">
      <h4 id="e103-impact-heading">{preview.scope === "all_data" ? "All-data deletion impact" : `File deletion impact · ${preview.file.display_name || "Imported file"}`}</h4>
      <dl className="e103-impact-grid">{IMPACT_FIELDS.map(([field, label]) => <div key={field}>
        <dt>{label}</dt><dd>{preview.impact[field] ?? "Unknown"}</dd>
      </div>)}</dl>
      <label className="e103-confirm-choice"><input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} disabled={busy !== ""} />
        <span>I understand the impact shown above and want to confirm this deletion.</span>
      </label>
      <button className="button e103-confirm-button" type="button" onClick={() => void confirmDeletion()} disabled={!confirmed || busy !== ""}>
        {busy === "confirm" ? "Confirming…" : "Confirm deletion"}
      </button>
    </div>}
  </section>;
}
