import React, { useEffect, useMemo, useRef, useState } from "react";
import { clearVisibleMoonphase, publishVisibleMoonphase } from "./current-evidence.js";

async function readJson(response) {
  if (!response.ok) {
    const error = new Error(response.status === 404
      ? "The current selection or evidence is no longer available. Choose the conversation and time again."
      : "The evidence service is unavailable.");
    error.status = response.status;
    throw error;
  }
  return response.json();
}

function EvidenceSpans({ spans }) {
  if (!spans?.length) return <p>No permitted source span is available.</p>;
  return <div className="e83-source-list">{spans.map((span, index) => <article className="e83-source-item" key={`${span.start_offset}-${span.end_offset}-${index}`}>
    <p><strong>Source role:</strong> {span.source_role || "user"}</p>
    {span.source_time_state && <p><strong>Time:</strong> {span.source_time_state === "known" ? span.source_time_utc || "Known time unavailable" : "Unknown time"}</p>}
    <p><strong>Text span:</strong> [{span.start_offset}, {span.end_offset})</p>
    <blockquote>{span.exact_text}</blockquote>
  </article>)}</div>;
}

function scopeParams(scope) {
  const params = new URLSearchParams({
    conversation_choice: String(scope.choice),
    selection_generation: String(scope.selectionGeneration),
  });
  if (scope.startUtc && scope.endUtc) {
    params.set("start_utc", scope.startUtc);
    params.set("end_utc", scope.endUtc);
  }
  return params;
}

