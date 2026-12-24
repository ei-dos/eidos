import React, { useEffect, useRef, useState } from "react";
import { readApiJson } from "../api/client.js";

function StatusFields({ status }) {
  const fields = [
    ["Latest run", status.run_id || "Unavailable"], ["Run state", status.run_state || "Unknown"],
    ["Stage", status.task_state || "Unknown"], ["Attempt", status.attempt ?? "Unavailable"],
    ["Publication", status.published === true ? `${status.published_run_id || "Published"} · attempt ${status.published_attempt ?? "unknown"}` : status.published === false ? "None" : "Unknown"],
    ["Lineage index", status.lineage_index || "Unknown"],
  ];
  if (status.artifact_sha256) fields.push(["Artifact SHA-256", status.artifact_sha256]);
  if (status.failed_task_id) fields.push(["Failed stage", status.failed_task_id]);
  if (status.reason) fields.push(["Availability reason", status.reason]);
  if (status.lineage_index_reason) fields.push(["Index status", status.lineage_index_reason]);
  const actions = (status.actions || []).filter((action) => ["retry", "rerun"].includes(action));
  fields.push(["Available actions", actions.join(" · ") || "None"]);
  for (const [action, reason] of Object.entries(status.unavailable_action_reasons || {})) fields.push([`${action} unavailable`, reason]);
  return <>{fields.map(([label, value]) => <div className="request-status-field" key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</>;
}

export default function BatchOperations() {
  const [token, setToken] = useState("");
  const [status, setStatus] = useState(null);
  const [message, setMessage] = useState("Enter an authorized token and refresh.");
  const [loading, setLoading] = useState(false);
  const pending = useRef(null);
  useEffect(() => () => pending.current?.abort(), []);
  function reset(nextToken = "") {
    pending.current?.abort();
    pending.current = null;
    setToken(nextToken);
    setStatus(null);
    setLoading(false);
    setMessage("Enter an authorized token and refresh.");
  }
  async function refresh(event) {
    event.preventDefault();
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    setStatus(null); setLoading(true); setMessage("Loading batch status…");
    try {
      const result = await readApiJson(await fetch("/v1/batch/operations", {
        headers: { Authorization: `Bearer ${token}`, Accept: "application/json" },
        cache: "no-store", credentials: "same-origin", signal: controller.signal,
      }), "Batch status unavailable.");
      if (pending.current === controller) setStatus(result);
    } catch (error) {
      if (pending.current !== controller || error.name === "AbortError") return;
      if (error.status === 401 || error.status === 403) { setToken(""); setMessage("Access was not authorized."); }
      else setMessage("Batch status unavailable.");
    } finally {
      if (pending.current === controller) { setLoading(false); pending.current = null; }
    }
  }
  return <details className="panel access-panel" id="batch-operations">
    <summary className="section-heading"><span><span className="eyebrow">Developer diagnostics</span><strong>Batch operations</strong></span></summary>
    <p className="support-note">Read-only operational status. Separate from personal Moonphase and evidence.</p>
    <form onSubmit={refresh} autoComplete="off"><label htmlFor="batch-token">Authorized operations token</label>
      <input id="batch-token" type="password" value={token} autoComplete="off" onChange={event => reset(event.target.value)} required/>
      <div className="actions"><button className="button button-secondary" id="batch-refresh" disabled={loading || !token}>Refresh batch status</button>
      <button className="button button-secondary" type="button" onClick={() => reset()}>Clear</button></div>
    </form>
    <dl id="batch-status" className="request-status" aria-live="polite" aria-atomic="true">{status ? <StatusFields status={status}/> : <div className="request-status-empty"><dt>Batch status</dt><dd>{message}</dd></div>}</dl>
  </details>;
}
