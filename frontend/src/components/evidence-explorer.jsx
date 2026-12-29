import { statusKo, messageKo, optionKo } from "../ui-ko.js";
import RecordFilesPanel from "./record-files-panel.jsx";
import { createPortal } from "react-dom";
import AccountShell from "./account-shell.jsx";
import React, { useEffect, useMemo, useRef, useState } from "react";
import { clearVisibleMoonphase, publishApprovedMoonphaseGeometry, publishVisibleMoonphase } from "../moonphase/current-evidence.js";
import { presentFusionMatch } from "./evidence-search-result.js";
import { readApiJson, readEvidenceJson as readJson, scopeParams, wholeMoonphaseAnchor, isWholeMoonphase } from "../api/client.js";
import PilotImportProgress from "./pilot-import-progress.jsx";

function EvidenceSpans({ spans }) {
  if (!spans?.length) return <p>열람할 수 있는 원문이 없습니다.</p>;
  return <div className="e83-source-list">{spans.map((span, index) => <article className="e83-source-item" key={`${span.start_offset}-${span.end_offset}-${index}`}>
    <p><strong>작성자:</strong> {statusKo(span.source_role || "user")}</p>
    {span.source_time_state && <p><strong>시각:</strong> {span.source_time_state === "known" ? span.source_time_utc || "시각 정보 없음" : "시각 미확인"}</p>}
    <p><strong>원문 범위:</strong> [{span.start_offset}, {span.end_offset})</p>
    <blockquote>{span.exact_text}</blockquote>
  </article>)}</div>;
}

function SearchMatches({ matches, onOpenCell }) {
  return <div className="e84-matches">{matches.map((match, index) => {
    const presentation = presentFusionMatch(match);
    return <article className="e84-match" key={`${match.match_number || index}`}>
      <h4>{match.direct_match === true ? "직접 일치" : "유사 후보"}</h4>
      <p>{match.slot_id == null ? "연결된 월상 셀 없음" : "연결된 월상 셀"}</p>
      <p>{presentation.brightness == null ? "미점등 · 유사도 미확인" : presentation.brightness === 0 ? "미점등" : `검색 밝기 ${presentation.brightness} / 99`}</p>
      {match.slot_id != null && <button className="button button-secondary" type="button" onClick={() => onOpenCell(match.slot_id)}>
        해당 월상 셀 보기
      </button>}
    </article>;
  })}</div>;
}

function CurrentEvidenceDisclosure({ result, scope, onAccessLost, initialOpen = false }) {
  const [fresh, setFresh] = useState(() => initialOpen ? result.evidence : null);
  const [state, setState] = useState(initialOpen ? "ready" : "closed");
  const firstOpen = useRef(initialOpen);
  const controllerRef = useRef(null);
  useEffect(() => () => controllerRef.current?.abort(), []);

  async function onToggle(event) {
    if(firstOpen.current){firstOpen.current=false;if(event.currentTarget.open)return;}
    controllerRef.current?.abort();
    setFresh(null);
    if (!event.currentTarget.open) {
      setState("closed");
      return;
    }
    const canRevealSearch = result.kind === "search" && result.searchRequest;
    if ((!scope && !canRevealSearch) || !["cell", "search"].includes(result.kind)) return;
    const controller = new AbortController();
    controllerRef.current = controller;
    setState("checking");
    try {
      const response = result.kind === "cell"
        ? await fetch(`/v1/moonphase/current/cells/${encodeURIComponent(result.slotId)}?${scopeParams(scope)}`, {
          credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store", signal: controller.signal,
        })
        : await fetch("/v1/evidence/search", {
          method: "POST", credentials: "same-origin",
          headers: { Accept: "application/json", "Content-Type": "application/json" },
          body: JSON.stringify(result.searchRequest), cache: "no-store", signal: controller.signal,
        });
      const current = await readJson(response);
      if (controller.signal.aborted) return;
      setFresh(current);
      setState("ready");
    } catch (error) {
      if (controller.signal.aborted) return;
      setState("error");
      if ([401, 403, 404].includes(error.status)) onAccessLost(error);
    }
  }

  const matches = result.kind === "search" ? fresh?.matches || [] : [];
  return <details className="e83-disclosure" open={initialOpen || undefined} onToggle={onToggle}>
    <summary>판별 사유와 원문 보기</summary>
    {state === "checking" && <p role="status">원문 열람 권한을 확인하는 중…</p>}
    {state === "error" && <p role="alert">원문을 불러올 수 없습니다. 다시 요청해 주세요.</p>}
    {state === "ready" && result.kind === "cell" && <>
      <p><strong>사유:</strong> {statusKo(fresh.reason || "사유 정보 없음")}</p>
      <EvidenceSpans spans={fresh.evidence || []} />
    </>}
    {state === "ready" && result.kind === "search" && <>
      <p><strong>출처:</strong> {fresh.source === "owner_local_pilot" ? "나의 대화 기록" : "테스트 근거"}</p>
      {fresh.reason && <p><strong>검색 사유:</strong> {statusKo(fresh.reason)}</p>}
      {matches.map((match, index) => <section className="e84-source-result" key={`${match.match_number || index}`}>
        <h4>{match.direct_match ? "직접 일치" : "유사 후보"} · 원문</h4>
        <p><strong>사유:</strong> {statusKo(match.reason || "사유 정보 없음")}</p>
        <EvidenceSpans spans={[match]} />
      </section>)}
      {fresh.decision === "abstain" && matches.length === 0 && <p>일치하는 원문이 없습니다.</p>}
    </>}
  </details>;
}

