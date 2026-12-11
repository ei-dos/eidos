import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import "./app.js";

const axes = [
  ["interest_topics", "Collector", "Raven", "M20 37 Q24 13 42 18 L62 8 56 25 Q52 36 43 41 L31 38 23 47Z"],
  ["inquiry_depth", "Explorer", "Fox", "M15 42 Q12 25 25 20 L20 9 34 16 Q47 13 56 21 L67 11 64 27 Q61 43 46 43 L38 38 29 49Z"],
  ["preferences", "Connoisseur", "Cat", "M20 48 L22 23 31 31 42 31 52 20 59 46 Q45 56 31 50Z"],
  ["aesthetics_expression", "Creator", "Peacock", "M42 45 Q35 33 19 28 Q23 16 37 24 Q32 10 45 8 Q56 15 49 26 Q65 14 68 29 Q59 43 47 47 L47 57 38 57Z"],
  ["core_values", "Guardian", "Lion", "M18 39 Q13 29 22 22 L18 16 28 18 34 12 39 19 48 15 48 23 Q60 28 54 39 L50 48 45 42 39 50 33 42 26 48Z"],
  ["decision_criteria", "Balancer", "Elephant", "M18 29 Q22 17 40 20 L52 25 60 20 58 34 Q55 43 45 42 L45 56 38 56 36 43 27 42 24 54 18 54Z"],
  ["goals_aspirations", "Navigator", "Sea turtle", "M12 33 Q20 17 39 20 Q55 19 65 33 L53 38 47 50 39 42 29 51 25 39Z"],
  ["motivation_drivers", "Driver", "Horse", "M17 42 L19 32 35 29 43 18 54 20 62 14 59 27 52 33 49 48 44 48 43 36 32 37 28 49 23 49 24 37Z"],
  ["thinking_style", "Thinker", "Owl", "M19 46 Q15 31 24 21 L19 14 31 18 Q39 11 47 18 L59 14 54 23 Q63 34 56 46 L46 42 40 49 33 42Z"],
  ["emotional_responses", "Resonator", "Deer", "M16 43 Q17 27 33 26 L28 13 20 8 M29 17 L34 8 M34 28 Q46 20 54 28 L63 15 71 12 66 21 72 25 59 31 57 46 50 42 43 51 36 43 27 50Z"],
  ["behavior_patterns", "Shaper", "Squirrel", "M24 46 Q16 34 27 30 Q38 25 42 37 L38 48 30 50 29 43 M42 34 Q51 14 64 23 Q73 32 61 40 Q54 44 48 36 M24 31 Q16 23 23 18"],
  ["relationship_style", "Connector", "Wolf", "M17 41 Q15 27 28 24 L26 12 38 20 49 20 61 11 58 26 Q64 39 50 43 L44 51 38 44 30 50 27 41Z"],
];
const moonDust = Array.from({ length: 1450 }, (_, index) => {
  const z = 1 - 2 * (index + 0.5) / 1450;
  const angle = index * 2.399963229728653;
  const radius = 109 * Math.sqrt(1 - z * z);
  return { x: 140 + Math.cos(angle) * radius, y: 140 + Math.sin(angle) * radius,
    r: index % 53 === 0 ? 1.1 : 0.35 + (index % 7) * 0.045,
    opacity: 0.15 + 0.6 * ((z + 1) / 2) };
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
    <p className="detail-note">Exact source evidence appears only after you request it from an observed cell.</p>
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
  return <><g aria-hidden="true">{moonDust.map((point, index) => <circle className="moon-dust" key={index} cx={point.x} cy={point.y} r={point.r} opacity={point.opacity} />)}</g>{markers.map((point) => <circle key={point.slotId} className={point.brightness == null ? "sphere-slot sphere-slot-inactive" : "sphere-slot"} cx={point.cx} cy={point.cy} r={point.radius} fillOpacity={point.opacity} data-slot-id={point.slotId} data-brightness={point.brightness ?? ""} data-coordinates={point.coordinates.join(",")}><title>{point.brightness == null ? `${point.slotId}; no active observations` : `${point.slotId}; brightness ${point.brightness.toFixed(4)}`}</title></circle>)}</>;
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
