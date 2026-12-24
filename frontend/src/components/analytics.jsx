import React, { useRef, useState } from "react";

const metricLabels = {
  N: "Population denominator", K: "Observed category count", known_coverage_percent: "Known coverage",
  category_count: "Category count", category_share_percent: "Category share",
  category_status_count: "Category status count", undated_units: "Unknown-time units",
};
const metricUnits = {
  N: "analysis units", K: "analysis units", known_coverage_percent: "percent", category_count: "analysis units",
  category_share_percent: "percent", category_status_count: "analysis units", undated_units: "analysis units",
};

export default function AnalyticsExplorer() {
  const [token, setToken] = useState("");
  const [metric, setMetric] = useState("");
  const [dimension, setDimension] = useState("");
  const [data, setData] = useState(null);
  const [unfilteredHashes, setUnfilteredHashes] = useState(null);
  const [hashCheck, setHashCheck] = useState("Not checked");
  const [state, setState] = useState("Enter the dedicated analytics token to load the approved aggregate.");
  const [busy, setBusy] = useState(false);
  const [choices, setChoices] = useState([]);
  const requestVersion = useRef(0);
  const activeRequest = useRef(null);
  const metrics = [...new Set((choices.length ? choices : data?.metrics || []).map((row) => row.metric_id))];
  const dimensions = [...new Set((choices.length ? choices : data?.metrics || []).filter((row) => !metric || row.metric_id === metric).map((row) => row.dimension_id))];
  function invalidateRequest() {
    requestVersion.current += 1;
    activeRequest.current?.abort();
    activeRequest.current = null;
    setBusy(false);
  }
  async function load(nextMetric = metric, nextDimension = dimension) {
    if (!token) { setState("Enter the dedicated analytics token."); return; }
    invalidateRequest();
    const version = requestVersion.current;
    const controller = new AbortController();
    activeRequest.current = controller;
    setBusy(true); setState("Loading the current aggregate…");
    const query = new URLSearchParams();
    if (nextMetric) query.set("metric_id", nextMetric);
    if (nextDimension) query.set("dimension_id", nextDimension);
    try {
      const response = await fetch(`/v1/analytics/current${query.size ? `?${query}` : ""}`, {
        headers: { Authorization: `Bearer ${token}`, Accept: "application/json" },
        cache: "no-store", credentials: "same-origin", signal: controller.signal,
      });
      if (!response.ok) throw new Error(response.status === 401 || response.status === 403 ? "Analytics access was not authorized." : response.status === 422 ? "That metric or dimension is not supported by the current profile." : "Current aggregate is unavailable.");
      const result = await response.json();
      if (version !== requestVersion.current) return;
      if (!nextMetric && !nextDimension) {
        setUnfilteredHashes({ manifest: result.m4_manifest_sha256, aggregate: result.aggregate_sha256 });
        setHashCheck("Baseline loaded"); setChoices(result.metrics);
      } else {
        if (!unfilteredHashes) throw new Error("Load the unfiltered aggregate first to verify manifest and aggregate hashes.");
        const same = unfilteredHashes.manifest === result.m4_manifest_sha256 && unfilteredHashes.aggregate === result.aggregate_sha256;
        if (!same) throw new Error("Filtered result hash mismatch. Result cleared for safety.");
        setHashCheck("Verified against the unfiltered current aggregate");
      }
      setData(result); setState("Current approved aggregate loaded.");
    } catch (error) {
      if (version !== requestVersion.current || error.name === "AbortError") return;
      setData(null); setState(error.message || "Aggregate request failed.");
    } finally {
      if (version === requestVersion.current) { activeRequest.current = null; setBusy(false); }
    }
  }
  const field = (label, value) => <div className="analytics-field" key={label}><dt>{label}</dt><dd>{value ?? "Unavailable"}</dd></div>;
  return <section className="analytics-explorer" aria-labelledby="analytics-heading">
    <div><p className="eyebrow">Synthetic aggregate · separate analytics access</p><h2 id="analytics-heading">Aggregate exploration</h2>
      <p className="support-note">Read-only metrics from the accepted current manifest. This view is separate from personal snapshots and evidence.</p></div>
    <form className="analytics-controls" onSubmit={(event) => { event.preventDefault(); load(); }}>
      <label htmlFor="analytics-token">Analytics token <span className="hint">separate from personal access; held in page memory only</span></label>
      <input id="analytics-token" type="password" autoComplete="off" value={token} onChange={(event) => { invalidateRequest(); setToken(event.target.value); setMetric(""); setDimension(""); setData(null); setChoices([]); setUnfilteredHashes(null); setHashCheck("Not checked"); setState("Token changed. Filters and results cleared; refresh to load this analytics principal."); }} />
      <div className="form-row"><div><label htmlFor="analytics-metric">Metric</label><select id="analytics-metric" value={metric} onChange={(event) => { setMetric(event.target.value); setDimension(""); load(event.target.value, ""); }}><option value="">All approved metrics</option>{metrics.map((id) => <option key={id} value={id}>{metricLabels[id] || id}</option>)}</select></div>
      <div><label htmlFor="analytics-dimension">Dimension</label><select id="analytics-dimension" value={dimension} onChange={(event) => { setDimension(event.target.value); load(metric, event.target.value); }}><option value="">All approved dimensions</option>{dimensions.map((id) => <option key={id} value={id}>{id}</option>)}</select></div></div>
      <button className="button button-primary" type="submit" disabled={busy}>{busy ? "Loading…" : "Refresh aggregate"}</button>
      <button className="button button-secondary" type="button" onClick={() => { invalidateRequest(); setToken(""); setMetric(""); setDimension(""); setData(null); setChoices([]); setUnfilteredHashes(null); setHashCheck("Not checked"); setState("Analytics access cleared."); }}>Clear analytics access</button>
    </form>
    <p className="live-status" role="status" aria-live="polite">{state}</p>
    {data && <><dl className="analytics-meta">
      {field("Aggregate state", data.status)}{field("Population profile", data.profile)}{field("Profile version", data.profile_version)}
      {field("Source", data.source)}{field("Source version", data.source_revision)}{field("Contract", data.contract_version)}
      {field("Rights manifest", data.rights_manifest_version)}{field("M4 manifest SHA-256", data.m4_manifest_sha256)}{field("Aggregate SHA-256", data.aggregate_sha256)}{field("Selected-filter hash check", hashCheck)}
    </dl>{data.metrics.length === 0 ? <p className="analytics-empty" role="status">No aggregate rows match the selected filters.</p> : <div className="analytics-results" aria-live="polite">{data.metrics.map((row, index) => <article className="analytics-metric" key={`${row.metric_id}-${row.dimension_id}-${index}`}>
      <h3>{metricLabels[row.metric_id] || row.metric_id}</h3><p className="analytics-value">{row.metric_id === "undated_units" ? "Unavailable" : row.value_state === "observed" || row.value_state === "observed_zero" ? row.value : row.value_state === "suppressed" ? "Suppressed" : "No data"}</p>
      <dl>{field("State", row.value_state)}{field("Unit", metricUnits[row.metric_id] || "Unavailable")}{field("Dimension", row.dimension_id)}{field("Period", row.metric_id === "undated_units" ? "Unavailable · unknown time" : `${row.period_start_utc} – ${row.period_end_utc}`)}{field("Numerator", row.metric_id === "undated_units" ? "Unavailable" : row.numerator)}{field("Denominator", row.metric_id === "undated_units" ? "Unavailable" : row.denominator)}</dl>
      {row.metric_id === "undated_units" ? <p className="support-note">Unknown-time values are unavailable for dated exploration.</p> : null}
    </article>)}</div>}</>}
  </section>;
}
