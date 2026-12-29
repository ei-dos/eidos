import React, { useEffect, useMemo, useState } from "react";
import { getApprovedMoonphaseGeometry, openCurrentCellEvidence } from "./current-evidence.js";
import { allAxisIds, toggleAxisSelection, toggleAllAxes, emptySlotPath, buildMoonphaseMarkers, displaySlotLabel, isSlotOnAxis, orderedProfileAxisIds, partitionMoonphaseMarkers, updateApprovedSlotCoordinates, updateKnownSlotCoordinates } from "./view.js";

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

function AxisDetail({ detail, profile, animalDetail, onRequest }) {
  const axis = axes.find(([id]) => id === detail.id);
  const observed = Boolean(detail.projected && detail.cells.length);
  const personal = axis && animalDetail?.state === "result" ? animalDetail.response.summary : null;
  return <>
    <p className="eyebrow">{axis ? "Your reflection" : "Your Moonphase"}</p>
    <h3>{axis ? `${profile?.animal || axis[2]} · ${profile?.name || axis[1]}` : "A moon of your own"}</h3>
    {axis && <div className="detail-animal"><AxisGlyph id={axis[0]} shape={axis[3]} /></div>}
    <div className="reflection-copy">
      {!detail.projected ? <p>Sign in to explore your Moonphase.</p>
        : !axis ? <p>Choose an animal to discover a different perspective on your conversations.</p>
        : personal ? <p>{personal}</p>
        : !observed ? <p>No evidence has been observed in this period. That does not mean this value is absent from you.</p>
        : <><p>Your recorded conversations contain evidence for this perspective.</p>
          {profile?.perspective && <p className="reflection-perspective">{profile.perspective}</p>}</>}
    </div>
    {axis && observed && !personal && <button className="button button-secondary animal-detail-request" type="button" aria-label="Request optional animal detail" onClick={() => onRequest(axis[0])}>Read my reflection</button>}
    {axis && animalDetail?.state === "pending" && <p className="reflection-status" role="status">Looking for the words behind this light…</p>}
    {axis && animalDetail?.state === "error" && <p className="reflection-status animal-detail-error" role="alert">{animalDetail.message}</p>}
    {axis && detail.projected && <details className="reflection-evidence" key={axis[0]}>
      <summary>Evidence &amp; coverage</summary>
      <p className="detail-counts">{detail.cells.length} observed cells in the selected period.</p>
      {profile && Number.isInteger(profile.observation_count) && <p className="detail-counts">{profile.observation_count} observations in this snapshot.</p>}
      {animalDetail?.state === "result" && <section className="animal-detail-result" aria-label="Supporting evidence">
        <p><strong>Detail status:</strong> {animalDetail.response.status.replaceAll("_", " ")}</p>
        <p><strong>Period:</strong> {animalDetail.response.period.start_utc} – {animalDetail.response.period.end_utc}</p>
        <p><strong>Uncertainty:</strong> {animalDetail.response.uncertainty.replaceAll("_", " ")}</p>
        {animalDetail.response.claims.length > 0 && <ul>{animalDetail.response.claims.map((claim, index) => <li key={`${index}-${claim.text}`}>
          {claim.text}{claim.evidence.length > 0 && <ul>{claim.evidence.map((reference) => <li key={reference.evidence_id}>Evidence reference: {reference.evidence_id}</li>)}</ul>}
        </li>)}</ul>}
        <p className="detail-note">Original source text remains behind the explicit evidence request.</p>
      </section>}
      {detail.cells.length === 1 && <button className="button button-secondary detail-evidence-button" type="button" onClick={() => openCurrentCellEvidence(detail.cells[0].slot_id)}>View original evidence</button>}
      {observed && <p className="detail-note">Select a light to explore its supporting conversation.</p>}
    </details>}
  </>;
}

