import { statusKo, messageKo, slotLabelKo } from "../ui-ko.js";
import React, { useEffect, useMemo, useState } from "react";
import { getApprovedMoonphaseGeometry, openCurrentCellEvidence } from "./current-evidence.js";
import { allAxisIds, toggleAxisSelection, toggleAllAxes, emptySlotPath, buildMoonphaseMarkers, isSlotOnAxis, orderedProfileAxisIds, partitionMoonphaseMarkers, updateApprovedSlotCoordinates, updateKnownSlotCoordinates } from "./view.js";

import { axes, AxisGlyph } from "./animal-glyph.jsx";
import { values } from "./guide-values.js";
import PersonalMoonScene from "./personal-moon-scene.jsx";
import {axisLitRatios,moonHaloIntensity,animalAxisMuted} from "./animal-color.js";

function AxisDetail({ detail, profile, animalDetail, onRequest }) {
  const axis = axes.find(([id]) => id === detail.id);
  const observed = Boolean(detail.projected && detail.cells.length);
  const personal = axis && animalDetail?.state === "result" ? animalDetail.response.summary : null;
  return <>
    <div className="reflection-copy personal-reflection-copy">
      {!detail.projected ? <p>로그인하여 나의 월상을 살펴보세요.</p>
        : !axis ? <p>동물을 선택하여 나의 대화를 다양한 관점에서 들여다보세요.</p>
        : personal ? <p>{personal}</p>
        : !observed ? <p>이 기간에는 관련 근거가 관측되지 않았습니다. 그 가치가 없다는 뜻은 아닙니다.</p>
        : <><p>나의 대화에서 이 관점과 관련된 흔적이 발견되었습니다.</p>
          {profile?.perspective && <p className="reflection-perspective">{values[axis[0]]?.[1] || ""}</p>}</>}
    </div>
    <h3 className="guide-perspective-name">{axis ? (values[axis[0]]? values[axis[0]][3]+" · "+values[axis[0]][0] : profile?.name || axis[1]) : "나의 월상"}</h3>
    {axis && observed && !personal && <button className="button button-secondary animal-detail-request" type="button" aria-label="개인화 설명 요청" onClick={() => onRequest(axis[0])}>나의 모습 들여다보기</button>}
    {axis && animalDetail?.state === "pending" && <p className="reflection-status" role="status">점등의 근거를 살펴보는 중…</p>}
    {axis && animalDetail?.state === "error" && <p className="reflection-status animal-detail-error" role="alert">{messageKo(animalDetail.message)}</p>}
    {axis && detail.projected && <details className="reflection-evidence" key={axis[0]}>
      <summary>근거 및 관측 범위</summary>
      <p className="detail-counts">{detail.cells.length}개 셀 관측</p>
      {profile && Number.isInteger(profile.observation_count) && <p className="detail-counts">{profile.observation_count}건 관측</p>}
      {animalDetail?.state === "result" && <section className="animal-detail-result" aria-label="관련 근거">
        <p><strong>상태:</strong> {statusKo(animalDetail.response.status)}</p>
        <p><strong>기간:</strong> {animalDetail.response.period.start_utc} – {animalDetail.response.period.end_utc}</p>
        <p><strong>불확실성:</strong> {statusKo(animalDetail.response.uncertainty)}</p>
        {animalDetail.response.claims.length > 0 && <ul>{animalDetail.response.claims.map((claim, index) => <li key={`${index}-${claim.text}`}>
          {claim.text}{claim.evidence.length > 0 && <ul>{claim.evidence.map((reference) => <li key={reference.evidence_id}>근거 ID: {reference.evidence_id}</li>)}</ul>}
        </li>)}</ul>}
        <p className="detail-note">원문은 근거 확인을 요청했을 때만 표시됩니다.</p>
      </section>}
      {detail.cells.length === 1 && <button className="button button-secondary detail-evidence-button" type="button" onClick={() => openCurrentCellEvidence(detail.cells[0].slot_id)}>원문 확인</button>}
      {observed && <p className="detail-note">빛을 선택하면 관련 대화를 확인할 수 있습니다.</p>}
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
      aria-label={active && interactive ? `직접 근거 확인: ${slotLabelKo(point.slotId)}` : undefined}
      aria-hidden={active && interactive ? undefined : "true"}
      onClick={active && interactive ? () => openCurrentCellEvidence(point.slotId) : undefined}
      onKeyDown={active && interactive ? (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); openCurrentCellEvidence(point.slotId); } } : undefined}>
      <circle className={`${active ? "sphere-slot" : "sphere-slot sphere-slot-inactive"}${point.emphasized ? " sphere-slot-axis-focused" : ""}`} cx={point.cx} cy={point.cy} r="1.28" fillOpacity={point.opacity}
        data-slot-id={point.slotId} data-brightness={point.brightness ?? ""} data-coordinates={point.coordinates.join(",")}>
        <title>{active ? `${slotLabelKo(point.slotId)} · 밝기 ${point.brightness}` : `${slotLabelKo(point.slotId)} · 관측 없음`}</title>
      </circle>
    </g>;
  })}</>;
}

