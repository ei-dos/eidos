import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import AnalyticsExplorer from "./components/analytics.jsx";
import EvidenceExplorer from "./components/evidence-explorer.jsx";
import { openCurrentCellEvidence } from "./moonphase/current-evidence.js";
import "./legacy/controller.js";

const axes = [
  ["interest_topics", "Collector", "Raven", "M7 41 L18 38 Q24 27 39 27 L45 20 Q52 16 58 20 L63 17 L64 23 L77 27 L64 29 Q61 41 48 43 L44 55 L39 55 L39 44 L31 45 L26 55 L21 55 L23 44 L12 48Z"],
  ["inquiry_depth", "Explorer", "Fox", "M9 41 Q15 33 25 32 L34 28 L38 17 L34 9 L46 18 L57 9 L57 22 L71 27 L79 33 L65 37 L57 42 L50 54 L44 54 L46 42 L33 44 L27 54 L21 54 L23 43 L13 49Z"],
  ["preferences", "Connoisseur", "Cat", "M15 51 Q10 45 14 36 L20 31 L21 17 L31 25 Q38 21 45 25 L55 15 L58 33 Q67 38 64 49 L58 54 L33 54 Q26 58 20 54 Q10 59 8 52 L10 46Z"],
  ["aesthetics_expression", "Creator", "Peacock", "M40 51 Q25 52 11 45 Q19 42 27 38 Q12 37 7 27 Q20 30 29 31 Q14 23 15 13 Q29 21 36 25 Q29 13 37 7 Q45 20 45 25 Q50 11 59 8 Q61 22 55 30 Q67 21 74 23 Q69 36 57 39 Q69 39 76 47 Q60 51 48 49 L50 57 L42 57 L43 43 Q38 37 35 33Z"],
  ["core_values", "Guardian", "Lion", "M10 39 Q8 29 17 25 L18 16 L28 18 L35 10 L43 17 L54 13 L56 24 Q67 28 67 41 L61 47 L57 42 L51 52 L45 52 L46 42 L36 44 L33 54 L27 54 L27 44 L18 48 L15 54 L11 54 L12 43Z"],
  ["decision_criteria", "Balancer", "Elephant", "M8 36 Q9 20 27 18 L47 19 Q58 17 67 24 L74 22 Q75 31 68 35 L68 48 Q69 54 76 52 L77 58 Q65 60 63 49 L58 43 L55 55 L48 55 L47 43 L31 43 L29 55 L22 55 L22 43 L15 50 L11 49Z"],
  ["goals_aspirations", "Navigator", "Sea turtle", "M10 32 L2 23 L20 26 Q26 15 42 16 Q59 17 65 27 L79 21 L72 33 L80 43 L62 39 Q58 49 43 50 Q25 49 20 39 L4 45Z"],
  ["motivation_drivers", "Driver", "Horse", "M8 37 L17 30 Q31 25 45 29 L52 18 L61 19 L67 13 L70 22 L78 27 L68 32 L62 40 L59 55 L53 55 L52 40 L38 39 L34 55 L28 55 L30 39 L18 43 L15 54 L10 54 L12 39 L4 46Z"],
  ["thinking_style", "Thinker", "Owl", "M19 45 Q12 34 19 24 L16 12 L29 20 Q39 13 49 20 L63 12 L60 24 Q68 34 61 45 L53 44 L48 54 L42 48 L37 54 L31 47 L23 48Z"],
  ["emotional_responses", "Resonator", "Deer", "M9 39 Q15 29 30 28 L31 17 L22 11 L13 14 L9 9 L20 7 L28 12 L29 4 L35 11 L41 4 L43 15 L37 22 L44 27 Q56 23 64 27 L73 20 L79 25 L68 33 L64 43 L61 56 L56 56 L55 43 L44 43 L40 56 L35 56 L36 43 L23 44 L19 55 L14 55 L15 43Z"],
  ["behavior_patterns", "Shaper", "Squirrel", "M13 48 Q10 38 22 34 L29 22 Q39 16 45 24 L43 31 Q50 30 53 36 Q61 28 55 18 Q51 9 61 8 Q77 15 77 31 Q75 45 60 47 L53 44 L50 54 L44 54 L44 44 L34 45 L30 55 L24 55 L25 45 L19 54 L14 53Z"],
  ["relationship_style", "Connector", "Wolf", "M7 40 Q13 31 27 30 L31 19 L27 9 L41 20 L53 17 L65 7 L65 23 L78 28 L72 35 L63 39 L59 54 L53 54 L53 42 L43 43 L39 55 L33 55 L32 43 L19 46 L15 55 L9 55 L11 42Z"],
];
const moonDust = Array.from({ length: 3600 }, (_, index) => {
  const z = 1 - 2 * (index + 0.5) / 3600;
  const angle = index * 2.399963229728653;
  const radius = 124 * Math.sqrt(1 - z * z);
  return { x: 140 + Math.cos(angle) * radius, y: 140 + Math.sin(angle) * radius,
    r: index % 71 === 0 ? 1.25 : 0.38 + (index % 9) * 0.05,
    opacity: 0.28 + 0.62 * ((z + 1) / 2) };
});

