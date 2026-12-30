import { statusKo, messageKo, slotLabelKo } from "../ui-ko.js";
import React, { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { getApprovedMoonphaseGeometry, openCurrentCellEvidence } from "./current-evidence.js";
import { allAxisIds, toggleAllAxes, revealExploredAxis, buildMoonphaseMarkers, isSlotOnAxis, orderedProfileAxisIds, partitionMoonphaseMarkers, updateApprovedSlotCoordinates, updateKnownSlotCoordinates } from "./view.js";

import { axes } from "./animal-glyph.jsx";
import { axisName } from "./guide-values.js";
import PersonalMoonScene, {personalGalleryOrbit} from "./personal-moon-scene.jsx";
import { AxisObservation } from "./axis-stepper.jsx";
import AxisGrid from "./axis-grid.jsx";
import GalleryFrame, { GalleryAction, GalleryActionControl, GalleryCopy } from "./gallery-frame.jsx";
import LoadingAtlas from "./loading-atlas.jsx";
import { JourneyGuide, JourneyControls } from "./journey-guide.jsx";
import meaningLabels,{mapVersion as labelMapVersion} from "eidos:meaning-labels";
import {representativeContexts,conciseObservationDetail} from "./representative-contexts.js";
import {axisLitRatios,moonHaloIntensity} from "./animal-color.js";

function AxisDetail({ detail, profile, animalDetail, onRequest, onCollapse }) {
  const axis=axes.find(([id])=>id===detail.id);
  const contexts=detail.projected&&detail.mapVersion===labelMapVersion?representativeContexts(detail.cells,meaningLabels):[];
  const observed=Boolean(detail.projected&&detail.cells.length);
  const personal=axis&&animalDetail?.state==="result"?conciseObservationDetail(animalDetail.response):[];
  return <GalleryCopy headlineAs="div" captionAs="h3" caption={axis?(axisName(axis[0])||profile?.name||axis[1]):"나의 월상"} headline={<div className="reflection-copy personal-reflection-copy">
      {!detail.projected?<p>로그인하여 나의 월상을 살펴보세요.</p>
       :!axis?<p>동물을 선택하여 나의 대화를 다양한 관점에서 들여다보세요.</p>
       :personal.length?<p>{personal.join(" ")}</p>
       :contexts.length?<><h2 className="representative-context-title">{contexts[0]}</h2><p className="reflection-perspective">나의 대화와 가장 가까운 문맥입니다.</p></>
       :!observed?<p>이 기간에는 관련 근거가 관측되지 않았습니다. 그 가치가 없다는 뜻은 아닙니다.</p>
       :<p>이 관점과 가까운 문맥이 관찰되었습니다.</p>}
    </div>}>
    {axis&&observed&&<button className="welcome-entry-link animal-detail-request" type="button" aria-label={personal.length?"간략히 보기":"개인화 설명 요청"} disabled={animalDetail?.state==="pending"} onClick={personal.length?onCollapse:()=>onRequest(axis[0])}>{personal.length?"간략히 보기":"조금 더 알아보기"}</button>}
    {axis&&animalDetail?.state==="pending"&&<p className="reflection-status" role="status">대화의 문맥을 살펴보는 중…</p>}
    {axis&&animalDetail?.state==="error"&&<p className="reflection-status animal-detail-error" role="alert">{messageKo(animalDetail.message)}</p>}
  </GalleryCopy>;
}

function MoonParticles({ markers }) {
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
      aria-hidden="true" pointerEvents="none">
      <circle className={`${active ? "sphere-slot" : "sphere-slot sphere-slot-inactive"}${point.emphasized ? " sphere-slot-axis-focused" : ""}`} cx={point.cx} cy={point.cy} r="1.28" fillOpacity={point.opacity}
        data-slot-id={point.slotId} data-brightness={point.brightness ?? ""} data-coordinates={point.coordinates.join(",")}>
        <title>{active ? `${slotLabelKo(point.slotId)} · 밝기 ${point.brightness}` : `${slotLabelKo(point.slotId)} · 관측 없음`}</title>
      </circle>
    </g>;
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

function AccountCoverage({snapshot,cells,selectedAxis}) {
  // Thousands of observed cell cards are expensive even inside hidden details.
  // Keep the coverage summary, and materialize technical evidence only on demand.
  const [expanded,setExpanded]=useState(false);
  return <><div id="summary" className="summary"><SnapshotSummary snapshot={snapshot}/></div>
    <details className="cell-details" onToggle={event=>setExpanded(event.currentTarget.open)}><summary>개별 점등 확인</summary>
      {expanded && <div id="cells" className="cells" aria-live="polite"><CellList cells={cells} selectedAxis={selectedAxis} projected={Boolean(snapshot)}/></div>}
    </details></>;
}

export default function MoonphasePanel() {
  const [snapshot, setSnapshot] = useState(null);
  const [geometryState, setGeometryState] = useState(() => getApprovedMoonphaseGeometry());
  const [directionalGeometryState, setDirectionalGeometryState] = useState(null);
  const [directionalCurrent, setDirectionalCurrent] = useState(null);
  const [screen, setScreen] = useState(() => document.documentElement.dataset.publicScreen || "moonphase");
  const [accountOpen,setAccountOpen]=useState(()=>document.documentElement.dataset.screen==="account");
  const [signedIn, setSignedIn] = useState(() => document.documentElement.dataset.auth === "signed-in");
  const [gpuReady, setGpuReady] = useState(false);
  const [recordState, setRecordState] = useState(null);
  const [importStatus, setImportStatus] = useState(null);
  useEffect(() => {
    const records = event => setRecordState(event.detail);
    const progress = event => setImportStatus(previous => !event.detail ? null : {...event.detail, notice:event.detail.running ? null : event.detail.notice || previous?.notice || null});
    document.addEventListener("eidos:record-state", records);
    document.addEventListener("eidos:import-display", progress);
    return () => {
      document.removeEventListener("eidos:record-state", records);
      document.removeEventListener("eidos:import-display", progress);
    };
  }, []);
  useEffect(() => {
    const root = document.documentElement;
    const sync = () => { const on=root.dataset.auth === "signed-in"; setSignedIn(on); if(!on){setSelectedAxis(null);setAutoAxis(null);setFocusRequest(null);setSelectedAxes(allAxisIds);setRecordState(null);setImportStatus(null);} };
    const observer = new MutationObserver(sync);
    observer.observe(root, { attributes:true, attributeFilter:["data-auth"] });
    sync();
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    const listener = event => {
      const next=event.detail?.screen || "moonphase";
      setAccountOpen(next==="account");
      if(next!=="account"){
        // Navigation preserves the current orientation, never replays a prior
        // deliberate axis selection when returning to Reflection.
        if(next!=="moon"){setFocusRequest(null);setSelectedAxis(null);setAutoAxis(null);setAnimalDetail(null);}
        setScreen(next);
      }
    };
    document.addEventListener("eidos:screen-changed", listener);
    return () => document.removeEventListener("eidos:screen-changed", listener);
  }, []);
  const [selectedAxes, setSelectedAxes] = useState(allAxisIds);
  const displayAxes = screen === "moon" ? selectedAxes : null;
  const [selectedAxis, setSelectedAxis] = useState(null);
  const [autoAxis, setAutoAxis] = useState(null);
  const effectiveAxis = selectedAxis || autoAxis;
  const [focusRequest, setFocusRequest] = useState(null);
  const [message, setMessage] = useState("Choose a conversation and time to load the current Moonphase.");
  const [animalDetail, setAnimalDetail] = useState(null);
  useEffect(() => {
    const geometry = (event) => setGeometryState(event.detail);
    const directionalGeometry = (event) => setDirectionalGeometryState(event.detail);
    const directional = (event) => setDirectionalCurrent(event.detail);
    const publish = (event) => {
      if (!event.detail || !Array.isArray(event.detail.cell_states)) return;
      setSnapshot(event.detail);
      setAnimalDetail(null);
      setMessage(event.detail.status === "empty" ? "선택 기간에 점등된 셀이 없습니다." : "저장된 월상을 불러왔습니다.");
    };
    const clear = (event) => {
      setSnapshot(null);
      setDirectionalCurrent({ status: "empty", selection_generation: null, lights: [] });
      setAnimalDetail(null);
      setMessage(event.detail?.message || "Choose a conversation and time to load the current Moonphase.");
    };
    const detail = (event) => {
      if (!event.detail || event.detail.state === "cleared") setAnimalDetail(null);
      else setAnimalDetail(event.detail);
    };
    document.addEventListener("eidos:approved-moonphase-geometry", geometry);
    document.addEventListener("eidos:directional-moonphase-geometry", directionalGeometry);
    document.addEventListener("eidos:directional-moonphase-current", directional);
    document.addEventListener("eidos:visible-moonphase", publish);
    document.addEventListener("eidos:clear-visible-moonphase", clear);
    document.addEventListener("eidos:animal-detail-result", detail);
    return () => {
      document.removeEventListener("eidos:approved-moonphase-geometry", geometry);
      document.removeEventListener("eidos:directional-moonphase-geometry", directionalGeometry);
      document.removeEventListener("eidos:directional-moonphase-current", directional);
      document.removeEventListener("eidos:visible-moonphase", publish);
      document.removeEventListener("eidos:clear-visible-moonphase", clear);
      document.removeEventListener("eidos:animal-detail-result", detail);
    };
  }, []);
  const profileAxisIds = useMemo(() => orderedProfileAxisIds(snapshot?.profiles), [snapshot?.profiles]);
  const profiles = useMemo(() => profileAxisIds.map((axisId) => snapshot?.profiles?.find((profile) => profile.axis_id === axisId) || { axis_id: axisId }), [snapshot, profileAxisIds]);
  const selectedProfile = profiles.find((profile) => profile.axis_id === effectiveAxis);
  const profileCounts = useMemo(() => Object.fromEntries(profiles.filter(profile => Number.isInteger(profile.active_cell_count)).map(profile => [profile.axis_id, profile.active_cell_count])), [profiles]);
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
  const useFallback = !signedIn || !gpuReady;
  const detail = { id: effectiveAxis, projected: Boolean(snapshot), mapVersion:snapshot?.map_version, cells: effectiveAxis ? observedCells.filter(cell => isSlotOnAxis(cell.slot_id, effectiveAxis)) : observedCells,
    activeCount: snapshot?.active_cell_count, unknownTimeCount: snapshot?.unknown_time_observation_count, unassignedCount: snapshot?.unassigned_count };
  const selectedAnimalDetail = animalDetail?.axisId === effectiveAxis ? animalDetail : null;
  const focusAxis = (axisId) => {
    setSelectedAxis(axisId);
    setAnimalDetail(null);
    document.dispatchEvent(new CustomEvent("eidos:clear-animal-detail"));
  };
  const exploreAxis = (axisId) => { focusAxis(axisId); setFocusRequest({axisId}); setSelectedAxes(current => revealExploredAxis(current,axisId)); };
  const selectAll = () => setSelectedAxes(current => toggleAllAxes(current));
  const allLightsOn=allAxisIds().every(id=>selectedAxes.includes(id));
  const collapseAnimalDetail = () => { setAnimalDetail(null); document.dispatchEvent(new CustomEvent("eidos:clear-animal-detail")); };
  const requestAnimalDetail = (axisId) => { setSelectedAxis(axisId); document.dispatchEvent(new CustomEvent("eidos:request-animal-detail", { detail: { axisId } })); };
  return <GalleryFrame as="section" mode={screen === "moon" ? "reflection" : screen} id="moonphase" data-projected={Boolean(snapshot)} className="panel results-panel" aria-labelledby="results-heading">
    <div className="section-heading"><div><p className="eyebrow">현재 월상</p><h2 id="results-heading">셀과 근거</h2></div>
      <span id="snapshot-status" className={snapshot && snapshot.status !== "empty" ? "pill" : "pill pill-muted"}>{!snapshot ? "월상 없음" : snapshot.status === "empty" ? "선택 기간에 관측 없음" : "현재 월상"}</span></div>
    <p id="live-status" className="live-status" role="status" aria-live="polite">{messageKo(message)}</p>
    <section id="axis-detail" className="axis-detail" aria-live="polite"><AxisObservation current={effectiveAxis} ids={personalGalleryOrbit.ids} onSelect={exploreAxis}><AxisDetail detail={detail} profile={selectedProfile} animalDetail={selectedAnimalDetail} onRequest={requestAnimalDetail} onCollapse={collapseAnimalDetail}/></AxisObservation></section>
    {screen==="journey" && <JourneyGuide signedIn={signedIn}/>}
    {screen==="moonphase" && signedIn && (recordState==="loading"&&!snapshot || importStatus?.running) && <LoadingAtlas label={importStatus?.running ? importStatus.label : "월상을 불러오는 중…"} completed={importStatus?.running ? importStatus.completed : null} total={importStatus?.running ? importStatus.total : null}/>}
    {screen === "moon" && <AxisGrid id="axis-nav" ids={personalGalleryOrbit.ids} current={effectiveAxis} onSelect={exploreAxis} counts={profileCounts}/>}
    <section className="sphere-section" aria-labelledby="sphere-heading">
      <h3 id="sphere-heading" className="visually-hidden">Moonphase</h3><div className="sphere-layout">
        {signedIn && <PersonalMoonScene markers={markers} directionalGeometry={directionalGeometryState?.geometry || null} directionalCurrent={directionalCurrent} snapshotCells={snapshot?.cell_states} selectionGeneration={snapshot?.selection_generation ?? null} showAnimalAnchors={Boolean(snapshot)&&geometryMatches&&observedCells.length>0} animalRatios={animalRatios} activeAxes={displayAxes} selectedAxis={screen==="moon"?selectedAxis:null} focusRequest={screen==="moon"?focusRequest:null} onFrontAxis={selectedAxis ? null : setAutoAxis} active={screen === "moonphase" || screen === "journey" || screen === "moon"} interactive={screen === "moon"} onReady={setGpuReady}/>}
        <svg id="moonphase-sphere" data-gpu-ready={signedIn && gpuReady} className="moonphase-sphere" viewBox="0 0 280 280" role="img" aria-labelledby="sphere-title sphere-description">
          <title id="sphere-title">월상 구체</title>
          <desc id="sphere-description">저장된 셀 좌표와 밝기를 표시하는 달입니다.</desc>
          <defs>
            <radialGradient id="moonphase-slot-glow">
              <stop offset="0%" stopColor="var(--eidos-warm-white)" stopOpacity=".70"/>
              <stop offset="32%" stopColor="var(--eidos-gold)" stopOpacity=".48"/>
              <stop offset="62%" stopColor="var(--eidos-gold-glow)" stopOpacity=".19"/>
              <stop offset="100%" stopColor="var(--eidos-gold-glow)" stopOpacity="0"/>
            </radialGradient>
            <radialGradient id="moonphase-sphere-glow">
              <stop offset="80%" stopColor="var(--eidos-gold)" stopOpacity="0"/>
              <stop offset="89.2%" stopColor="var(--eidos-gold)" stopOpacity=".18"/>
              <stop offset="100%" stopColor="var(--eidos-gold)" stopOpacity="0"/>
            </radialGradient>
          </defs>
          <circle className="sphere-halo" cx="140" cy="140" r="139" fill="url(#moonphase-sphere-glow)" style={{opacity:haloCoverage}} aria-hidden="true" pointerEvents="none"/>
          <circle className="sphere-body" cx="140" cy="140" r="124"/>
          {useFallback && <g id="sphere-slots"><MoonParticles markers={markers}/></g>}
        </svg>
        <p id="sphere-status" className="sphere-status" aria-live="polite">{!snapshot ? geometryState?.error ? messageKo(geometryState.error) : (geometryMatches ? "10,800개 좌표를 불러왔습니다. 기간을 선택하여 월상을 확인하세요." : "기간을 선택하세요.") : geometryState?.error ? messageKo(geometryState.error) : !geometryMatches ? "전체 좌표를 확인할 수 없어 서버가 반환한 점등 셀만 표시합니다." : `${cells.length}개 셀 관측`}</p>
      </div>
    </section>
    <GalleryAction>
        {screen === "journey" ? <JourneyControls signedIn={signedIn}/> : screen === "moonphase" ? recordState==="loading"&&!snapshot&&!importStatus?.running ? <p className="gallery-loading" role="status">월상을 불러오는 중…</p> : recordState==="error"&&!snapshot ? <GalleryActionControl href="#account-app">기록 다시 불러오기</GalleryActionControl> : recordState==="empty"&&!snapshot ? <GalleryActionControl href="#record-registration">기록 등록</GalleryActionControl> : snapshot ? <GalleryActionControl href="#main">들여다보기</GalleryActionControl> : null : <GalleryActionControl aria-label={allLightsOn?"모든 월상 빛 감추기":"모든 월상 빛 드러내기"} aria-pressed={allLightsOn} onClick={selectAll}>{allLightsOn?"감추기":"드러내기"}</GalleryActionControl>}
        {screen==="moonphase"&&signedIn&&importStatus?.running&&<p className="gallery-loading" role="status">{importStatus.label}</p>}
        {screen==="moonphase"&&signedIn&&importStatus?.notice&&<p className="moonphase-import-status" role="status">{importStatus.notice} <button type="button" className="welcome-entry-link" onClick={()=>setImportStatus(current=>({...current,notice:null}))}>확인</button></p>}
    </GalleryAction>
    {accountOpen && signedIn && snapshot && createPortal(<AccountCoverage snapshot={snapshot} cells={observedCells} selectedAxis={selectedAxis}/>, document.getElementById("account-coverage"))}
  </GalleryFrame>;
}