function AxisNavigation({ selected, focused, focusAxis, toggleAxis, toggleAll, profiles, animalRatios }) {
  const allOn = allAxisIds().every(id => selected.includes(id));
  return <><button className="button button-secondary axis-overview-button" type="button" aria-pressed={allOn} onClick={toggleAll}>전체 월상 <span className="axis-toggle-label">{allOn ? "전체 끄기" : "전체 켜기"}</span></button>{profiles.map((profile, index) => {
    const [id, fallbackName, fallbackAnimal, shape] = axes.find(([axisId]) => axisId === profile.axis_id);
    const animal = values[id]?.[3] || profile.animal || fallbackAnimal;
    const on = selected.includes(id);
    return <div className="axis-row" key={id}>
      <button className="axis-button" type="button" data-axis-id={id} aria-pressed={focused===id} onClick={() => focusAxis(id)}><span className="axis-rank">{profile.active_cell_count > 0 ? String(index + 1).padStart(2, "0") : "–"}</span><AxisGlyph id={id} shape={shape} lightFraction={animalRatios?.[id]} muted={animalAxisMuted(selected,id)} /><span className="axis-animal">{values[id]?.[0] || fallbackName}</span>
        {Number.isInteger(profile.active_cell_count) && <span className="axis-profile-count">{profile.active_cell_count}개 점등</span>}
      </button>
      <button className="axis-light-toggle" type="button" data-axis-toggle={id} aria-label={animal+" 점등 "+(on?"끄기":"켜기")} aria-pressed={on} onClick={()=>toggleAxis(id)}><span aria-hidden="true"/></button>
    </div>;
  })}</>;
}

const count = (value) => Number.isInteger(value) && value >= 0 ? value.toLocaleString() : "미확인";
const decimal = (value, digits = 4) => typeof value === "number" && Number.isFinite(value) ? value.toFixed(digits) : "미확인";

function SnapshotSummary({ snapshot }) {
  if (!snapshot) return null;
  const fields = [
    ["현재 상태", statusKo(snapshot.status)],
    ["점등 셀", count(snapshot.active_cell_count)],
    ["시각 미확인 관측", count(snapshot.unknown_time_observation_count) + " · 기간 외"],
    ["미연결 관측", count(snapshot.unassigned_count)],
    ["시간대", snapshot.timezone_name || "미확인"],
    ["기간 · UTC", snapshot.start_utc + " → " + snapshot.end_utc],
  ];
  return <details className="snapshot-provenance"><summary>분석 범위</summary>
    <div className="snapshot-provenance-fields">{fields.map(([label, value]) =>
      <dl className="metric" key={label}><dt>{label}</dt><dd>{value}</dd></dl>)}</div>
  </details>;
}

function CellList({ cells, selectedAxis, projected }) {
  if (!projected) return <p className="empty-state">대화와 기간을 선택하여 월상을 확인하세요.</p>;
  if (!cells.length) return <p className="empty-state">{selectedAxis ? "선택 기간에 관측 없음" : "선택 기간에 점등된 셀이 없습니다."}</p>;
  return <>{cells.map((cell) => <article className="cell-card" key={cell.slot_id}>
    <div className="cell-top"><div><h3>{slotLabelKo(cell.slot_id)}</h3><p className="slot-id">선택 기간에 관측됨</p></div>
      <span className="pill">{count(cell.observation_count)}건 관측</span></div>
    <div className="cell-values">{[["X coordinate", cell.coordinates?.[0]], ["Y coordinate", cell.coordinates?.[1]], ["Z coordinate", cell.coordinates?.[2]], ["Display brightness", cell.display_brightness], ["Aggregated brightness · raw", cell.brightness], ["Frequency", cell.frequency]].map(([name, value]) =>
      <div className="cell-value" key={name}><span>{{"X coordinate":"X 좌표","Y coordinate":"Y 좌표","Z coordinate":"Z 좌표","Display brightness":"표시 밝기","Aggregated brightness · raw":"합산 밝기 · 원값","Frequency":"빈도"}[name] || name}</span><strong>{name === "Display brightness" ? (Number.isInteger(value) && value >= 0 && value <= 99 ? `${value} / 99` : "미확인") : decimal(value, name.endsWith("coordinate") ? 3 : 4)}</strong></div>)}</div>
    <div className="actions"><button type="button" className="button button-secondary" data-slot-id={cell.slot_id} aria-label={`직접 근거 확인: ${slotLabelKo(cell.slot_id)}`} onClick={() => openCurrentCellEvidence(cell.slot_id)}>근거 확인</button></div>
  </article>)}</>;
}