export default function EvidenceExplorer() {
  const [phase, setPhase] = useState("signed-out");
  const [identity, setIdentity] = useState(null);
  const [logoutUnconfirmed, setLogoutUnconfirmed] = useState(false);
  const [userId, setUserId] = useState("");
  const [password, setPassword] = useState("");
  const [conversations, setConversations] = useState([]);
  const [selectionGeneration, setSelectionGeneration] = useState(null);
  const [conversationChoice, setConversationChoice] = useState("");
  const [timeIndex, setTimeIndex] = useState("");
  const [query, setQuery] = useState("");
  const [projectStartDate, setProjectStartDate] = useState("");
  const [projectEndDate, setProjectEndDate] = useState("");
  const [projecting, setProjecting] = useState(false);
  const [mode, setMode] = useState("direct");
  const [currentScope, setCurrentScope] = useState(null);
  const [currentSnapshot, setCurrentSnapshot] = useState(null);
  const [moonphaseState, setMoonphaseState] = useState("Choose a conversation and time to load the current Moonphase.");
  const [result, setResult] = useState(null);
  const [reflectionRequest, setReflectionRequest] = useState(false);
  const [screen, setScreen] = useState(() => document.documentElement.dataset.screen);
  useEffect(() => {
    const listener=event=>setScreen(event.detail?.screen);
    document.addEventListener("eidos:screen-changed",listener);
    return()=>document.removeEventListener("eidos:screen-changed",listener);
  }, []);
  const [error, setError] = useState("");
  const [loadingSnapshot, setLoadingSnapshot] = useState(false);
  const [searching, setSearching] = useState(false);
  const requestGeneration = useRef(0);
  const identityGeneration = useRef(0);
  const optionsController = useRef(null);
  const snapshotController = useRef(null);
  const evidenceController = useRef(null);
  const animalDetailController = useRef(null);
  const animalDetailGeneration = useRef(0);
  const currentConversation = useMemo(() => conversations.find((item) => String(item.choice) === conversationChoice), [conversations, conversationChoice]);
  const wholeAnchor = useMemo(() => wholeMoonphaseAnchor({ selection_generation: selectionGeneration, conversations }), [selectionGeneration, conversations]);
  const timeOptions = conversationChoice === "all" && wholeAnchor ? [wholeAnchor.time] : currentConversation?.time_options || [];

  useEffect(() => () => {
    optionsController.current?.abort();
    snapshotController.current?.abort();
    evidenceController.current?.abort();
    animalDetailController.current?.abort();
  }, []);

  function clearAnimalDetail() {
    animalDetailController.current?.abort();
    animalDetailController.current = null;
    animalDetailGeneration.current += 1;
    document.dispatchEvent(new CustomEvent("eidos:animal-detail-result", { detail: { state: "cleared" } }));
  }

  function clearIdentityState(message = "Sign in to choose an available conversation.") {
    setReflectionRequest(false);
    identityGeneration.current += 1;
    requestGeneration.current += 1;
    optionsController.current?.abort();
    snapshotController.current?.abort();
    evidenceController.current?.abort();
    clearAnimalDetail();
    optionsController.current = null;
    snapshotController.current = null;
    evidenceController.current = null;
    setIdentity(null);
    setConversations([]);
    setSelectionGeneration(null);
    setConversationChoice("");
    setTimeIndex("");
    setQuery("");
    setProjectStartDate("");
    setProjectEndDate("");
    setMode("direct");
    setCurrentScope(null);
    setCurrentSnapshot(null);
    setResult(null);
    setError("");
    setSearching(false);
    setLoadingSnapshot(false);
    setProjecting(false);
    setMoonphaseState(message);
    clearVisibleMoonphase(message, false);
  }

  async function loadIdentityOptions(generation, kind = identity?.kind) {
    optionsController.current?.abort();
    const controller = new AbortController();
    optionsController.current = controller;
    try {
      try {
        const geometryResponse = await fetch("/v1/moonphase/geometry", {
          credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store", signal: controller.signal,
        });
        const geometry = await readApiJson(geometryResponse, "Approved Moonphase geometry is unavailable.");
        if (geometry.status !== "approved" || !Array.isArray(geometry.slots) || geometry.slots.length !== 10_800) {
          throw new Error("Approved Moonphase geometry is incomplete.");
        }
        publishApprovedMoonphaseGeometry(geometry);
      } catch (geometryError) {
        if (geometryError.name === "AbortError") throw geometryError;
        publishApprovedMoonphaseGeometry(null, "Approved fixed-slot geometry is unavailable.");
      }
      const options = await readJson(await fetch("/v1/evidence/options", {
        credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store", signal: controller.signal,
      }));
      if (generation !== identityGeneration.current) return;
      setSelectionGeneration(options.selection_generation);
      setConversations(options.conversations || []);
      setConversationChoice("");
      setTimeIndex("");
      setCurrentScope(null);
      setCurrentSnapshot(null);
      setResult(null);
      clearVisibleMoonphase();
      setMoonphaseState("Choose a conversation and time to load the current Moonphase.");
      setPhase(options.conversations?.length ? "ready" : "empty");
      const anchor = kind === "pilot" ? wholeMoonphaseAnchor(options) : null;
      if (anchor) {
        setConversationChoice("all");
        setTimeIndex("0");
        await loadCurrentSnapshot(anchor.choice, anchor.time, anchor.selectionGeneration, true);
      }
      return Boolean(anchor);
    } catch (loadError) {
      if (loadError.name === "AbortError" || generation !== identityGeneration.current) return;
      setError(loadError.message || "The evidence service is unavailable.");
      setPhase("error");
    } finally {
      if (optionsController.current === controller) optionsController.current = null;
    }
  }

  async function beginSession(kind, credentials = null) {
    if (logoutUnconfirmed) return;
    clearIdentityState();
    const generation = identityGeneration.current;
    setPhase("loading");
    setError("");
    const controller = new AbortController();
    optionsController.current = controller;
    try {
      const response = kind === "pilot"
        ? await fetch("/v1/session/login", {
          method: "POST", credentials: "same-origin",
          headers: { Accept: "application/json", "Content-Type": "application/json" },
          body: JSON.stringify({ user_id: credentials.user_id, password: credentials.password }),
          cache: "no-store", signal: controller.signal,
        })
        : await fetch("/v1/session", {
          method: "POST", credentials: "same-origin", headers: { Accept: "application/json" },
          cache: "no-store", signal: controller.signal,
        });
      if (!response.ok) throw new Error(kind === "pilot" ? "Pilot sign-in failed. Check the account details and try again." : "A local synthetic session is unavailable.");
      if (generation !== identityGeneration.current) return;
      setIdentity({ kind, userId: kind === "pilot" ? credentials.user_id : null });
      setPassword("");
      const hasMoonphase = await loadIdentityOptions(generation, kind);
      if (hasMoonphase && generation === identityGeneration.current && window.location.hash === "#account-app") window.location.hash = "#moonphase";
    } catch (sessionError) {
      if (sessionError.name === "AbortError" || generation !== identityGeneration.current) return;
      setIdentity(null);
      setConversations([]);
      setError(sessionError.message || "Sign-in is unavailable.");
      setPhase("signed-out");
    } finally {
      if (optionsController.current === controller) optionsController.current = null;
    }
  }

  async function signIn(event) {
    event.preventDefault();
    if (!userId.trim() || !password) return;
    await beginSession("pilot", { user_id: userId.trim(), password });
  }

  async function signOut() {
    const wasPilot = identity?.kind === "pilot";
    clearIdentityState();
    setPhase(wasPilot ? "loading" : "signed-out");
    if (!wasPilot) { window.location.hash = "#moonphase"; return; }
    setLogoutUnconfirmed(true);
    try {
      const response = await fetch("/v1/session/logout", {
        method: "POST", credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store",
      });
      if (!response.ok) throw new Error("logout not confirmed");
      setLogoutUnconfirmed(false);
      window.location.hash = "#moonphase";
    } catch {
      setError("Local evidence was cleared, but server sign-out could not be confirmed. Retry sign-out before another user signs in.");
    }
    setPhase("signed-out");
  }

  async function retryServerLogout() {
    try {
      const response = await fetch("/v1/session/logout", {
        method: "POST", credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store",
      });
      if (!response.ok) throw new Error("logout not confirmed");
      setLogoutUnconfirmed(false);
      setError("");
    } catch {
      setError("Server sign-out remains unconfirmed. Try again before another user signs in.");
    }
  }

  function clearEvidence() {
    setReflectionRequest(false);
    requestGeneration.current += 1;
    evidenceController.current?.abort();
    evidenceController.current = null;
    setSearching(false);
    setResult(null);
    setError("");
  }

  useEffect(() => { if (screen !== "moon" && reflectionRequest) clearEvidence(); }, [screen, reflectionRequest]);

  function clearSelection(message, notify = true) {
    setReflectionRequest(false);
    requestGeneration.current += 1;
    snapshotController.current?.abort();
    evidenceController.current?.abort();
    clearAnimalDetail();
    snapshotController.current = null;
    evidenceController.current = null;
    setCurrentScope(null);
    setCurrentSnapshot(null);
    setLoadingSnapshot(false);
    setSearching(false);
    setResult(null);
    setError("");
    setMoonphaseState(message);
    if (notify) clearVisibleMoonphase(message, false);
  }

  async function loadCurrentSnapshot(choice, time, requestedGeneration = selectionGeneration, whole = false) {
    if (requestedGeneration == null) return;
    requestGeneration.current += 1;
    const localGeneration = requestGeneration.current;
    snapshotController.current?.abort();
    evidenceController.current?.abort();
    clearAnimalDetail();
    const controller = new AbortController();
    snapshotController.current = controller;
    const scope = {
      choice: Number(choice), selectionGeneration: requestedGeneration,
      startUtc: time.start_utc || null, endUtc: time.end_utc || null,
    };
    setCurrentScope(scope);
    setCurrentSnapshot(null);
    setResult(null);
    setError("");
    setLoadingSnapshot(true);
    setSearching(false);
    setMoonphaseState("현재 월상을 불러오는 중…");
    clearVisibleMoonphase("현재 월상을 불러오는 중…", true);
    try {
      const snapshot = await readJson(await fetch(`/v1/moonphase/current?${scopeParams(scope)}`, {
        credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store", signal: controller.signal,
      }));
      if (localGeneration !== requestGeneration.current) return;
      if (whole && !isWholeMoonphase(snapshot, requestedGeneration)) {
        throw new Error("An all-conversation Moonphase is not available yet. Choose a conversation and time.");
      }
      setCurrentSnapshot(snapshot);
      setMoonphaseState(snapshot.status === "empty"
        ? "Current Moonphase is empty for the selected time."
        : `Current Moonphase loaded · ${snapshot.active_cell_count} active cells.`);
      publishVisibleMoonphase(snapshot);
    } catch (loadError) {
      if (loadError.name === "AbortError" || localGeneration !== requestGeneration.current) return;
      setCurrentScope(null);
      if (whole) { setConversationChoice(""); setTimeIndex(""); }
      setMoonphaseState(loadError.message || "The current Moonphase is unavailable.");
      setError(loadError.message || "The current Moonphase is unavailable.");
      clearVisibleMoonphase();
    } finally {
      if (localGeneration === requestGeneration.current) {
        setLoadingSnapshot(false);
        if (snapshotController.current === controller) snapshotController.current = null;
      }
    }
  }

  async function projectVisibleSelection(event) {
    event.preventDefault();
    if (identity?.kind !== "demo" || !currentConversation || selectionGeneration == null || !projectStartDate || !projectEndDate) return;
    if (projectEndDate < projectStartDate) {
      setError("End date must be the same as or later than start date.");
      return;
    }
    requestGeneration.current += 1;
    const localGeneration = requestGeneration.current;
    snapshotController.current?.abort();
    evidenceController.current?.abort();
    const controller = new AbortController();
    snapshotController.current = controller;
    setCurrentScope(null);
    setCurrentSnapshot(null);
    setResult(null);
    setError("");
    setProjecting(true);
    setLoadingSnapshot(true);
    setMoonphaseState("Projecting the selected conversation and period…");
    clearVisibleMoonphase("Projecting the selected conversation and period…", true);
    try {
      await readJson(await fetch("/v1/snapshots/project", {
        method: "POST",
        credentials: "same-origin",
        headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: JSON.stringify({
          conversation_choice: currentConversation.choice,
          selection_generation: selectionGeneration,
          start_date: projectStartDate,
          end_date: projectEndDate,
          timezone_name: "UTC",
        }),
        cache: "no-store",
        signal: controller.signal,
      }));
      if (localGeneration !== requestGeneration.current) return;
      setProjecting(false);
      const endExclusive = new Date(`${projectEndDate}T00:00:00.000Z`);
      endExclusive.setUTCDate(endExclusive.getUTCDate() + 1);
      await loadCurrentSnapshot(currentConversation.choice, {
        start_utc: `${projectStartDate}T00:00:00Z`,
        end_utc: endExclusive.toISOString().replace(".000Z", "Z"),
      });
    } catch (projectError) {
      if (projectError.name === "AbortError" || localGeneration !== requestGeneration.current) return;
      clearSelection(projectError.message || "The selected conversation or period is unavailable.");
      setError(projectError.message || "The selected conversation or period is unavailable.");
    } finally {
      if (localGeneration === requestGeneration.current) {
        setProjecting(false);
        if (snapshotController.current === controller) snapshotController.current = null;
      }
    }
  }

  async function openCell(slotId) {
    const scope = currentScope;
    if (mode === "semantic") {
      clearEvidence();
      setResult({ kind: "semantic-unavailable" });
      return;
    }
    if (!scope || !currentSnapshot) {
      setResult({ kind: "message", text: "Choose a current conversation and time before requesting cell evidence." });
      return;
    }
    evidenceController.current?.abort();
    const controller = new AbortController();
    evidenceController.current = controller;
    const localGeneration = ++requestGeneration.current;
    setSearching(true);
    setError("");
    setResult(null);
    try {
      const evidence = await readJson(await fetch(
        `/v1/moonphase/current/cells/${encodeURIComponent(slotId)}?${scopeParams(scope)}`,
        { credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store", signal: controller.signal },
      ));
      if (localGeneration === requestGeneration.current) setResult({ kind: "cell", evidence, slotId });
    } catch (requestError) {
      if (requestError.name === "AbortError" || localGeneration !== requestGeneration.current) return;
      setResult(null);
      setError(requestError.message || "The evidence service is unavailable.");
      if (requestError.status === 404) clearSelection(requestError.message);
    } finally {
      if (localGeneration === requestGeneration.current) {
        setSearching(false);
        if (evidenceController.current === controller) evidenceController.current = null;
      }
    }
  }

  useEffect(() => {
    const listener = (event) => {
      const slotId = event.detail?.slotId;
      if (typeof slotId === "string") {
        setReflectionRequest(document.documentElement.dataset.auth === "signed-in" && document.documentElement.dataset.screen === "moon");
        void openCell(slotId);
      }
    };
    const clear = (event) => {
      const message = event.detail?.message || "The current selection changed. Choose a conversation and time again.";
      if (event.detail?.preserveSelection) {
        setCurrentSnapshot(null);
        setResult(null);
        setError("");
        setMoonphaseState(message);
        return;
      }
      clearSelection(message, false);
    };
    document.addEventListener("eidos:open-current-cell", listener);
    document.addEventListener("eidos:clear-visible-moonphase", clear);
    return () => {
      document.removeEventListener("eidos:open-current-cell", listener);
      document.removeEventListener("eidos:clear-visible-moonphase", clear);
    };
  }, [currentScope, currentSnapshot, mode]);

  async function submit(event) {
    setReflectionRequest(false);
    event.preventDefault();
    const pilotSearch = identity?.kind === "pilot";
    const searchGeneration = pilotSearch ? selectionGeneration : currentScope?.selectionGeneration;
    if ((!pilotSearch && identity?.kind !== "demo") || searchGeneration == null
        || (!pilotSearch && !currentScope) || (!pilotSearch && mode !== "direct") || !query.trim()) return;
    evidenceController.current?.abort();
    const controller = new AbortController();
    evidenceController.current = controller;
    const localGeneration = ++requestGeneration.current;
    setSearching(true);
    setError("");
    setResult(null);
    const body = pilotSearch
      ? { selection_generation: searchGeneration, query_text: query.trim() }
      : {
        conversation_choice: currentScope.choice,
        selection_generation: currentScope.selectionGeneration,
        query_text: query.trim(),
      };
    if (pilotSearch) {
      if (currentConversation && conversationChoice !== "all") body.conversation_choice = currentConversation.choice;
    }
    if (currentScope?.startUtc && currentScope?.endUtc) {
      body.start_utc = currentScope.startUtc;
      body.end_utc = currentScope.endUtc;
    }
    try {
      const search = await readJson(await fetch("/v1/evidence/search", {
        method: "POST", credentials: "same-origin",
        headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: JSON.stringify(body), cache: "no-store", signal: controller.signal,
      }));
      if (localGeneration === requestGeneration.current) setResult({ kind: "search", search, searchRequest: body });
    } catch (searchError) {
      if (searchError.name !== "AbortError" && localGeneration === requestGeneration.current) {
        setError(searchError.message || "The evidence service is unavailable.");
        if ([401, 403, 404].includes(searchError.status)) {
          clearSelection(searchError.message);
          setError(searchError.message);
        }
      }
    } finally {
      if (localGeneration === requestGeneration.current) {
        setSearching(false);
        if (evidenceController.current === controller) evidenceController.current = null;
      }
    }
  }

  async function requestAnimalDetail(axisId) {
    const scope = currentScope;
    if (!scope || !currentSnapshot || typeof axisId !== "string") {
      document.dispatchEvent(new CustomEvent("eidos:animal-detail-result", {
        detail: { axisId, state: "error", message: "Choose an available conversation and time first." },
      }));
      return;
    }
    animalDetailController.current?.abort();
    const controller = new AbortController();
    animalDetailController.current = controller;
    const generation = ++animalDetailGeneration.current;
    document.dispatchEvent(new CustomEvent("eidos:animal-detail-result", { detail: { axisId, state: "pending" } }));
    try {
      const response = await readJson(await fetch(
        `/v1/moonphase/current/animals/${encodeURIComponent(axisId)}/detail?${scopeParams(scope)}`,
        { credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store", signal: controller.signal },
      ));
      if (generation === animalDetailGeneration.current) {
        document.dispatchEvent(new CustomEvent("eidos:animal-detail-result", { detail: { axisId, state: "result", response } }));
      }
    } catch (detailError) {
      if (detailError.name === "AbortError" || generation !== animalDetailGeneration.current) return;
      const message = detailError.message || "Animal detail is unavailable.";
      if ([401, 403, 404].includes(detailError.status)) clearSelection(message);
      document.dispatchEvent(new CustomEvent("eidos:animal-detail-result", { detail: { axisId, state: "error", message } }));
    } finally {
      if (generation === animalDetailGeneration.current && animalDetailController.current === controller) {
        animalDetailController.current = null;
      }
    }
  }

  useEffect(() => {
    const request = (event) => {
      const axisId = event.detail?.axisId;
      if (typeof axisId === "string") void requestAnimalDetail(axisId);
    };
    const clear = () => clearAnimalDetail();
    document.addEventListener("eidos:request-animal-detail", request);
    document.addEventListener("eidos:clear-animal-detail", clear);
    return () => {
      document.removeEventListener("eidos:request-animal-detail", request);
      document.removeEventListener("eidos:clear-animal-detail", clear);
    };
  }, [currentScope, currentSnapshot]);

  const onChoiceChange = (choice) => {
    clearSelection("Choose a time to load the current Moonphase.");
    setConversationChoice(choice);
    setTimeIndex("");
    if (choice === "all" && wholeAnchor) {
      setTimeIndex("0");
      void loadCurrentSnapshot(wholeAnchor.choice, wholeAnchor.time, wholeAnchor.selectionGeneration, true);
    }
  };
  const onTimeChange = (index) => {
    const time = index === "" ? null : timeOptions[Number(index)];
    setTimeIndex(index);
    if (time && conversationChoice === "all" && wholeAnchor) void loadCurrentSnapshot(wholeAnchor.choice, time, wholeAnchor.selectionGeneration, true);
    else if (time && currentConversation) void loadCurrentSnapshot(currentConversation.choice, time);
    else clearSelection("Choose a conversation and time to load the current Moonphase.");
  };

  const cellResult = result?.kind === "cell" ? result.evidence : null;
  const searchResult = result?.kind === "search" ? result.search : null;
  const reflectionSlot = identity && screen === "moon" && reflectionRequest ? document.getElementById("reflection-evidence-slot") : null;

  return <section className="panel e83-explorer" aria-labelledby="e83-heading">
    <div className="e83-heading">
      <div><p className="eyebrow">나의 데이터</p><h2 id="e83-heading">기록</h2></div>
      {identity ? <div className="e98-session"><span className="pill pill-muted">{identity.kind === "pilot" ? "로그인됨" : "테스트 계정"}</span>
        </div> : <span className="pill pill-muted">파일럿 이용</span>}
    </div>
    <p className="e83-help">월상을 이루는 대화 기록을 찾아볼 수 있습니다.</p>
    {!identity && phase !== "loading" && createPortal(<div className="e98-login-wrap">
      <form className="e98-login" onSubmit={signIn}>
        <div className="e83-field"><label htmlFor="e98-user-id">사용자 ID</label><input id="e98-user-id" name="user_id" value={userId} onChange={(event) => setUserId(event.target.value)} autoComplete="username" required /></div>
        <div className="e83-field"><label htmlFor="e98-password">비밀번호</label><input id="e98-password" name="password" type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" required /></div>
        <button className="button button-primary" type="submit" disabled={logoutUnconfirmed || !userId.trim() || !password}>로그인</button>
      </form>
      {error && <p className="e83-state e83-error" role="alert">{messageKo(error)}</p>}
      {logoutUnconfirmed && <button className="button button-secondary" type="button" onClick={() => void retryServerLogout()}>로그아웃 다시 시도</button>}
      <button className="button button-secondary e98-demo-login" type="button" disabled={logoutUnconfirmed} onClick={() => void beginSession("demo")}>테스트 계정으로 시작</button>
    </div>, document.getElementById("account-auth-slot"))}
    {!identity && <p className="e83-state"><a href="#account-app">로그인</a>하여 기록을 확인하세요.</p>}
    {identity?.kind === "demo" && <div className="e83-mode" role="group" aria-label="근거 검색 방식">
      <button type="button" aria-pressed={mode === "direct"} onClick={() => { setMode("direct"); setResult(null); setError(""); }}>직접 근거</button>
      <button type="button" aria-pressed={mode === "semantic"} onClick={() => { setMode("semantic"); setResult({ kind: "semantic-unavailable" }); setError(""); }}>의미 검색 · 지원 예정</button>
      <span>이 테스트에서는 의미 검색을 지원하지 않습니다. 검색은 관측값에 영향을 주지 않습니다.</span>
    </div>}
    {phase === "loading" && <p className="e83-state" role="status">대화 기록을 불러오는 중…</p>}
    {identity && phase === "empty" && <p className="e83-state" role="status">열람 가능한 대화 기록이 없습니다.</p>}
    {identity && phase === "error" && <div className="e83-error-wrap"><p className="e83-state e83-error" role="alert">{messageKo(error)}</p><button className="button button-secondary" type="button" onClick={() => void loadIdentityOptions(identityGeneration.current)}>다시 불러오기</button></div>}
    {identity?.kind === "pilot" && <RecordFilesPanel><PilotImportProgress /></RecordFilesPanel>}
    {identity && phase === "ready" && <details className="records-query-details"><summary>{"기록 검색"}</summary><div className="e83-form">
      <div className="e83-field"><label htmlFor="e83-conversation">대화</label><select id="e83-conversation" value={conversationChoice} onChange={(event) => onChoiceChange(event.target.value)}>
        <option value="">대화 선택</option>
        {identity.kind === "pilot" && wholeAnchor && <option value="all">전체 대화 · 현재 월상</option>}
        {conversations.map((item) => <option key={item.choice} value={item.choice}>{optionKo(item.label)}</option>)}
      </select></div>
      <div className="e83-field"><label htmlFor="e83-time">기간</label><select id="e83-time" value={timeIndex} onChange={(event) => onTimeChange(event.target.value)} disabled={!currentConversation && conversationChoice !== "all"}>
        <option value="">기간 선택</option>
        {timeOptions.map((item, index) => <option key={`${item.label}-${index}`} value={index}>{optionKo(item.label)}</option>)}
      </select></div>
      {identity.kind === "demo" ? <form className="e83-project-form" onSubmit={projectVisibleSelection}>
        <p className="support-note">선택한 테스트 대화를 월상에 표시합니다.</p>
        <div className="form-row">
          <div className="e83-field"><label htmlFor="e92-start-date">시작일 · UTC 포함</label><input id="e92-start-date" type="date" value={projectStartDate} onChange={(event) => { setProjectStartDate(event.target.value); clearSelection("Projection period changed. Project again to view the current Moonphase."); }} required /></div>
          <div className="e83-field"><label htmlFor="e92-end-date">종료일 · UTC 포함</label><input id="e92-end-date" type="date" value={projectEndDate} onChange={(event) => { setProjectEndDate(event.target.value); clearSelection("Projection period changed. Project again to view the current Moonphase."); }} required /></div>
        </div>
        <button className="button button-primary" type="submit" disabled={!currentConversation || selectionGeneration == null || projecting || loadingSnapshot}>{projecting ? "월상 생성 중…" : "선택한 대화 표시"}</button>
      </form> : <p className="e98-readonly-note">저장된 월상을 살펴보세요. 빛을 선택하면 근거를 확인할 수 있습니다.</p>}
      <p className={`e83-moonphase-state${error ? " e83-error" : ""}`} role={error ? "alert" : "status"}>{loadingSnapshot ? "현재 월상을 불러오는 중…" : messageKo(error || moonphaseState)}</p>
      {identity.kind === "demo" && <form className="e83-query-form" onSubmit={submit}>
        <label htmlFor="e83-query">근거 검색어</label><input id="e83-query" value={query} onChange={(event) => { clearEvidence(); setQuery(event.target.value); }} maxLength={512} autoComplete="off" />
        <button className="button button-primary" type="submit" disabled={searching || mode !== "direct" || !currentScope || !query.trim()}>{searching ? "확인 중…" : "직접 근거 확인"}</button>
      </form>}
      {identity.kind === "pilot" && <form className="e83-query-form e102-pilot-search" onSubmit={submit}>
        <label htmlFor="e83-query">내 기록 검색</label>
        <input id="e83-query" value={query} onChange={(event) => { clearEvidence(); setQuery(event.target.value); }} maxLength={512} autoComplete="off" />
        <p className="e102-search-help">전체 기록을 검색하거나 대화와 기간을 선택해 범위를 좁힐 수 있습니다. 직접 일치와 의미상 유사한 결과를 함께 표시합니다.</p>
        <button className="button button-primary" type="submit" disabled={searching || selectionGeneration == null || !query.trim()}>{searching ? "검색 중…" : "내 기록 검색"}</button>
      </form>}
    </div></details>}
    {searching && <p className="e83-state" role="status">열람 가능한 근거를 확인하는 중…</p>}
    {error && phase === "ready" && <p className="e83-state e83-error" role="alert">{messageKo(error)}</p>}
    {result && !reflectionSlot && <section className="e83-result" aria-live="polite">
      <h3>{result.kind === "semantic-unavailable" ? "의미 검색 결과 없음" : result.kind === "message" ? "대화 선택 필요" : cellResult ? cellResult.status === "observed" ? "셀의 직접 근거" : "선택 기간에 관측 없음" : searchResult?.decision === "direct" ? "직접 일치 근거" : searchResult?.decision === "candidate" ? identity?.kind === "pilot" ? "의미상 유사한 결과" : "근거 후보" : searchResult?.decision === "abstain" ? "일치 결과 없음" : "직접 근거 결과"}</h3>
      {result.kind === "semantic-unavailable" && <p>현재 테스트에서는 의미 검색 결과를 제공하지 않습니다.</p>}
      {result.kind === "message" && <p>{messageKo(result.text)}</p>}
      {cellResult?.status === "unobserved" && <p>선택 기간에는 해당 셀의 직접 근거가 없습니다.</p>}
      {searchResult?.decision === "abstain" && <p>직접 일치하거나 유사한 기록이 없습니다.</p>}
      {searchResult && searchResult.matches.length > 0 && <>
        <SearchMatches matches={searchResult.matches} onOpenCell={openCell} />
        <p className="e84-no-mutation">검색 결과는 월상의 점등이나 분석 결과를 변경하지 않습니다.</p>
      </>}
      {(cellResult || searchResult) && <CurrentEvidenceDisclosure key={requestGeneration.current} result={result} scope={currentScope}
        onAccessLost={(accessError) => clearSelection(accessError.message)} />}
    </section>}
    {reflectionSlot && (searching || error || result) && createPortal(<section className="reflection-cell-evidence" aria-label="선택한 빛의 근거" aria-live="polite">
      <div className="reflection-evidence-heading"><h3>점등 근거</h3><button type="button" className="welcome-entry-link" onClick={clearEvidence}>감추기</button></div>
      {searching && <p role="status">근거 확인 중…</p>}
      {error && <p role="alert">{messageKo(error)}</p>}
      {result?.kind==="message" && <p>{messageKo(result.text)}</p>}
      {cellResult?.status==="unobserved" && <p>선택 기간에는 해당 셀의 직접 근거가 없습니다.</p>}
      {cellResult && <CurrentEvidenceDisclosure key={requestGeneration.current} result={result} scope={currentScope} initialOpen={true}
        onAccessLost={accessError=>clearSelection(accessError.message)} />}
    </section>, reflectionSlot)}
    <AccountShell identity={identity} onSignOut={signOut} />
  </section>;
}