function MoonParticles({ markers, interactive = true }) {
  // Only authorized observed cells emit light. The fixed catalog geometry is
  // retained for coordinates/focus, but decorative dust and inactive fills
  // must not obscure the actual personal result.
  const { activeSvgTargets } = useMemo(() => partitionMoonphaseMarkers(markers.filter(point => point.emphasized)), [markers]);
  return <>
  <g className="sphere-halo-layer" aria-hidden="true" pointerEvents="none">
    {activeSvgTargets.filter(point => point.emphasized && point.brightness > 0).map(point =>
      <circle key={point.slotId} className="sphere-slot-halo" cx={point.cx} cy={point.cy} r="4.0"
        fill="url(#moonphase-slot-glow)" fillOpacity={point.opacity}/>)}
  </g>
  {activeSvgTargets.map((point) => {
    const active = point.brightness != null;
    const classes = ["sphere-slot-target", !active && "sphere-slot-dim", !point.emphasized && "sphere-slot-axis-muted"].filter(Boolean).join(" ");
    return <g key={point.slotId} className={classes} data-axis-emphasized={point.emphasized ? "true" : "false"}
      role={active && interactive ? "button" : undefined} tabIndex={active && interactive ? 0 : undefined}
      aria-label={active && interactive ? `Request direct evidence for ${point.label}` : undefined}
      aria-hidden={active && interactive ? undefined : "true"}
      onClick={active && interactive ? () => openCurrentCellEvidence(point.slotId) : undefined}
      onKeyDown={active && interactive ? (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); openCurrentCellEvidence(point.slotId); } } : undefined}>
      <circle className={`${active ? "sphere-slot" : "sphere-slot sphere-slot-inactive"}${point.emphasized ? " sphere-slot-axis-focused" : ""}`} cx={point.cx} cy={point.cy} r="1.28" fillOpacity={point.opacity}
        data-slot-id={point.slotId} data-brightness={point.brightness ?? ""} data-coordinates={point.coordinates.join(",")}>
        <title>{active ? `${point.label}; brightness ${point.brightness}` : `${point.label}; no active observations`}</title>
      </circle>
    </g>;
  })}</>;
}

function AxisNavigation({ selected, toggleAxis, toggleAll, profiles }) {
  const allOn = allAxisIds().every(id => selected.includes(id));
  return <><button className="button button-secondary axis-overview-button" type="button" aria-pressed={allOn} onClick={toggleAll}>Full Moonphase <span className="axis-toggle-label">{allOn ? "Turn all off" : "Turn all on"}</span></button>{profiles.map((profile, index) => {
    const [id, fallbackName, fallbackAnimal, shape] = axes.find(([axisId]) => axisId === profile.axis_id);
    return <button className="axis-button" key={id} type="button" data-axis-id={id} aria-pressed={selected.includes(id)} onClick={() => toggleAxis(id)}><span className="axis-rank">{profile.active_cell_count > 0 ? String(index + 1).padStart(2, "0") : "–"}</span><AxisGlyph id={id} shape={shape} /><span className="axis-animal">{profile.animal || fallbackAnimal}</span><span className="axis-ego">{profile.name || fallbackName}</span>
      {Number.isInteger(profile.active_cell_count) && <span className="axis-profile-count">{profile.active_cell_count} active</span>}
    </button>;
  })}</>;
}

const count = (value) => Number.isInteger(value) && value >= 0 ? value.toLocaleString() : "Unavailable";
const decimal = (value, digits = 4) => typeof value === "number" && Number.isFinite(value) ? value.toFixed(digits) : "Unavailable";