function silhouettePoints(pathData) {
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("2d");
  if (!context) return [];
  const path = new Path2D(pathData);
  const points = [];
  for (let row = 5; row < 59; row += 2.3) {
    for (let col = 8; col < 77; col += 2.3) {
      const x = col + Math.sin(col * 2.3 + row) * 0.32;
      const y = row + Math.cos(row * 1.7 + col) * 0.32;
      if (context.isPointInPath(path, x, y)) points.push([x, y]);
    }
  }
  return points;
}
const animalPoints = new Map(axes.map((axis) => [axis[0], silhouettePoints(axis[3])]));

function AxisGlyph({ id, shape }) {
  return <svg className="axis-glyph" viewBox="0 0 84 64" aria-hidden="true" focusable="false">
    <path d={shape} fill="none" stroke="currentColor" strokeWidth=".75" opacity=".72" />
    {animalPoints.get(id).map(([x, y], index) => <circle key={index} cx={x} cy={y} r={index % 11 === 0 ? .8 : .48} />)}
  </svg>;
}

function AxisDetail() {
  const [detail, setDetail] = useState({ id: null, projected: false, cells: [] });
  useEffect(() => {
    const target = document.querySelector("#axis-detail");
    const update = (event) => setDetail(event.detail);
    target.addEventListener("axis:detail", update);
    return () => target.removeEventListener("axis:detail", update);
  }, []);
  const axis = axes.find(([id]) => id === detail.id);
  return <>
    <p className="eyebrow">Selected archetype</p>
    <h3>{axis ? `${axis[2]} · ${axis[1]}` : "Choose an archetype"}</h3>
    {axis && <div className="detail-animal"><AxisGlyph id={axis[0]} shape={axis[3]} /></div>}
    <p className="detail-state">{!detail.projected ? "Unknown until a date range is projected." : detail.cells.length ? `${detail.cells.length} observed cell${detail.cells.length === 1 ? "" : "s"} in the selected period.` : "Unobserved in the selected period."}</p>
    {detail.projected && <p className="detail-counts">{detail.activeCount} mapped · {detail.unknownTimeCount} unknown-time · {detail.unassignedCount} unassigned</p>}
    {axis && detail.cells.length === 1 && <button className="button button-secondary detail-evidence-button" type="button" onClick={() => document.querySelector("#axis-detail").dispatchEvent(new CustomEvent("axis:request-evidence", { detail: { slotId: detail.cells[0].slot_id } }))}>Request evidence</button>}
    <p className="detail-note">Exact source evidence appears only after an explicit request.</p>
  </>;
}

