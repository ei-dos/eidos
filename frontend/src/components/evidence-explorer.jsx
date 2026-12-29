import RecordFilesPanel from "./record-files-panel.jsx";
import { createPortal } from "react-dom";
import AccountShell from "./account-shell.jsx";
import React, { useEffect, useMemo, useRef, useState } from "react";
import { clearVisibleMoonphase, publishApprovedMoonphaseGeometry, publishVisibleMoonphase } from "../moonphase/current-evidence.js";
import { presentFusionMatch } from "./evidence-search-result.js";
import { readApiJson, readEvidenceJson as readJson, scopeParams, wholeMoonphaseAnchor, isWholeMoonphase } from "../api/client.js";
import PilotImportProgress from "./pilot-import-progress.jsx";

function EvidenceSpans({ spans }) {
  if (!spans?.length) return <p>No permitted source span is available.</p>;
  return <div className="e83-source-list">{spans.map((span, index) => <article className="e83-source-item" key={`${span.start_offset}-${span.end_offset}-${index}`}>
    <p><strong>Source role:</strong> {span.source_role || "user"}</p>
    {span.source_time_state && <p><strong>Time:</strong> {span.source_time_state === "known" ? span.source_time_utc || "Known time unavailable" : "Unknown time"}</p>}
    <p><strong>Text span:</strong> [{span.start_offset}, {span.end_offset})</p>
    <blockquote>{span.exact_text}</blockquote>
  </article>)}</div>;
}