function SnapshotSummary({ snapshot }) {
  if (!snapshot) return null;
  const fields = [
    ["Snapshot state", snapshot.status],
    ["Mapped active cells", count(snapshot.active_cell_count)],
    ["Unknown-time observations", count(snapshot.unknown_time_observation_count) + " · outside the dated interval"],
    ["Unassigned observations", count(snapshot.unassigned_count)],
    ["Timezone", snapshot.timezone_name || "Unavailable"],
    ["Date window · half-open UTC", snapshot.start_utc + " → " + snapshot.end_utc],
  ];
  return <details className="snapshot-provenance"><summary>Data coverage</summary>
    <div className="snapshot-provenance-fields">{fields.map(([label, value]) =>
      <dl className="metric" key={label}><dt>{label}</dt><dd>{value}</dd></dl>)}</div>
  </details>;
}

function CellList({ cells, selectedAxis, projected }) {
  if (!projected) return <p className="empty-state">Choose a visible conversation and time to load the current Moonphase.</p>;
  if (!cells.length) return <p className="empty-state">{selectedAxis ? "Unobserved in selected period." : "This date range has no active cells."}</p>;
  return <>{cells.map((cell) => <article className="cell-card" key={cell.slot_id}>
    <div className="cell-top"><div><h3>{displaySlotLabel(cell.slot_id)}</h3><p className="slot-id">Observed in selected period</p></div>
      <span className="pill">{count(cell.observation_count)} observations</span></div>
    <div className="cell-values">{[["X coordinate", cell.coordinates?.[0]], ["Y coordinate", cell.coordinates?.[1]], ["Z coordinate", cell.coordinates?.[2]], ["Display brightness", cell.display_brightness], ["Aggregated brightness · raw", cell.brightness], ["Frequency", cell.frequency]].map(([name, value]) =>
      <div className="cell-value" key={name}><span>{name}</span><strong>{name === "Display brightness" ? (Number.isInteger(value) && value >= 0 && value <= 99 ? `${value} / 99` : "Unavailable") : decimal(value, name.endsWith("coordinate") ? 3 : 4)}</strong></div>)}</div>
    <div className="actions"><button type="button" className="button button-secondary" data-slot-id={cell.slot_id} aria-label={`Request direct evidence for ${displaySlotLabel(cell.slot_id)}`} onClick={() => openCurrentCellEvidence(cell.slot_id)}>Request evidence</button></div>
  </article>)}</>;
}