function MoonParticles() {
  const [markers, setMarkers] = useState([]);
  useEffect(() => {
    const target = document.querySelector("#sphere-slots");
    const update = (event) => setMarkers(event.detail);
    target.addEventListener("sphere:update", update);
    return () => target.removeEventListener("sphere:update", update);
  }, []);
  return <><g aria-hidden="true">{moonDust.map((point, index) => <circle className="moon-dust" key={index} cx={point.x} cy={point.y} r={point.r} opacity={point.opacity} />)}</g>{markers.map((point) => <g key={point.slotId} className="sphere-slot-target" role="button" tabIndex={0} aria-label={`Request direct evidence for ${point.label}`} onClick={() => openCurrentCellEvidence(point.slotId)} onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); openCurrentCellEvidence(point.slotId); } }}><circle className={point.brightness == null ? "sphere-slot sphere-slot-inactive" : "sphere-slot"} cx={point.cx} cy={point.cy} r={point.radius} fillOpacity={point.opacity} data-slot-id={point.slotId} data-brightness={point.brightness ?? ""} data-coordinates={point.coordinates.join(",")}><title>{point.brightness == null ? `${point.label}; no active observations` : `${point.label}; brightness ${point.brightness.toFixed(4)}`}</title></circle></g>)}</>;
}

function BatchStatusPanel() {
  const [status, setStatus] = useState(null);
  const [message, setMessage] = useState("Enter an authorized token and refresh.");
  useEffect(() => {
    const target = document.querySelector("#batch-status");
    const update = (event) => { setStatus(event.detail); setMessage(""); };
    const updateMessage = (event) => { setStatus(null); setMessage(event.detail); };
    target.addEventListener("batch:status", update);
    target.addEventListener("batch:message", updateMessage);
    return () => { target.removeEventListener("batch:status", update); target.removeEventListener("batch:message", updateMessage); };
  }, []);
  if (!status) return <div className="request-status-empty"><dt>Batch status</dt><dd>{message}</dd></div>;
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

function SelectedEvidence() {
  const [selection, setSelection] = useState(null);
  useEffect(() => {
    const target = document.querySelector("#selected-evidence");
    const update = (event) => setSelection(event.detail);
    target.addEventListener("evidence:requested", update);
    const clear = () => setSelection(null);
    target.addEventListener("evidence:clear", clear);
    return () => { target.removeEventListener("evidence:requested", update); target.removeEventListener("evidence:clear", clear); };
  }, []);
  if (!selection) return null;
  const { result, slotId, context } = selection;
  return <section className="evidence-panel" aria-label={`Evidence for ${slotId}`}>
    <h3>{result.status === "unobserved" ? "Unobserved in selected period" : `Evidence · ${slotId}`}</h3>
    {result.status === "observed" && <div className="evidence-list">{(result.evidence || []).map((span) => <article className="evidence-item" key={span.evidence_id}>
      <p className="evidence-meta">Evidence {span.evidence_id} · offsets [{span.start_offset}, {span.end_offset}) · SHA-256 {span.text_sha256}</p>
      <blockquote className="evidence-quote">{span.exact_text}</blockquote>
      <button className="button button-secondary lineage-toggle" type="button" aria-label={`View metadata lineage for evidence ${span.evidence_id}`} aria-expanded="false" onClick={(event) => document.querySelector("#selected-evidence").dispatchEvent(new CustomEvent("evidence:lineage", { detail: { span, slotId, context, button: event.currentTarget } }))}>View snapshot lineage</button>
    </article>)}</div>}
  </section>;
}

function AxisNavigation() {
  const [selected, setSelected] = useState(null);
  return <>{axes.map(([id, name, animal, shape]) => <button className="axis-button" key={id} type="button" data-axis-id={id} aria-pressed={selected === id} onClick={(event) => {
    setSelected(id);
    document.querySelector("#axis-nav").dispatchEvent(new CustomEvent("axis-select", { detail: { id, label: `${animal} · ${name}`, button: event.currentTarget } }));
  }}><AxisGlyph id={id} shape={shape} /><span className="axis-animal">{animal}</span><span>{name}</span></button>)}</>;
}

createRoot(document.querySelector("#axis-nav")).render(<AxisNavigation />);
createRoot(document.querySelector("#axis-detail")).render(<AxisDetail />);
createRoot(document.querySelector("#sphere-slots")).render(<MoonParticles />);
createRoot(document.querySelector("#batch-status")).render(<BatchStatusPanel />);
createRoot(document.querySelector("#selected-evidence")).render(<SelectedEvidence />);
createRoot(document.querySelector("#analytics-app")).render(<AnalyticsExplorer />);
createRoot(document.querySelector("#evidence-explorer")).render(<EvidenceExplorer />);
