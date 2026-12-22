import React, { useEffect, useMemo, useRef, useState } from "react";

async function jsonResponse(response) {
  if (!response.ok) throw new Error("The evidence service is unavailable or the selection is no longer current.");
  return response.json();
}

function EvidenceSpans({ title, spans }) {
  if (!spans?.length) return null;
  return <section className="e83-source-group" aria-label={title}>
    <h4>{title}</h4>
    {spans.map((span, index) => <article className="e83-source-item" key={`${span.evidence_id}-${index}`}>
      <p><strong>Source:</strong> {span.source_id} · revision {span.source_revision}</p>
      <p><strong>Time:</strong> {span.source_time_state === "known" ? span.source_time_utc || "Known time unavailable" : "Unknown time"}</p>
      <p><strong>Span:</strong> [{span.start_offset}, {span.end_offset}) · SHA-256 {span.text_sha256}</p>
      <blockquote>{span.exact_text}</blockquote>
    </article>)}
  </section>;
}

export default function EvidenceExplorer() {
  const [phase, setPhase] = useState("loading");
  const [conversations, setConversations] = useState([]);
  const [selectionGeneration, setSelectionGeneration] = useState(null);
  const [conversationChoice, setConversationChoice] = useState("");
  const [timeIndex, setTimeIndex] = useState("");
  const [query, setQuery] = useState("");
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [searching, setSearching] = useState(false);
  const [retryVersion, setRetryVersion] = useState(0);
  const searchGeneration = useRef(0);
  const searchController = useRef(null);
  const currentConversation = useMemo(() => conversations.find((item) => String(item.choice) === conversationChoice), [conversations, conversationChoice]);
  const timeOptions = currentConversation?.time_options || [];

  useEffect(() => {
    const controller = new AbortController();
    const load = async () => {
      setPhase("loading");
      setError("");
      try {
        const session = await fetch("/v1/session", {
          method: "POST", credentials: "same-origin", headers: { Accept: "application/json" }, signal: controller.signal,
        });
        if (!session.ok) throw new Error("A local synthetic session is unavailable.");
        const optionsResponse = await fetch("/v1/evidence/options", {
          credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store", signal: controller.signal,
        });
        const options = await jsonResponse(optionsResponse);
        setSelectionGeneration(options.selection_generation);
        setConversations(options.conversations || []);
        setConversationChoice("");
        setTimeIndex("");
        setResult(null);
        setPhase(options.conversations?.length ? "ready" : "empty");
      } catch (loadError) {
        if (loadError.name === "AbortError") return;
        setError(loadError.message || "The evidence service is unavailable.");
        setPhase("error");
      }
    };
    load();
    return () => { controller.abort(); searchController.current?.abort(); };
  }, [retryVersion]);

  function clearSearch() {
    searchGeneration.current += 1;
    searchController.current?.abort();
    searchController.current = null;
    setSearching(false);
    setResult(null);
    setError("");
  }

  async function submit(event) {
    event.preventDefault();
    if (!currentConversation || !timeOptions[Number(timeIndex)] || selectionGeneration == null || !query.trim()) return;
    searchController.current?.abort();
    const controller = new AbortController();
    searchController.current = controller;
    const requestGeneration = ++searchGeneration.current;
    setSearching(true);
    setError("");
    setResult(null);
    const time = timeOptions[Number(timeIndex)];
    const params = new URLSearchParams({
      conversation_choice: String(currentConversation.choice),
      selection_generation: String(selectionGeneration),
      query_text: query.trim(),
    });
    if (time.start_utc && time.end_utc) {
      params.set("start_utc", time.start_utc);
      params.set("end_utc", time.end_utc);
    }
    try {
      const response = await fetch(`/v1/evidence/music-preference?${params}`, {
        credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store", signal: controller.signal,
      });
      const nextResult = await jsonResponse(response);
      if (requestGeneration === searchGeneration.current) setResult(nextResult);
    } catch (searchError) {
      if (requestGeneration === searchGeneration.current && searchError.name !== "AbortError") setError(searchError.message || "The evidence service is unavailable.");
    } finally {
      if (requestGeneration === searchGeneration.current) { setSearching(false); searchController.current = null; }
    }
  }

  const supportedSpans = result?.evidence || [];
  const unknownSpans = result?.unknown_time_evidence || [];
  const isUnsupported = result?.decision === "abstain" && result.reason === "unsupported";
  return <section className="panel e83-explorer" aria-labelledby="e83-heading">
    <div className="e83-heading">
      <div><p className="eyebrow">Authenticated evidence</p><h2 id="e83-heading">Explore source evidence</h2></div>
      <span className="pill pill-muted">Visible choices</span>
    </div>
    <p className="e83-help">Choose an available conversation and time, then ask a direct evidence question. No developer token or storage identifiers are needed here.</p>
    <p className="e83-semantic-note">Semantic search is unavailable in this M5 release. Unsupported questions return an abstention without semantic results.</p>
    {phase === "loading" && <p className="e83-state" role="status">Loading available conversations…</p>}
    {phase === "empty" && <p className="e83-state" role="status">No eligible conversations are available.</p>}
    {phase === "error" && <div className="e83-error-wrap"><p className="e83-state e83-error" role="alert">{error}</p><button className="button button-secondary" type="button" onClick={() => setRetryVersion((version) => version + 1)}>Retry loading conversations</button></div>}
    {phase === "ready" && <form className="e83-form" onSubmit={submit}>
      <div className="e83-field"><label htmlFor="e83-conversation">Conversation</label><select id="e83-conversation" value={conversationChoice} onChange={(event) => { clearSearch(); setConversationChoice(event.target.value); setTimeIndex(""); }} required>
        <option value="">Choose an available conversation</option>
        {conversations.map((item) => <option key={item.choice} value={item.choice}>{item.label}</option>)}
      </select></div>
      <div className="e83-field"><label htmlFor="e83-time">Time</label><select id="e83-time" value={timeIndex} onChange={(event) => { clearSearch(); setTimeIndex(event.target.value); }} required disabled={!currentConversation}>
        <option value="">Choose a time range</option>
        {timeOptions.map((item, index) => <option key={`${item.label}-${index}`} value={index}>{item.label}</option>)}
      </select></div>
      <div className="e83-field e83-query"><label htmlFor="e83-query">Evidence question</label><input id="e83-query" value={query} onChange={(event) => { clearSearch(); setQuery(event.target.value); }} maxLength={512} required autoComplete="off" /></div>
      <button className="button button-primary" type="submit" disabled={searching || !currentConversation || timeIndex === "" || !query.trim()}>{searching ? "Searching…" : "Request evidence"}</button>
    </form>}
    {error && phase === "ready" && <p className="e83-state e83-error" role="alert">{error}</p>}
    {searching && <p className="e83-state" role="status">Checking current authorized evidence…</p>}
    {result && <section className="e83-result" aria-live="polite">
      <h3>{isUnsupported ? "Unsupported question" : result.decision === "abstain" ? "Abstained · no supported direct evidence" : supportedSpans.length || unknownSpans.length ? "Direct evidence found" : "No direct evidence returned"}</h3>
      {result.claim && <p>{result.claim}</p>}
      {!isUnsupported && !supportedSpans.length && !unknownSpans.length && <p className="e83-state">No evidence was returned for this selection.</p>}
      {isUnsupported && <p className="e83-state">This query is unsupported; no semantic result or evidence was produced.</p>}
      <details className="e83-disclosure">
        <summary>Reveal reason and source details</summary>
        <p><strong>Reason:</strong> {result.reason || "No abstention reason supplied."}</p>
        <EvidenceSpans title="Known-time source evidence" spans={supportedSpans} />
        <EvidenceSpans title="Unknown-time source evidence" spans={unknownSpans} />
        {!supportedSpans.length && !unknownSpans.length && <p>No source evidence is available for this result.</p>}
      </details>
    </section>}
  </section>;
}