export default function MoonphasePanel() {
  const [snapshot, setSnapshot] = useState(null);
  const [geometryState, setGeometryState] = useState(() => getApprovedMoonphaseGeometry());
  const [screen, setScreen] = useState(() => document.documentElement.dataset.screen || "moonphase");
  useEffect(() => {
    const listener = event => setScreen(event.detail?.screen || "moonphase");
    document.addEventListener("eidos:screen-changed", listener);
    return () => document.removeEventListener("eidos:screen-changed", listener);
  }, []);
  const [selectedAxes, setSelectedAxes] = useState(allAxisIds);
  const displayAxes = screen === "moonphase" ? null : selectedAxes;
  const [selectedAxis, setSelectedAxis] = useState(null);
  const [message, setMessage] = useState("Choose a conversation and time to load the current Moonphase.");
  const [animalDetail, setAnimalDetail] = useState(null);
  useEffect(() => {
    const geometry = (event) => setGeometryState(event.detail);
    const publish = (event) => {
      if (!event.detail || !Array.isArray(event.detail.cell_states)) return;
      setSnapshot(event.detail);
      setAnimalDetail(null);
      setMessage(event.detail.status === "empty" ? "The current Moonphase has no active observations in this period." : "Current server-authorized Moonphase loaded.");
    };
    const clear = (event) => {
      setSnapshot(null);
      setAnimalDetail(null);
      setMessage(event.detail?.message || "Choose a conversation and time to load the current Moonphase.");
    };
    const detail = (event) => {
      if (!event.detail || event.detail.state === "cleared") setAnimalDetail(null);
      else setAnimalDetail(event.detail);
    };
    document.addEventListener("eidos:approved-moonphase-geometry", geometry);
    document.addEventListener("eidos:visible-moonphase", publish);
    document.addEventListener("eidos:clear-visible-moonphase", clear);
    document.addEventListener("eidos:animal-detail-result", detail);
    return () => {
      document.removeEventListener("eidos:approved-moonphase-geometry", geometry);
      document.removeEventListener("eidos:visible-moonphase", publish);
      document.removeEventListener("eidos:clear-visible-moonphase", clear);
      document.removeEventListener("eidos:animal-detail-result", detail);
    };
  }, []);
  const profileAxisIds = orderedProfileAxisIds(snapshot?.profiles);
  const profiles = useMemo(() => profileAxisIds.map((axisId) => snapshot?.profiles?.find((profile) => profile.axis_id === axisId) || { axis_id: axisId }), [snapshot, profileAxisIds]);
  const selectedProfile = profiles.find((profile) => profile.axis_id === selectedAxis);
  const { cells, markers, geometryMatches } = useMemo(() => {
    const knownSlots = new Map();
    const geometry = geometryState?.geometry;
    if (!snapshot) {
      const geometryVersion = updateApprovedSlotCoordinates(knownSlots, null, geometry);
      const geometryMatches = geometryVersion === geometry?.geometry_version;
      return { cells: [], markers: geometryMatches ? buildMoonphaseMarkers(knownSlots, [], displayAxes).markers : [], geometryMatches };
    }
    const sameGeometry = geometry?.geometry_version === snapshot.geometry_version && geometry?.map_version === snapshot.map_version;
    const geometryVersion = sameGeometry ? updateApprovedSlotCoordinates(knownSlots, null, geometry) : null;
    const matches = geometryVersion === snapshot.geometry_version;
    if (!matches) updateKnownSlotCoordinates(knownSlots, null, snapshot);
    const observed = snapshot.cell_states.filter((cell) => Number.isInteger(cell.observation_count) && cell.observation_count > 0);
    const cells = observed.filter(cell => isSlotOnAxis(cell.slot_id, selectedAxes));
    return { cells, markers: buildMoonphaseMarkers(knownSlots, observed, displayAxes).markers, geometryMatches: matches };
  }, [snapshot, selectedAxes, displayAxes, geometryState]);
  const emptyPath = useMemo(() => screen !== "moonphase" && selectedAxes.length === 0 ? emptySlotPath(markers) : "", [screen, selectedAxes, markers]);
  const detail = { id: selectedAxis, projected: Boolean(snapshot), cells: selectedAxis ? cells.filter(cell => isSlotOnAxis(cell.slot_id, selectedAxis)) : cells,
    activeCount: snapshot?.active_cell_count, unknownTimeCount: snapshot?.unknown_time_observation_count, unassignedCount: snapshot?.unassigned_count };
  const selectedAnimalDetail = animalDetail?.axisId === selectedAxis ? animalDetail : null;
  const focusAxis = (axisId) => {
    setSelectedAxis(axisId);
    setAnimalDetail(null);
    document.dispatchEvent(new CustomEvent("eidos:clear-animal-detail"));
  };
  const selectAxis = (axisId) => {
    const wasOn = selectedAxes.includes(axisId);
    setSelectedAxes(toggleAxisSelection(selectedAxes, axisId));
    if (!wasOn) focusAxis(axisId);
    else if (selectedAxis === axisId) focusAxis(null);
  };
  const selectAll = () => { setSelectedAxes(toggleAllAxes(selectedAxes)); focusAxis(null); };
  const requestAnimalDetail = (axisId) => document.dispatchEvent(new CustomEvent("eidos:request-animal-detail", { detail: { axisId } }));
  return <section id="moonphase" data-projected={Boolean(snapshot)} className="panel results-panel" aria-labelledby="results-heading">
    <div className="section-heading"><div><p className="eyebrow">Snapshot detail</p><h2 id="results-heading">Cells and evidence</h2></div>
      <span id="snapshot-status" className={snapshot && snapshot.status !== "empty" ? "pill" : "pill pill-muted"}>{!snapshot ? "Not projected" : snapshot.status === "empty" ? "Current range is empty" : "Current Moonphase"}</span></div>
    <p id="live-status" className="live-status" role="status" aria-live="polite">{message}</p>
    <section id="axis-detail" className="axis-detail" aria-live="polite"><AxisDetail detail={detail} profile={selectedProfile} animalDetail={selectedAnimalDetail} onRequest={requestAnimalDetail}/></section>
    <div id="summary" className="summary" hidden={!snapshot}><SnapshotSummary snapshot={snapshot}/></div>
    <nav className="axis-nav" id="axis-nav" aria-label="12 PDM axes"><AxisNavigation selected={selectedAxes} toggleAxis={selectAxis} toggleAll={selectAll} profiles={profiles}/></nav>
    <section className="sphere-section" aria-labelledby="sphere-heading">
      <h3 id="sphere-heading" className="visually-hidden">Moonphase</h3><div className="sphere-layout">
        <svg id="moonphase-sphere" className="moonphase-sphere" viewBox="0 0 280 280" role="img" aria-labelledby="sphere-title sphere-description">
          <title id="sphere-title">Moonphase fixed-slot sphere</title>
          <desc id="sphere-description">The sphere shows the approved API positions. Inactive positions do not emit light. Active opacity shows period display brightness; positions and base marker size stay fixed.</desc>
          <defs>
            <radialGradient id="moonphase-slot-glow">
              <stop offset="0%" stopColor="#fff2b5" stopOpacity=".70"/>
              <stop offset="32%" stopColor="#ffe181" stopOpacity=".48"/>
              <stop offset="62%" stopColor="#ffc85a" stopOpacity=".19"/>
              <stop offset="100%" stopColor="#ffc85a" stopOpacity="0"/>
            </radialGradient>
            <radialGradient id="moonphase-sphere-glow">
              <stop offset="80%" stopColor="#ffd16b" stopOpacity="0"/>
              <stop offset="89.2%" stopColor="#ffd16b" stopOpacity=".18"/>
              <stop offset="100%" stopColor="#ffd16b" stopOpacity="0"/>
            </radialGradient>
          </defs>
          {(screen === "moonphase" || selectedAxes.length > 0) && <circle className="sphere-halo" cx="140" cy="140" r="139" fill="url(#moonphase-sphere-glow)" aria-hidden="true" pointerEvents="none"/>}
          <circle className="sphere-body" cx="140" cy="140" r="124"/>
          {emptyPath && <path className="empty-slot-grid" d={emptyPath} fill="none" strokeLinecap="round" aria-hidden="true" pointerEvents="none"/>}
          <g id="sphere-slots"><MoonParticles markers={markers} interactive={screen !== "moonphase"}/></g>
        </svg>
        {screen === "moonphase" && <a className="moonphase-explore" href={snapshot ? "#main" : "#account-app"}>{snapshot ? "Explore Reflection" : "Sign in to see your Moonphase"}</a>}
        <p id="sphere-status" className="sphere-status" aria-live="polite">{!snapshot ? geometryState?.error || (geometryMatches ? "10,800 approved fixed positions loaded. Project a date range to show period brightness." : "Project a date range to show its fixed slots.") : geometryState?.error ? geometryState.error : !geometryMatches ? "Approved fixed-slot geometry is unavailable or does not match this snapshot; only API-reported active positions are shown." : `${cells.length} observed cells in the selected period.`}</p>
      </div>
    </section>
    <details className="cell-details"><summary>Explore individual lights</summary><div id="cells" className="cells" aria-live="polite">{selectedAxes.length === 0 ? <p className="empty-state">All animal lights are off. Select animals to explore their evidence.</p> : <CellList cells={cells} selectedAxis={selectedAxis} projected={Boolean(snapshot)}/>}</div></details>
  </section>;
}