function SearchMatches({ matches, onOpenCell }) {
  return <div className="e84-matches">{matches.map((match, index) => {
    const presentation = presentFusionMatch(match);
    return <article className="e84-match" key={`${match.match_number || index}`}>
      <h4>{presentation.label}</h4>
      <p>{presentation.cellLabel}</p>
      <p>{presentation.brightnessLabel}</p>
      {match.slot_id != null && <button className="button button-secondary" type="button" onClick={() => onOpenCell(match.slot_id)}>
        Open matching Moonphase cell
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
    <summary>Reveal reason and exact approved source spans</summary>
    {state === "checking" && <p role="status">Checking current access to source evidence…</p>}
    {state === "error" && <p role="alert">Source evidence is unavailable. Request it again.</p>}
    {state === "ready" && result.kind === "cell" && <>
      <p><strong>Reason:</strong> {(fresh.reason || "No abstention reason supplied.").replaceAll("_", " ")}</p>
      <EvidenceSpans spans={fresh.evidence || []} />
    </>}
    {state === "ready" && result.kind === "search" && <>
      <p><strong>Source:</strong> {fresh.source === "owner_local_pilot" ? "Your authorized local records" : "Approved synthetic evidence"}</p>
      {fresh.reason && <p><strong>Search reason:</strong> {fresh.reason.replaceAll("_", " ")}</p>}
      {matches.map((match, index) => <section className="e84-source-result" key={`${match.match_number || index}`}>
        <h4>{match.direct_match ? "Direct match" : "Candidate"} · approved span</h4>
        <p><strong>Reason:</strong> {String(match.reason || "No reason supplied.").replaceAll("_", " ")}</p>
        <EvidenceSpans spans={[match]} />
      </section>)}
      {fresh.decision === "abstain" && matches.length === 0 && <p>No matching source span was returned.</p>}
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
    requestGeneration.current += 1;
    evidenceController.current?.abort();
    evidenceController.current = null;
    setSearching(false);
    setResult(null);
    setError("");
  }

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
    setMoonphaseState("Loading the current Moonphase…");
    clearVisibleMoonphase("Loading the current Moonphase…", true);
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
      if (typeof slotId === "string") void openCell(slotId);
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
  return <section className="panel e83-explorer" aria-labelledby="e83-heading">
    <div className="e83-heading">
      <div><p className="eyebrow">Your data</p><h2 id="e83-heading">Records</h2></div>
      {identity ? <div className="e98-session"><span className="pill pill-muted">{identity.kind === "pilot" ? "Signed in" : "Synthetic demo"}</span>
        </div> : <span className="pill pill-muted">Pilot access</span>}
    </div>
    <p className="e83-help">Explore the conversations behind your Moonphase and choose the time shown.</p>
    {!identity && phase !== "loading" && createPortal(<div className="e98-login-wrap">
      <form className="e98-login" onSubmit={signIn}>
        <div className="e83-field"><label htmlFor="e98-user-id">사용자 ID</label><input id="e98-user-id" name="user_id" value={userId} onChange={(event) => setUserId(event.target.value)} autoComplete="username" required /></div>
        <div className="e83-field"><label htmlFor="e98-password">비밀번호</label><input id="e98-password" name="password" type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" required /></div>
        <button className="button button-primary" type="submit" disabled={logoutUnconfirmed || !userId.trim() || !password}>로그인</button>
      </form>
      {error && <p className="e83-state e83-error" role="alert">{error}</p>}
      {logoutUnconfirmed && <button className="button button-secondary" type="button" onClick={() => void retryServerLogout()}>Retry server sign-out</button>}
      <button className="button button-secondary e98-demo-login" type="button" disabled={logoutUnconfirmed} onClick={() => void beginSession("demo")}>Continue with synthetic demo</button>
    </div>, document.getElementById("account-auth-slot"))}
    {!identity && <p className="e83-state"><a href="#account-app">Sign in through Account</a> to access your records.</p>}
    {identity?.kind === "demo" && <div className="e83-mode" role="group" aria-label="Evidence mode">
      <button type="button" aria-pressed={mode === "direct"} onClick={() => { setMode("direct"); setResult(null); setError(""); }}>Direct evidence</button>
      <button type="button" aria-pressed={mode === "semantic"} onClick={() => { setMode("semantic"); setResult({ kind: "semantic-unavailable" }); setError(""); }}>Semantic · unavailable</button>
      <span>Semantic search is unavailable in M5. Mode changes never change observations.</span>
    </div>}
    {phase === "loading" && <p className="e83-state" role="status">Loading available conversations…</p>}
    {identity && phase === "empty" && <p className="e83-state" role="status">No eligible conversations are available.</p>}
    {identity && phase === "error" && <div className="e83-error-wrap"><p className="e83-state e83-error" role="alert">{error}</p><button className="button button-secondary" type="button" onClick={() => void loadIdentityOptions(identityGeneration.current)}>Retry loading conversations</button></div>}
    {identity?.kind === "pilot" && <RecordFilesPanel><PilotImportProgress /></RecordFilesPanel>}
    {identity && phase === "ready" && <details className="records-query-details"><summary>{"Search records"}</summary><div className="e83-form">
      <div className="e83-field"><label htmlFor="e83-conversation">Conversation</label><select id="e83-conversation" value={conversationChoice} onChange={(event) => onChoiceChange(event.target.value)}>
        <option value="">Choose an available conversation</option>
        {identity.kind === "pilot" && wholeAnchor && <option value="all">All conversations · current Moonphase</option>}
        {conversations.map((item) => <option key={item.choice} value={item.choice}>{item.label}</option>)}
      </select></div>
      <div className="e83-field"><label htmlFor="e83-time">Time</label><select id="e83-time" value={timeIndex} onChange={(event) => onTimeChange(event.target.value)} disabled={!currentConversation && conversationChoice !== "all"}>
        <option value="">Choose a time range</option>
        {timeOptions.map((item, index) => <option key={`${item.label}-${index}`} value={index}>{item.label}</option>)}
      </select></div>
      {identity.kind === "demo" ? <form className="e83-project-form" onSubmit={projectVisibleSelection}>
        <p className="support-note">Project this visible synthetic conversation into the approved 2D Moonphase map.</p>
        <div className="form-row">
          <div className="e83-field"><label htmlFor="e92-start-date">Start date · inclusive UTC</label><input id="e92-start-date" type="date" value={projectStartDate} onChange={(event) => { setProjectStartDate(event.target.value); clearSelection("Projection period changed. Project again to view the current Moonphase."); }} required /></div>
          <div className="e83-field"><label htmlFor="e92-end-date">End date · inclusive UTC</label><input id="e92-end-date" type="date" value={projectEndDate} onChange={(event) => { setProjectEndDate(event.target.value); clearSelection("Projection period changed. Project again to view the current Moonphase."); }} required /></div>
        </div>
        <button className="button button-primary" type="submit" disabled={!currentConversation || selectionGeneration == null || projecting || loadingSnapshot}>{projecting ? "Projecting…" : "Project selected conversation"}</button>
      </form> : <p className="e98-readonly-note">Your saved Moonphase is ready to explore. Select a light for its evidence.</p>}
      <p className={`e83-moonphase-state${error ? " e83-error" : ""}`} role={error ? "alert" : "status"}>{loadingSnapshot ? "Loading the current Moonphase…" : error || moonphaseState}</p>
      {identity.kind === "demo" && <form className="e83-query-form" onSubmit={submit}>
        <label htmlFor="e83-query">Evidence question</label><input id="e83-query" value={query} onChange={(event) => { clearEvidence(); setQuery(event.target.value); }} maxLength={512} autoComplete="off" />
        <button className="button button-primary" type="submit" disabled={searching || mode !== "direct" || !currentScope || !query.trim()}>{searching ? "Checking…" : "Request direct evidence"}</button>
      </form>}
      {identity.kind === "pilot" && <form className="e83-query-form e102-pilot-search" onSubmit={submit}>
        <label htmlFor="e83-query">My records search</label>
        <input id="e83-query" value={query} onChange={(event) => { clearEvidence(); setQuery(event.target.value); }} maxLength={512} autoComplete="off" />
        <p className="e102-search-help">Search all currently authorized records, or narrow by the conversation and time selected above. Results can include direct matches and semantic candidates.</p>
        <button className="button button-primary" type="submit" disabled={searching || selectionGeneration == null || !query.trim()}>{searching ? "Searching…" : "Search my records"}</button>
      </form>}
    </div></details>}
    {searching && <p className="e83-state" role="status">Checking current authorized evidence…</p>}
    {error && phase === "ready" && <p className="e83-state e83-error" role="alert">{error}</p>}
    {result && <section className="e83-result" aria-live="polite">
      <h3>{result.kind === "semantic-unavailable" ? "Semantic results unavailable" : result.kind === "message" ? "Current selection required" : cellResult ? cellResult.status === "observed" ? "Direct cell evidence" : "Unobserved in selected period" : searchResult?.decision === "direct" ? "Direct evidence match" : searchResult?.decision === "candidate" ? identity?.kind === "pilot" ? "Semantic search candidate" : "Evidence candidate" : searchResult?.decision === "abstain" ? "Search abstained" : "Direct evidence result"}</h3>
      {result.kind === "semantic-unavailable" && <p>Semantic search is unavailable in this M5 release. No semantic result was generated.</p>}
      {result.kind === "message" && <p>{result.text}</p>}
      {cellResult?.status === "unobserved" && <p>No active direct evidence was found for this cell in the selected period.</p>}
      {searchResult?.decision === "abstain" && <p>No direct match or candidate was returned.</p>}
      {searchResult && searchResult.matches.length > 0 && <>
        <SearchMatches matches={searchResult.matches} onOpenCell={openCell} />
        <p className="e84-no-mutation">Search results do not create or update Moonphase cells or PDM observations.</p>
      </>}
      {(cellResult || searchResult) && <CurrentEvidenceDisclosure key={requestGeneration.current} result={result} scope={currentScope}
        onAccessLost={(accessError) => clearSelection(accessError.message)} />}
    </section>}
    <AccountShell identity={identity} onSignOut={signOut} />
  </section>;
}