export default function EvidenceExplorer() {
  const [phase, setPhase] = useState("loading");
  const [conversations, setConversations] = useState([]);
  const [selectionGeneration, setSelectionGeneration] = useState(null);
  const [conversationChoice, setConversationChoice] = useState("");
  const [timeIndex, setTimeIndex] = useState("");
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState("direct");
  const [currentScope, setCurrentScope] = useState(null);
  const [currentSnapshot, setCurrentSnapshot] = useState(null);
  const [moonphaseState, setMoonphaseState] = useState("Choose a conversation and time to load the current Moonphase.");
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [loadingSnapshot, setLoadingSnapshot] = useState(false);
  const [searching, setSearching] = useState(false);
  const [retryVersion, setRetryVersion] = useState(0);
  const requestGeneration = useRef(0);
  const optionsController = useRef(null);
  const snapshotController = useRef(null);
  const evidenceController = useRef(null);
  const currentConversation = useMemo(() => conversations.find((item) => String(item.choice) === conversationChoice), [conversations, conversationChoice]);
  const timeOptions = currentConversation?.time_options || [];

  useEffect(() => {
    const controller = new AbortController();
    optionsController.current = controller;
    const load = async () => {
      setPhase("loading");
      setError("");
      try {
        const session = await fetch("/v1/session", {
          method: "POST", credentials: "same-origin", headers: { Accept: "application/json" }, signal: controller.signal,
        });
        if (!session.ok) throw new Error("A local synthetic session is unavailable.");
        const options = await readJson(await fetch("/v1/evidence/options", {
          credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store", signal: controller.signal,
        }));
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
      } catch (loadError) {
        if (loadError.name === "AbortError") return;
        setError(loadError.message || "The evidence service is unavailable.");
        setPhase("error");
      }
    };
    load();
    return () => {
      controller.abort(); snapshotController.current?.abort(); evidenceController.current?.abort();
    };
  }, [retryVersion]);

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

  async function loadCurrentSnapshot(choice, time) {
    if (selectionGeneration == null) return;
    requestGeneration.current += 1;
    const localGeneration = requestGeneration.current;
    snapshotController.current?.abort();
    evidenceController.current?.abort();
    const controller = new AbortController();
    snapshotController.current = controller;
    const scope = {
      choice: Number(choice), selectionGeneration,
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
      setCurrentSnapshot(snapshot);
      setMoonphaseState(snapshot.status === "empty"
        ? "Current Moonphase is empty for the selected time."
        : `Current Moonphase loaded · ${snapshot.active_cell_count} active cells.`);
      publishVisibleMoonphase(snapshot);
    } catch (loadError) {
      if (loadError.name === "AbortError" || localGeneration !== requestGeneration.current) return;
      setCurrentScope(null);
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
      if (localGeneration === requestGeneration.current) setResult({ kind: "cell", evidence });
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
    if (!currentScope || mode !== "direct" || !query.trim()) return;
    evidenceController.current?.abort();
    const controller = new AbortController();
    evidenceController.current = controller;
    const localGeneration = ++requestGeneration.current;
    setSearching(true);
    setError("");
    setResult(null);
    const params = scopeParams(currentScope);
    params.set("query_text", query.trim());
    try {
      const search = await readJson(await fetch(`/v1/evidence/music-preference?${params}`, {
        credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store", signal: controller.signal,
      }));
      if (localGeneration === requestGeneration.current) setResult({ kind: "search", search });
    } catch (searchError) {
      if (searchError.name !== "AbortError" && localGeneration === requestGeneration.current) {
        setError(searchError.message || "The evidence service is unavailable.");
        if (searchError.status === 404) clearSelection(searchError.message);
      }
    } finally {
      if (localGeneration === requestGeneration.current) {
        setSearching(false);
        if (evidenceController.current === controller) evidenceController.current = null;
      }
    }
  }

  const onChoiceChange = (choice) => {
    clearSelection("Choose a time to load the current Moonphase.");
    setConversationChoice(choice);
    setTimeIndex("");
  };
  const onTimeChange = (index) => {
    const time = index === "" ? null : timeOptions[Number(index)];
    setTimeIndex(index);
    if (time && currentConversation) void loadCurrentSnapshot(currentConversation.choice, time);
    else clearSelection("Choose a conversation and time to load the current Moonphase.");
  };

  const cellResult = result?.kind === "cell" ? result.evidence : null;
  const searchResult = result?.kind === "search" ? result.search : null;
  const spans = cellResult?.evidence || searchResult?.evidence || [];
  const unknownSpans = searchResult?.unknown_time_evidence || [];
  const unsupported = searchResult?.decision === "abstain" && searchResult.reason === "unsupported";
  return <section className="panel e83-explorer" aria-labelledby="e83-heading">
    <div className="e83-heading">
      <div><p className="eyebrow">Authenticated evidence</p><h2 id="e83-heading">Explore source evidence</h2></div>
      <span className="pill pill-muted">Visible choices</span>
    </div>
    <p className="e83-help">Choose an available conversation and time. Moonphase and evidence use the same current server selection; no developer token or internal request/snapshot ID is needed.</p>
    <div className="e83-mode" role="group" aria-label="Evidence mode">
      <button type="button" aria-pressed={mode === "direct"} onClick={() => { setMode("direct"); setResult(null); setError(""); }}>Direct evidence</button>
      <button type="button" aria-pressed={mode === "semantic"} onClick={() => { setMode("semantic"); setResult({ kind: "semantic-unavailable" }); setError(""); }}>Semantic · unavailable</button>
      <span>Semantic search is unavailable in M5. Mode changes never change observations.</span>
    </div>
    {phase === "loading" && <p className="e83-state" role="status">Loading available conversations…</p>}
    {phase === "empty" && <p className="e83-state" role="status">No eligible conversations are available.</p>}
    {phase === "error" && <div className="e83-error-wrap"><p className="e83-state e83-error" role="alert">{error}</p><button className="button button-secondary" type="button" onClick={() => setRetryVersion((version) => version + 1)}>Retry loading conversations</button></div>}
    {phase === "ready" && <div className="e83-form">
      <div className="e83-field"><label htmlFor="e83-conversation">Conversation</label><select id="e83-conversation" value={conversationChoice} onChange={(event) => onChoiceChange(event.target.value)}>
        <option value="">Choose an available conversation</option>
        {conversations.map((item) => <option key={item.choice} value={item.choice}>{item.label}</option>)}
      </select></div>
      <div className="e83-field"><label htmlFor="e83-time">Time</label><select id="e83-time" value={timeIndex} onChange={(event) => onTimeChange(event.target.value)} disabled={!currentConversation}>
        <option value="">Choose a time range</option>
        {timeOptions.map((item, index) => <option key={`${item.label}-${index}`} value={index}>{item.label}</option>)}
      </select></div>
      <p className={`e83-moonphase-state${error ? " e83-error" : ""}`} role={error ? "alert" : "status"}>{loadingSnapshot ? "Loading the current Moonphase…" : error || moonphaseState}</p>
      <form className="e83-query-form" onSubmit={submit}>
        <label htmlFor="e83-query">Evidence question</label><input id="e83-query" value={query} onChange={(event) => { clearEvidence(); setQuery(event.target.value); }} maxLength={512} autoComplete="off" />
        <button className="button button-primary" type="submit" disabled={searching || mode !== "direct" || !currentScope || !query.trim()}>{searching ? "Checking…" : "Request direct evidence"}</button>
      </form>
    </div>}
    {searching && <p className="e83-state" role="status">Checking current authorized evidence…</p>}
    {error && phase === "ready" && <p className="e83-state e83-error" role="alert">{error}</p>}
    {result && <section className="e83-result" aria-live="polite">
      <h3>{result.kind === "semantic-unavailable" ? "Semantic results unavailable" : result.kind === "message" ? "Current selection required" : cellResult ? cellResult.status === "observed" ? "Direct cell evidence" : "Unobserved in selected period" : unsupported ? "Unsupported question" : searchResult?.decision === "abstain" ? "Abstained · no supported direct evidence" : "Direct evidence result"}</h3>
      {result.kind === "semantic-unavailable" && <p>Semantic search is unavailable in this M5 release. No semantic result was generated.</p>}
      {result.kind === "message" && <p>{result.text}</p>}
      {cellResult?.status === "unobserved" && <p>No active direct evidence was found for this cell in the selected period.</p>}
      {searchResult?.claim && <p>{searchResult.claim}</p>}
      {unsupported && <p>This question is unsupported. No semantic result or evidence was produced.</p>}
      <details className="e83-disclosure">
        <summary>Reveal reason and exact source spans</summary>
        {(cellResult || searchResult) && <p><strong>Reason:</strong> {(cellResult?.reason || searchResult?.reason || "No abstention reason supplied.").replaceAll("_", " ")}</p>}
        <EvidenceSpans spans={spans} />
        {unknownSpans.length > 0 && <EvidenceSpans spans={unknownSpans} />}
      </details>
    </section>}
  </section>;
}
