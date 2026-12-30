import { statusKo, messageKo, optionKo } from "../ui-ko.js";
import RecordFilesPanel from "./record-files-panel.jsx";
import AccountShell from "./account-shell.jsx";
import { navigateTo, screenForHash } from "../navigation.js";
import React, { useEffect, useMemo, useRef, useState } from "react";
import { clearVisibleMoonphase, publishApprovedMoonphaseGeometry, publishDirectionalMoonphaseCurrent, publishDirectionalMoonphaseGeometry, publishVisibleMoonphase } from "../moonphase/current-evidence.js";
import { presentFusionMatch } from "./evidence-search-result.js";
import { readApiJson, readEvidenceJson as readJson, scopeParams, wholeMoonphaseAnchor, isWholeMoonphase } from "../api/client.js";
import PilotImportProgress from "./pilot-import-progress.jsx";
import PilotDeletionPanel from "./pilot-deletion-panel.jsx";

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

function CurrentEvidenceDisclosure({ result, scope, onAccessLost }) {
  const [fresh, setFresh] = useState(null);
  const [state, setState] = useState("closed");
  const controllerRef = useRef(null);
  useEffect(() => () => controllerRef.current?.abort(), []);

  async function onToggle(event) {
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
  return <details className="e83-disclosure" onToggle={onToggle}>
    <summary>판별 사유와 원문 보기</summary>
    {state === "checking" && <p role="status">원문 열람 권한을 확인하는 중…</p>}
    {state === "error" && <p role="alert">원문을 불러올 수 없습니다. 다시 요청해 주세요.</p>}
    {state === "ready" && result.kind === "cell" && <>
      <p><strong>사유:</strong> {statusKo(fresh.reason || "사유 정보 없음")}</p>
      <EvidenceSpans spans={fresh.evidence || []} />
    </>}
    {state === "ready" && result.kind === "search" && <>
      <p><strong>출처:</strong> 나의 대화 기록</p>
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
  const [sessionTransition, setSessionTransition] = useState(false);
  const [identity, setIdentity] = useState(null);
  const [logoutUnconfirmed, setLogoutUnconfirmed] = useState(false);
  const [userId, setUserId] = useState("");
  const [password, setPassword] = useState("");
  const [conversations, setConversations] = useState([]);
  const [selectionGeneration, setSelectionGeneration] = useState(null);
  const [conversationChoice, setConversationChoice] = useState("");
  const [timeIndex, setTimeIndex] = useState("");
  const [query, setQuery] = useState("");
  const [pilotDataGeneration, setPilotDataGeneration] = useState(0);
  const [currentScope, setCurrentScope] = useState(null);
  const [currentSnapshot, setCurrentSnapshot] = useState(null);
  const [moonphaseState, setMoonphaseState] = useState("Choose a conversation and time to load the current Moonphase.");
  const [result, setResult] = useState(null);
  const [screen, setScreen] = useState(() => document.documentElement.dataset.screen);
  useEffect(() => {
    const listener=event=>setScreen(event.detail?.screen);
    document.addEventListener("eidos:screen-changed",listener);
    return()=>document.removeEventListener("eidos:screen-changed",listener);
  }, []);
  useEffect(() => {
    document.dispatchEvent(new CustomEvent("eidos:record-state", {detail: !identity ? null : sessionTransition || phase==="loading" ? "loading" : phase==="empty" ? "empty" : phase==="error" ? "error" : null}));
  }, [identity,phase,sessionTransition]);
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
    setSessionTransition(false);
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
    setCurrentScope(null);
    setCurrentSnapshot(null);
    setResult(null);
    setError("");
    setSearching(false);
    setLoadingSnapshot(false);
    setMoonphaseState(message);
    clearVisibleMoonphase(message, false);
  }

  async function loadIdentityOptions(generation) {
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
      try {
        const directionalResponse = await fetch("/v1/moonphase/directional-geometry", {
          credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store", signal: controller.signal,
        });
        const directionalGeometry = await readApiJson(directionalResponse, "Approved directional geometry is unavailable.");
        if (directionalGeometry.status !== "approved" || directionalGeometry.position_count !== 1_080_000) {
          throw new Error("Approved directional geometry is incomplete.");
        }
        publishDirectionalMoonphaseGeometry(directionalGeometry);
      } catch (geometryError) {
        if (geometryError.name === "AbortError") throw geometryError;
        publishDirectionalMoonphaseGeometry(null, "Approved directional geometry is unavailable.");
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
      const anchor = wholeMoonphaseAnchor(options);
      if (anchor) {
        setConversationChoice("all");
        setTimeIndex("0");
        await loadCurrentSnapshot(anchor.choice, anchor.time, anchor.selectionGeneration, true);
      }
      return anchor ? true : options.conversations?.length === 0 ? "empty" : false;
    } catch (loadError) {
      if (loadError.name === "AbortError" || generation !== identityGeneration.current) return;
      setError(loadError.message || "The evidence service is unavailable.");
      setPhase("error");
    } finally {
      if (optionsController.current === controller) optionsController.current = null;
    }
  }

  async function beginSession(credentials) {
    if (logoutUnconfirmed || sessionTransition) return;
    clearIdentityState();
    setSessionTransition(true);
    const generation = identityGeneration.current;
    setPhase("loading");
    setError("");
    const controller = new AbortController();
    optionsController.current = controller;
    try {
      const response = await fetch("/v1/session/login", {
        method: "POST", credentials: "same-origin",
        headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: JSON.stringify({ user_id: credentials.user_id, password: credentials.password }),
        cache: "no-store", signal: controller.signal,
      });
      if (!response.ok) throw new Error("Pilot sign-in failed. Check the account details and try again.");
      if (generation !== identityGeneration.current) return;
      setIdentity({ kind: "pilot", userId: credentials.user_id });
      setPassword("");
      if (screenForHash(window.location.hash) === "account") navigateTo("#moonphase");
      await loadIdentityOptions(generation);
    } catch (sessionError) {
      if (sessionError.name === "AbortError" || generation !== identityGeneration.current) return;
      setIdentity(null);
      setConversations([]);
      setError(sessionError.message || "Sign-in is unavailable.");
      setPhase("signed-out");
    } finally {
      if (generation === identityGeneration.current) setSessionTransition(false);
      if (optionsController.current === controller) optionsController.current = null;
    }
  }

  async function signIn(event) {
    event.preventDefault();
    if (!userId.trim() || !password) return;
    await beginSession({ user_id: userId.trim(), password });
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
    requestGeneration.current += 1;
    evidenceController.current?.abort();
    evidenceController.current = null;
    setSearching(false);
    setResult(null);
    setError("");
  }

  useEffect(() => { if (screen !== "account") clearEvidence(); }, [screen]);

  function clearSelection(message, notify = true) {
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

  async function refreshAfterDeletion() {
    setPilotDataGeneration((current) => current + 1);
    clearSelection("Deletion completed. Refreshing your current records.");
    setQuery("");
    setPhase("loading");
    await loadIdentityOptions(identityGeneration.current);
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
      // The directional API requires an exact period. Use the current snapshot's
      // server-confirmed UTC boundaries, including for the whole-selection view.
      const directionalScope = { ...scope, startUtc: snapshot.start_utc, endUtc: snapshot.end_utc };
      try {
        const directional = await readJson(await fetch(`/v1/moonphase/current/directional?${scopeParams(directionalScope)}`, {
          credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store", signal: controller.signal,
        }));
        if (localGeneration !== requestGeneration.current) return;
        if (directional.selection_generation !== requestedGeneration
            || !["ready", "empty"].includes(directional.status) || !Array.isArray(directional.lights)) {
          throw new Error("Current directional result is unavailable.");
        }
        publishDirectionalMoonphaseCurrent(directional);
      } catch (directionalError) {
        if (directionalError.name === "AbortError" || localGeneration !== requestGeneration.current) return;
        // A missing directional cache must not alter the existing personal UI.
        publishDirectionalMoonphaseCurrent({ status: "unavailable", selection_generation: requestedGeneration, lights: [] });
      }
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

  async function openCell(slotId) {
    const scope = currentScope;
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
  }, [currentScope, currentSnapshot]);

  async function submit(event) {
    event.preventDefault();
    if (!identity || selectionGeneration == null || !query.trim()) return;
    evidenceController.current?.abort();
    const controller = new AbortController();
    evidenceController.current = controller;
    const localGeneration = ++requestGeneration.current;
    setSearching(true);
    setError("");
    setResult(null);
    const body = { selection_generation: selectionGeneration, query_text: query.trim() };
    if (currentConversation && conversationChoice !== "all") body.conversation_choice = currentConversation.choice;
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

  const loginForm = sessionTransition ? <p className="e83-state" role="status">월상을 불러오는 중…</p> : !identity && phase !== "loading" ? <div className="e98-login-wrap">
      <form className="e98-login" onSubmit={signIn}>
        <div className="e83-field"><label htmlFor="e98-user-id">사용자 ID</label><input id="e98-user-id" name="user_id" value={userId} onChange={(event) => setUserId(event.target.value)} autoComplete="username" required /></div>
        <div className="e83-field"><label htmlFor="e98-password">비밀번호</label><input id="e98-password" name="password" type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" required /></div>
        <button className="button button-primary" type="submit" disabled={logoutUnconfirmed || !userId.trim() || !password}>로그인</button>
      </form>
      {error && <p className="e83-state e83-error" role="alert">{messageKo(error)}</p>}
      {logoutUnconfirmed && <button className="button button-secondary" type="button" onClick={() => void retryServerLogout()}>로그아웃 다시 시도</button>}
    </div> : !identity ? <p role="status">로그인 중…</p> : null;

  const records = <section className="panel e83-explorer" aria-labelledby="e83-heading">
    <div className="e83-heading">
      <div><p className="eyebrow">나의 데이터</p><h2 id="e83-heading">기록</h2></div>
      {identity ? <div className="e98-session"><span className="pill pill-muted">로그인됨</span>
        </div> : <span className="pill pill-muted">파일럿 이용</span>}
    </div>
    <p className="e83-help">월상을 이루는 대화 기록을 찾아볼 수 있습니다.</p>
    {!identity && <p className="e83-state"><a href="#account-app">로그인</a>하여 기록을 확인하세요.</p>}
    {phase === "loading" && <p className="e83-state" role="status">대화 기록을 불러오는 중…</p>}
    {identity && phase === "empty" && <p className="e83-state" role="status">열람 가능한 대화 기록이 없습니다.</p>}
    {identity && phase === "error" && <div className="e83-error-wrap"><p className="e83-state e83-error" role="alert">{messageKo(error)}</p><button className="button button-secondary" type="button" onClick={() => void loadIdentityOptions(identityGeneration.current)}>다시 불러오기</button></div>}
    {identity?.kind === "pilot" && <RecordFilesPanel onUpload={()=>{window.location.hash="#record-registration";}}>
      <PilotImportProgress key={pilotDataGeneration} />
      <PilotDeletionPanel
        onDeletionComplete={refreshAfterDeletion}
        onAccessLost={(accessError) => clearIdentityState(accessError.message || "Pilot access is no longer available.")}
      />
    </RecordFilesPanel>}
    {identity && phase === "ready" && <details className="records-query-details"><summary>기록 검색</summary><div className="e83-form">
      <div className="e83-field"><label htmlFor="e83-conversation">대화</label><select id="e83-conversation" value={conversationChoice} onChange={(event) => onChoiceChange(event.target.value)}>
        <option value="">대화 선택</option>
        {identity.kind === "pilot" && wholeAnchor && <option value="all">전체 대화 · 현재 월상</option>}
        {conversations.map((item) => <option key={item.choice} value={item.choice}>{optionKo(item.label)}</option>)}
      </select></div>
      <div className="e83-field"><label htmlFor="e83-time">기간</label><select id="e83-time" value={timeIndex} onChange={(event) => onTimeChange(event.target.value)} disabled={!currentConversation && conversationChoice !== "all"}>
        <option value="">기간 선택</option>
        {timeOptions.map((item, index) => <option key={`${item.label}-${index}`} value={index}>{optionKo(item.label)}</option>)}
      </select></div>
      <p className="e98-readonly-note">저장된 월상을 살펴보세요. 빛을 선택하면 근거를 확인할 수 있습니다.</p>
      <p className={`e83-moonphase-state${error ? " e83-error" : ""}`} role={error ? "alert" : "status"}>{loadingSnapshot ? "현재 월상을 불러오는 중…" : messageKo(error || moonphaseState)}</p>
      {identity.kind === "pilot" && <form className="e83-query-form e102-pilot-search" onSubmit={submit}>
        <label htmlFor="e83-query">내 기록 검색</label>
        <input id="e83-query" value={query} onChange={(event) => { clearEvidence(); setQuery(event.target.value); }} maxLength={512} autoComplete="off" />
        <p className="e102-search-help">전체 기록을 검색하거나 대화와 기간을 선택해 범위를 좁힐 수 있습니다. 직접 일치와 의미상 유사한 결과를 함께 표시합니다.</p>
        <button className="button button-primary" type="submit" disabled={searching || selectionGeneration == null || !query.trim()}>{searching ? "검색 중…" : "내 기록 검색"}</button>
      </form>}
    </div></details>}
    {searching && <p className="e83-state" role="status">열람 가능한 근거를 확인하는 중…</p>}
    {error && phase === "ready" && <p className="e83-state e83-error" role="alert">{messageKo(error)}</p>}
    {result && <section className="e83-result" aria-live="polite">
      <h3>{result.kind === "message" ? "대화 선택 필요" : cellResult ? cellResult.status === "observed" ? "셀의 직접 근거" : "선택 기간에 관측 없음" : searchResult?.decision === "direct" ? "직접 일치 근거" : searchResult?.decision === "candidate" ? "의미상 유사한 결과" : searchResult?.decision === "abstain" ? "일치 결과 없음" : "직접 근거 결과"}</h3>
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
  </section>;
  return <AccountShell identity={identity} pending={sessionTransition} onSignOut={signOut} open={screen === "account"} loginForm={loginForm} records={sessionTransition ? null : records} />;
}