export default function MoonphasePanel() {
  const [snapshot, setSnapshot] = useState(null);
  const [geometryState, setGeometryState] = useState(() => getApprovedMoonphaseGeometry());
  const [screen, setScreen] = useState(() => document.documentElement.dataset.screen || "moonphase");
  const [signedIn, setSignedIn] = useState(() => document.documentElement.dataset.auth === "signed-in");
  const [gpuReady, setGpuReady] = useState(false);
  useEffect(() => {
    const root = document.documentElement;
    const sync = () => { const on=root.dataset.auth === "signed-in"; setSignedIn(on); if(!on){setSelectedAxis(null);setAutoAxis(null);setFocusRequest(null);} };
    const observer = new MutationObserver(sync);
    observer.observe(root, { attributes:true, attributeFilter:["data-auth"] });
    sync();
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    const listener = event => setScreen(event.detail?.screen || "moonphase");
    document.addEventListener("eidos:screen-changed", listener);
    return () => document.removeEventListener("eidos:screen-changed", listener);
  }, []);
  const [selectedAxes, setSelectedAxes] = useState(allAxisIds);
  const displayAxes = screen === "moonphase" ? null : selectedAxes;
  const [selectedAxis, setSelectedAxis] = useState(null);
  const [autoAxis, setAutoAxis] = useState(null);
  const effectiveAxis = selectedAxis || autoAxis;
  const [focusRequest, setFocusRequest] = useState(null);
  const [message, setMessage] = useState("Choose a conversation and time to load the current Moonphase.");
  const [animalDetail, setAnimalDetail] = useState(null);
  useEffect(() => {
    const geometry = (event) => setGeometryState(event.detail);
    const publish = (event) => {
      if (!event.detail || !Array.isArray(event.detail.cell_states)) return;
      setSnapshot(event.detail);
      setAnimalDetail(null);
      setMessage(event.detail.status === "empty" ? "선택 기간에 점등된 셀이 없습니다." : "저장된 월상을 불러왔습니다.");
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
  const selectedProfile = profiles.find((profile) => profile.axis_id === effectiveAxis);
  const { cells, observedCells, markers, geometryMatches } = useMemo(() => {
    const knownSlots = new Map();
    const geometry = geometryState?.geometry;
    if (!snapshot) {
      const geometryVersion = updateApprovedSlotCoordinates(knownSlots, null, geometry);
      const geometryMatches = geometryVersion === geometry?.geometry_version;
      return { cells: [], observedCells: [], markers: geometryMatches ? buildMoonphaseMarkers(knownSlots, [], displayAxes).markers : [], geometryMatches };
    }
    const sameGeometry = geometry?.geometry_version === snapshot.geometry_version && geometry?.map_version === snapshot.map_version;
    const geometryVersion = sameGeometry ? updateApprovedSlotCoordinates(knownSlots, null, geometry) : null;
    const matches = geometryVersion === snapshot.geometry_version;
    if (!matches) updateKnownSlotCoordinates(knownSlots, null, snapshot);
    const observed = snapshot.cell_states.filter((cell) => Number.isInteger(cell.observation_count) && cell.observation_count > 0);
    const cells = observed.filter(cell => isSlotOnAxis(cell.slot_id, selectedAxes));
    return { cells, observedCells: observed, markers: buildMoonphaseMarkers(knownSlots, observed, displayAxes).markers, geometryMatches: matches };
  }, [snapshot, selectedAxes, displayAxes, geometryState]);
  const haloCoverage=useMemo(()=>snapshot&&geometryMatches?moonHaloIntensity(markers):0,[snapshot,geometryMatches,markers]);
  const animalRatios=useMemo(()=>snapshot&&geometryMatches?axisLitRatios(markers):null,[snapshot,geometryMatches,markers]);
  const emptyPath = useMemo(() => screen !== "moonphase" ? emptySlotPath(markers) : "", [screen, markers]);
  const detail = { id: effectiveAxis, projected: Boolean(snapshot), cells: effectiveAxis ? observedCells.filter(cell => isSlotOnAxis(cell.slot_id, effectiveAxis)) : observedCells,
    activeCount: snapshot?.active_cell_count, unknownTimeCount: snapshot?.unknown_time_observation_count, unassignedCount: snapshot?.unassigned_count };
  const selectedAnimalDetail = animalDetail?.axisId === effectiveAxis ? animalDetail : null;
  const focusAxis = (axisId) => {
    setSelectedAxis(axisId);
    setAnimalDetail(null);
    document.dispatchEvent(new CustomEvent("eidos:clear-animal-detail"));
  };
  const exploreAxis = (axisId) => { focusAxis(axisId); setFocusRequest({axisId}); };
  const selectAxis = (axisId) => setSelectedAxes(current => toggleAxisSelection(current, axisId));
  const selectAll = () => setSelectedAxes(current => toggleAllAxes(current));
  const requestAnimalDetail = (axisId) => { setSelectedAxis(axisId); document.dispatchEvent(new CustomEvent("eidos:request-animal-detail", { detail: { axisId } })); };
  return <section id="moonphase" data-projected={Boolean(snapshot)} className="panel results-panel" aria-labelledby="results-heading">
    <div className="section-heading"><div><p className="eyebrow">현재 월상</p><h2 id="results-heading">셀과 근거</h2></div>
      <span id="snapshot-status" className={snapshot && snapshot.status !== "empty" ? "pill" : "pill pill-muted"}>{!snapshot ? "월상 없음" : snapshot.status === "empty" ? "선택 기간에 관측 없음" : "현재 월상"}</span></div>
    <p id="live-status" className="live-status" role="status" aria-live="polite">{messageKo(message)}</p>
    <section id="axis-detail" className="axis-detail" aria-live="polite"><AxisDetail detail={detail} profile={selectedProfile} animalDetail={selectedAnimalDetail} onRequest={requestAnimalDetail}/><div id="reflection-evidence-slot" className="reflection-evidence-slot"/></section>
    <div id="summary" className="summary" hidden={!snapshot}><SnapshotSummary snapshot={snapshot}/></div>
    <nav className="axis-nav" id="axis-nav" aria-label="열두 관점"><AxisNavigation selected={selectedAxes} focused={effectiveAxis} focusAxis={exploreAxis} toggleAxis={selectAxis} toggleAll={selectAll} profiles={profiles} animalRatios={animalRatios}/></nav>
    <section className="sphere-section" aria-labelledby="sphere-heading">
      <h3 id="sphere-heading" className="visually-hidden">Moonphase</h3><div className="sphere-layout">
        {signedIn && <PersonalMoonScene markers={markers} showAnimalAnchors={Boolean(snapshot)&&geometryMatches&&observedCells.length>0} animalRatios={animalRatios} activeAxes={displayAxes} selectedAxis={screen==="moon"?selectedAxis:null} focusRequest={focusRequest} onFrontAxis={selectedAxis ? null : setAutoAxis} active={screen === "moonphase" || screen === "moon"} interactive={screen === "moon"} onReady={setGpuReady}/>}
        <svg id="moonphase-sphere" data-gpu-ready={signedIn && gpuReady} className="moonphase-sphere" viewBox="0 0 280 280" role="img" aria-labelledby="sphere-title sphere-description">
          <title id="sphere-title">월상 구체</title>
          <desc id="sphere-description">저장된 셀 좌표와 밝기를 표시하는 달입니다.</desc>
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
          <circle className="sphere-halo" cx="140" cy="140" r="139" fill="url(#moonphase-sphere-glow)" style={{opacity:haloCoverage}} aria-hidden="true" pointerEvents="none"/>
          <circle className="sphere-body" cx="140" cy="140" r="124"/>
          {emptyPath && <path className="empty-slot-grid" d={emptyPath} aria-hidden="true" pointerEvents="none"/>}
          <g id="sphere-slots"><MoonParticles markers={markers} interactive={screen !== "moonphase"}/></g>
        </svg>
        {screen === "moonphase" ? <a className="moonphase-explore" href={snapshot ? "#main" : "#account-app"}>{snapshot ? "들여다보기" : "로그인"}</a> : <span className="moonphase-hint">동물을 선택하세요</span>}
        <p id="sphere-status" className="sphere-status" aria-live="polite">{!snapshot ? geometryState?.error ? messageKo(geometryState.error) : (geometryMatches ? "10,800개 좌표를 불러왔습니다. 기간을 선택하여 월상을 확인하세요." : "기간을 선택하세요.") : geometryState?.error ? messageKo(geometryState.error) : !geometryMatches ? "전체 좌표를 확인할 수 없어 서버가 반환한 점등 셀만 표시합니다." : `${cells.length}개 셀 관측`}</p>
      </div>
    </section>
    <details className="cell-details"><summary>개별 점등 확인</summary><div id="cells" className="cells" aria-live="polite">{selectedAxes.length === 0 ? <p className="empty-state">모든 동물의 빛이 꺼져 있습니다. 동물을 선택해 근거를 확인하세요.</p> : <CellList cells={cells} selectedAxis={selectedAxis} projected={Boolean(snapshot)}/>}</div></details>
  </section>;
}
