import { statusKo, messageKo, optionKo } from "../ui-ko.js";
import RecordFilesPanel from "./record-files-panel.jsx";
import { createPortal } from "react-dom";
import AccountShell from "./account-shell.jsx";
import React, { useEffect, useMemo, useRef, useState } from "react";
import { clearVisibleMoonphase, publishApprovedMoonphaseGeometry, publishVisibleMoonphase } from "../moonphase/current-evidence.js";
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

function AdminJobConsole() {
  const [targetUserId, setTargetUserId] = useState("");
  const [loadedTarget, setLoadedTarget] = useState("");
  const [jobs, setJobs] = useState([]);
  const [allowed, setAllowed] = useState(false);
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState("");
  const [finalizeStartDate, setFinalizeStartDate] = useState("");
  const [finalizeEndDate, setFinalizeEndDate] = useState("");
  const [finalizeTimezone, setFinalizeTimezone] = useState("UTC");
  const [finalizeFeedbackByJob, setFinalizeFeedbackByJob] = useState({});
  const [message, setMessage] = useState("Enter an issued pilot user ID to verify Admin access and load jobs.");
  const [error, setError] = useState("");
  const controllerRef = useRef(null);
  const generationRef = useRef(0);
  const fileInputRef = useRef(null);

  useEffect(() => () => controllerRef.current?.abort(), []);

  function beginRequest() {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const generation = ++generationRef.current;
    return { controller, generation };
  }

  function clearAdminAccess(message) {
    setAllowed(false);
    setLoadedTarget("");
    setJobs([]);
    setFinalizeFeedbackByJob({});
    setMessage(message);
  }

  async function send(path, { method = "GET", body, signal } = {}) {
    const response = await fetch(path, {
      method, credentials: "same-origin", cache: "no-store", signal,
      headers: body === undefined
        ? { Accept: "application/json" }
        : { Accept: "application/json", "Content-Type": "application/json" },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    if (response.status === 204) return null;
    return readApiJson(response, (status) => status === 403
      ? "Admin access is required for pilot job management."
      : status === 404
        ? "The issued pilot account or job is no longer available."
        : status === 409
          ? "This job state does not allow that action. Refresh the job list."
          : "The Admin job service is unavailable.");
  }

  async function loadJobs(event, targetOverride) {
    event?.preventDefault();
    const target = (targetOverride || targetUserId).trim();
    if (!target || target.length > 200) {
      setError("Enter an issued pilot user ID (1 to 200 characters).");
      return;
    }
    const { controller, generation } = beginRequest();
    setBusy("load");
    setError("");
    setAllowed(false);
    setJobs([]);
    setLoadedTarget("");
    setMessage("Checking Admin access and loading durable job status…");
    try {
      const result = await send(`/v1/admin/jobs/${encodeURIComponent(target)}`, { signal: controller.signal });
      if (generation !== generationRef.current) return;
      setAllowed(true);
      setLoadedTarget(target);
      setJobs(Array.isArray(result.jobs) ? result.jobs : []);
      setMessage(result.jobs?.length ? `${result.jobs.length} job${result.jobs.length === 1 ? "" : "s"} loaded.` : "No jobs are registered for this issued pilot account.");
    } catch (loadError) {
      if (loadError.name === "AbortError" || generation !== generationRef.current) return;
      setError(loadError.message || "Admin access could not be verified.");
      setMessage("Job controls remain hidden until the server confirms Admin access.");
      if ([401, 403, 404].includes(loadError.status)) {
        clearAdminAccess("Admin access or the issued account is no longer available.");
      }
    } finally {
      if (generation === generationRef.current) setBusy("");
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }

  async function refresh() {
    await loadJobs(null, loadedTarget);
  }

  async function recoverJobs() {
    if (!allowed || !loadedTarget) return;
    const { controller, generation } = beginRequest();
    setBusy("recover");
    setError("");
    try {
      const result = await send(`/v1/admin/jobs/${encodeURIComponent(loadedTarget)}/recover`, { method: "POST", signal: controller.signal });
      if (generation !== generationRef.current) return;
      setMessage(`Recovery scheduled for ${result.scheduled_jobs} job${result.scheduled_jobs === 1 ? "" : "s"}.`);
      await loadJobs(null, loadedTarget);
    } catch (actionError) {
      if (actionError.name !== "AbortError" && generation === generationRef.current) {
        setError(actionError.message || "Recovery could not be scheduled.");
        if ([401, 403, 404].includes(actionError.status)) clearAdminAccess("Admin access or the issued account is no longer available.");
      }
    } finally {
      if (generation === generationRef.current) setBusy("");
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }

  async function updateJob(job, action) {
    if (!allowed || loadedTarget !== targetUserId.trim()) return;
    if (action === "delete" && !window.confirm("Delete this job and revoke its imported results?")) return;
    const { controller, generation } = beginRequest();
    setBusy(`${action}:${job.job_id}`);
    setError("");
    try {
      const path = `/v1/admin/jobs/${encodeURIComponent(loadedTarget)}/${encodeURIComponent(job.job_id)}${action === "delete" ? "" : `/${action}`}`;
      await send(path, { method: action === "delete" ? "DELETE" : "POST", signal: controller.signal });
      if (generation !== generationRef.current) return;
      setMessage(action === "delete" ? "Job and its imported results were deleted." : `Job ${action} requested.`);
      await loadJobs(null, loadedTarget);
    } catch (actionError) {
      if (actionError.name !== "AbortError" && generation === generationRef.current) {
        setError(actionError.message || `Job ${action} failed.`);
        if ([401, 403, 404].includes(actionError.status)) clearAdminAccess("Admin access or this job is no longer available.");
      }
    } finally {
      if (generation === generationRef.current) setBusy("");
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }

  async function finalizeJob(job) {
    if (!allowed || loadedTarget !== targetUserId.trim() || job.state !== "completed") return;
    if (!finalizeStartDate || !finalizeEndDate || !finalizeTimezone) {
      setFinalizeFeedbackByJob((current) => ({ ...current, [job.job_id]: { kind: "error", error: "Choose a start date, end date, and time zone." } }));
      return;
    }
    if (finalizeEndDate < finalizeStartDate) {
      setFinalizeFeedbackByJob((current) => ({ ...current, [job.job_id]: { kind: "error", error: "The end date must be on or after the start date." } }));
      return;
    }
    const { controller, generation } = beginRequest();
    setBusy(`finalize:${job.job_id}`);
    setFinalizeFeedbackByJob((current) => ({ ...current, [job.job_id]: { kind: "pending", message: "Finalizing local snapshot…" } }));
    try {
      const result = await send(
        `/v1/admin/jobs/${encodeURIComponent(loadedTarget)}/${encodeURIComponent(job.job_id)}/finalize`,
        {
          method: "POST", signal: controller.signal,
          body: {
            start_date: finalizeStartDate,
            end_date: finalizeEndDate,
            timezone_name: finalizeTimezone,
          },
        },
      );
      if (generation !== generationRef.current) return;
      setFinalizeFeedbackByJob((current) => ({
        ...current,
        [job.job_id]: {
          kind: "result", response: result,
          message: result.replayed ? "Final snapshot already existed; the API returned the existing result." : "Final snapshot created.",
        },
      }));
      await loadJobs(null, loadedTarget);
    } catch (finalizeRequestError) {
      if (finalizeRequestError.name === "AbortError" || generation !== generationRef.current) return;
      setFinalizeFeedbackByJob((current) => ({
        ...current,
        [job.job_id]: { kind: "error", error: finalizeRequestError.message || "Snapshot finalization failed." },
      }));
      if ([401, 403, 404].includes(finalizeRequestError.status)) {
        clearAdminAccess("Admin access or this completed job is no longer available.");
      }
    } finally {
      if (generation === generationRef.current) setBusy("");
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }

  async function registerFile(event) {
    event.preventDefault();
    if (!allowed || loadedTarget !== targetUserId.trim() || !file) return;
    if (file.size > 12_000) {
      setError("The approved synthetic JSON file must be 12 KB or smaller.");
      return;
    }
    const { controller, generation } = beginRequest();
    setBusy("register");
    setError("");
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      let binary = "";
      for (let offset = 0; offset < bytes.length; offset += 8192) {
        binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192));
      }
      const keyMaterial = new TextEncoder().encode(`${loadedTarget}\0${file.name}\0`);
      const keyedFile = new Uint8Array(keyMaterial.length + bytes.length);
      keyedFile.set(keyMaterial);
      keyedFile.set(bytes, keyMaterial.length);
      const digest = await crypto.subtle.digest("SHA-256", keyedFile);
      const idempotencyKey = `e99-${Array.from(new Uint8Array(digest), (value) => value.toString(16).padStart(2, "0")).join("")}`;
      const result = await send("/v1/admin/jobs", {
        method: "POST", signal: controller.signal,
        body: {
          target_user_id: loadedTarget,
          idempotency_key: idempotencyKey,
          filename: file.name,
          content_base64: btoa(binary),
        },
      });
      if (generation !== generationRef.current) return;
      setFile(null);
      if (fileInputRef.current) fileInputRef.current.value = "";
      setMessage(`File job registered · ${result.state}.`);
      await loadJobs(null, loadedTarget);
    } catch (registerError) {
      if (registerError.name !== "AbortError" && generation === generationRef.current) {
        setError(registerError.message || "The file job could not be registered.");
        if ([401, 403, 404].includes(registerError.status)) clearAdminAccess("Admin access or the issued account is no longer available.");
      }
    } finally {
      if (generation === generationRef.current) setBusy("");
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }

  function onTargetChange(value) {
    controllerRef.current?.abort();
    generationRef.current += 1;
    setTargetUserId(value);
    setLoadedTarget("");
    setAllowed(false);
    setJobs([]);
    setFinalizeFeedbackByJob({});
    setError("");
    setBusy("");
    setMessage("Verify an issued pilot account before viewing job status or actions.");
  }

  return <details className="e99-admin-jobs">
    <summary>Admin job management · approved local files</summary>
    <p className="support-note">Admin-only status and actions. The server resolves the issued pilot account and validates the synthetic rights manifest.</p>
    <form className="e99-target-form" onSubmit={(event) => void loadJobs(event)}>
      <div className="e83-field"><label htmlFor="e99-target-user">Issued pilot user ID</label><input id="e99-target-user" value={targetUserId} maxLength={200} autoComplete="off" onChange={(event) => onTargetChange(event.target.value)} required /></div>
      <button className="button button-secondary" type="submit" disabled={busy !== "" || !targetUserId.trim()}>Load job status</button>
    </form>
    <p className={error ? "e99-error" : "e99-status"} role={error ? "alert" : "status"}>{error || message}</p>
    {allowed && loadedTarget === targetUserId.trim() && <div className="e99-admin-actions">
      <button className="button button-secondary" type="button" onClick={() => void refresh()} disabled={busy !== ""}>Refresh jobs</button>
      <button className="button button-secondary" type="button" onClick={() => void recoverJobs()} disabled={busy !== ""}>Recover pending jobs</button>
      <form className="e99-register-form" onSubmit={(event) => void registerFile(event)}>
        <div className="e83-field"><label htmlFor="e99-approved-file">Approved synthetic JSON file</label><input ref={fileInputRef} id="e99-approved-file" type="file" accept=".json,application/json" onChange={(event) => { setFile(event.target.files?.[0] || null); setError(""); }} /></div>
        <button className="button button-primary" type="submit" disabled={busy !== "" || !file}>Register file job</button>
      </form>
      {jobs.length === 0 ? <p className="e99-empty">No durable jobs for this account.</p> : <div className="e99-job-list">{jobs.map((job) => {
        const finalizeFeedback = finalizeFeedbackByJob[job.job_id];
        return <article className="e99-job-card" key={job.job_id}>
        <h3>{job.state === "failed" ? "Job failed" : `Job ${job.state}`}</h3>
        <dl className="e99-job-fields">
          <div><dt>Attempt</dt><dd>{job.attempt}</dd></div>
          <div><dt>Phase</dt><dd>{job.phase || "Unknown"}</dd></div>
          <div><dt>Progress</dt><dd>{job.items_completed == null ? "Unknown" : `${job.items_completed}${job.items_total == null ? "" : ` of ${job.items_total}`}`}</dd></div>
          <div><dt>Result</dt><dd>{job.result_status || "Not available"}</dd></div>
          <div><dt>Accepted items</dt><dd>{job.accepted_items ?? "Unknown"}</dd></div>
          <div><dt>Quarantined items</dt><dd>{job.quarantined_items ?? "Unknown"}</dd></div>
          {job.failure_code && <div className="e99-job-wide"><dt>Failure reason</dt><dd>{job.failure_code.replaceAll("_", " ")}</dd></div>}
          {job.state === "completed" && <div className="e99-job-wide">
            <form className="e101-finalize-form" onSubmit={(event) => { event.preventDefault(); void finalizeJob(job); }}>
              <fieldset disabled={busy !== ""}>
                <legend>Finalize local snapshot</legend>
                <div className="e101-finalize-fields">
                  <div className="e83-field"><label htmlFor={`e101-start-${job.job_id}`}>Start date</label><input id={`e101-start-${job.job_id}`} type="date" value={finalizeStartDate} onChange={(event) => { setFinalizeStartDate(event.target.value); setFinalizeFeedbackByJob((current) => ({ ...current, [job.job_id]: null })); }} required /></div>
                  <div className="e83-field"><label htmlFor={`e101-end-${job.job_id}`}>End date</label><input id={`e101-end-${job.job_id}`} type="date" value={finalizeEndDate} onChange={(event) => { setFinalizeEndDate(event.target.value); setFinalizeFeedbackByJob((current) => ({ ...current, [job.job_id]: null })); }} required /></div>
                  <div className="e83-field"><label htmlFor={`e101-timezone-${job.job_id}`}>Time zone</label><select id={`e101-timezone-${job.job_id}`} value={finalizeTimezone} onChange={(event) => { setFinalizeTimezone(event.target.value); setFinalizeFeedbackByJob((current) => ({ ...current, [job.job_id]: null })); }} required>
                    <option value="UTC">UTC</option>
                    {Intl.supportedValuesOf("timeZone").map((timezone) => <option key={timezone} value={timezone}>{timezone}</option>)}
                  </select></div>
                  <button className="button button-secondary" type="submit" disabled={busy !== ""}>{busy === `finalize:${job.job_id}` ? "Finalizing…" : "Finalize local snapshot"}</button>
                </div>
              </fieldset>
            </form>
            {finalizeFeedback && <p className={finalizeFeedback.kind === "error" ? "e99-error" : "e101-finalize-status"} role={finalizeFeedback.kind === "error" ? "alert" : "status"}>{finalizeFeedback.error || finalizeFeedback.message}</p>}
            {finalizeFeedback?.kind === "result" && <dl className="e101-finalize-result" aria-label="Final snapshot result">
              <div><dt>Snapshot state</dt><dd>{finalizeFeedback.response.summary?.status || "Unknown"}</dd></div>
              <div><dt>Period</dt><dd>{finalizeFeedback.response.summary?.start_utc || "Unknown"} – {finalizeFeedback.response.summary?.end_utc || "Unknown"}</dd></div>
              <div><dt>Time zone</dt><dd>{finalizeFeedback.response.summary?.timezone_name || "Unknown"}</dd></div>
              <div><dt>Active cells</dt><dd>{finalizeFeedback.response.summary?.active_cell_count ?? "Unknown"}</dd></div>
              <div><dt>Unknown-time observations</dt><dd>{finalizeFeedback.response.summary?.unknown_time_observation_count ?? "Unknown"}</dd></div>
              <div><dt>Unassigned observations</dt><dd>{finalizeFeedback.response.summary?.unassigned_count ?? "Unknown"}</dd></div>
              <div><dt>Accepted job items</dt><dd>{job.accepted_items ?? "Unknown"}</dd></div>
              <div><dt>Quarantined job items</dt><dd>{job.quarantined_items ?? "Unknown"}</dd></div>
              <div><dt>API result</dt><dd>{finalizeFeedback.response.replayed ? "Existing snapshot returned" : "New snapshot created"}</dd></div>
            </dl>}
          </div>}
        </dl>
        <div className="e99-job-actions">
          {job.state === "failed" && <button className="button button-secondary" type="button" onClick={() => void updateJob(job, "retry")} disabled={busy !== ""}>Retry</button>}
          {["pending", "failed"].includes(job.state) && <button className="button button-secondary" type="button" onClick={() => void updateJob(job, "cancel")} disabled={busy !== ""}>Cancel</button>}
          {["completed", "failed", "cancelled"].includes(job.state) && <button className="button button-secondary" type="button" onClick={() => void updateJob(job, "delete")} disabled={busy !== ""}>Delete</button>}
        </div>
        </article>;
      })}</div>}
    </div>}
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
  const [pilotDataGeneration, setPilotDataGeneration] = useState(0);
  const [mode, setMode] = useState("direct");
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
    await loadIdentityOptions(identityGeneration.current, "pilot");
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
    {identity?.kind === "pilot" && <RecordFilesPanel>
      <PilotImportProgress key={pilotDataGeneration} />
      <PilotDeletionPanel
        onDeletionComplete={refreshAfterDeletion}
        onAccessLost={(accessError) => clearIdentityState(accessError.message || "Pilot access is no longer available.")}
      />
      <AdminJobConsole />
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
    {result && <section className="e83-result" aria-live="polite">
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
    <AccountShell identity={identity} onSignOut={signOut} />
  </section>;
}
