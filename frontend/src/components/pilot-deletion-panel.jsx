import React, { useEffect, useRef, useState } from "react";
import { readApiJson } from "../api/client.js";

const IMPACT_FIELDS = [
  ["file_count", "파일"],
  ["request_count", "요청"],
  ["request_item_count", "요청 항목"],
  ["import_count", "등록 기록"],
  ["retained_import_count", "유지되는 등록 기록"],
  ["quarantine_count", "격리 항목"],
  ["active_item_count", "처리 중 항목"],
  ["job_count", "작업"],
  ["pending_outbox_count", "대기 알림"],
];

async function requestJson(path, { method = "GET", body, signal } = {}) {
  const response = await fetch(path, {
    method,
    credentials: "same-origin",
    cache: "no-store",
    signal,
    headers: body === undefined
      ? { Accept: "application/json" }
      : { Accept: "application/json", "Content-Type": "application/json" },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  return readApiJson(response, (status) => status === 409
    ? "The deletion impact changed. Review the impact again before confirming."
    : status === 403
      ? "Deletion access is no longer available."
      : status === 404
        ? "The selected file is no longer available. Refresh the file list."
        : "The deletion service is unavailable.");
}

export default function PilotDeletionPanel({ onDeletionComplete, onAccessLost }) {
  const [files, setFiles] = useState([]);
  const [fileState,setFileState]=useState("loading");
  const [preview, setPreview] = useState(null);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("삭제할 파일 또는 전체 기록을 선택하세요.");
  const [error, setError] = useState("");
  const controllerRef = useRef(null);
  const generationRef = useRef(0);

  function beginRequest(kind) {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    return { controller, generation: ++generationRef.current, kind };
  }

  function clearPreview() {
    setPreview(null);
    setConfirmed(false);
  }

  async function loadFiles({ quiet = false } = {}) {
    const { controller, generation } = beginRequest("files");
    setBusy("files");
    setFileState("loading");
    if (!quiet) setError("");
    try {
      const result = await requestJson("/v1/pilot/deletion/files", { signal: controller.signal });
      if (generation !== generationRef.current) return;
      if(!Array.isArray(result.files))throw new Error("파일 목록 응답을 확인할 수 없습니다.");
      setFiles(result.files);setFileState(result.files.length?"ready":"empty");
      if (!quiet) setMessage(result.files.length ? "파일을 선택하여 삭제 범위를 확인하세요." : "표시할 파일 항목이 없습니다. 대화 기록은 별도로 조회됩니다.");
    } catch (requestError) {
      if (requestError.name === "AbortError" || generation !== generationRef.current) return;
      setFileState("error");
      setError("파일 목록을 확인할 수 없습니다. 기록이 삭제되었다는 뜻은 아닙니다. 새로고침해 주세요.");
      if ([401, 403].includes(requestError.status)) {
        setFiles([]);
        clearPreview();
        onAccessLost(requestError);
      }
    } finally {
      if (generation === generationRef.current) setBusy("");
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }

  useEffect(() => {
    void loadFiles();
    return () => {
      generationRef.current += 1;
      controllerRef.current?.abort();
    };
  }, []);

  async function previewDeletion(scope, file = null) {
    const path = scope === "all_data"
      ? "/v1/pilot/deletion/all-data/preview"
      : `/v1/pilot/deletion/files/${encodeURIComponent(file.file_id)}/preview`;
    const { controller, generation } = beginRequest("preview");
    clearPreview();
    setBusy("preview");
    setError("");
    try {
      const result = await requestJson(path, { method: "POST", signal: controller.signal });
      if (generation !== generationRef.current) return;
      setPreview({ scope, file, impact: result });
      setMessage("Review every impact count, then confirm explicitly if you still want to continue.");
    } catch (previewError) {
      if (previewError.name === "AbortError" || generation !== generationRef.current) return;
      clearPreview();
      if (previewError.status === 404 && scope === "file") {
        setError("That file is no longer available. The file list has been refreshed.");
        await loadFiles({ quiet: true });
        return;
      }
      if (previewError.status === 409) {
        setError("The deletion impact changed. Review the impact again before confirming.");
        void loadFiles({ quiet: true });
      } else {
        setError(previewError.message || "The deletion impact could not be checked.");
      }
      if ([401, 403].includes(previewError.status)) {
        setFiles([]);
        onAccessLost(previewError);
      }
    } finally {
      if (generation === generationRef.current) setBusy("");
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }

  async function confirmDeletion() {
    if (!preview || !confirmed || busy) return;
    const { scope, file, impact } = preview;
    const path = scope === "all_data"
      ? "/v1/pilot/deletion/all-data/confirm"
      : `/v1/pilot/deletion/files/${encodeURIComponent(file.file_id)}/confirm`;
    const { controller, generation } = beginRequest("confirm");
    setBusy("confirm");
    setError("");
    try {
      const response = await fetch(path, {
        method: "POST", credentials: "same-origin", cache: "no-store", signal: controller.signal,
        headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: JSON.stringify({ confirmation_generation: impact.confirmation_generation }),
      });
      if (response.status === 409) {
        const staleError = Object.assign(new Error("The deletion impact changed. Review the impact again before confirming."), { status: 409 });
        throw staleError;
      }
      if (!response.ok) await readApiJson(response, (status) => status === 403
        ? "Deletion access is no longer available."
        : status === 404
          ? "The selected file is no longer available."
          : "The deletion request could not be confirmed.");
      if (generation !== generationRef.current) return;
      clearPreview();
      setMessage(scope === "all_data" ? "All-data deletion was accepted. Current views are being refreshed." : "File deletion was accepted. Current views are being refreshed.");
      setFiles((current) => scope === "all_data" ? [] : current.filter((item) => item.file_id !== file.file_id));
      await onDeletionComplete();
      await loadFiles();
    } catch (confirmError) {
      if (confirmError.name === "AbortError" || generation !== generationRef.current) return;
      clearPreview();
      if (confirmError.status === 404 && scope === "file") {
        setError("That file is no longer available. The file list has been refreshed.");
        await loadFiles({ quiet: true });
        return;
      }
      if (confirmError.status === 409) {
        setError("The deletion impact changed. Review the impact again before confirming.");
        void loadFiles({ quiet: true });
      } else {
        setError(confirmError.message || "The deletion request could not be confirmed.");
      }
      if ([401, 403].includes(confirmError.status)) {
        setFiles([]);
        onAccessLost(confirmError);
      }
    } finally {
      if (generation === generationRef.current) setBusy("");
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }

  return <section className="e103-deletion-panel" aria-labelledby="e103-deletion-heading">
    <div className="e103-deletion-heading">
      <div><h3 id="e103-deletion-heading">등록 파일</h3>
        <p>삭제 전 영향 범위를 확인할 수 있습니다.</p></div>
      <button className="button button-secondary" type="button" onClick={() => void loadFiles()} disabled={busy !== ""}>새로고침</button>
    </div>
    <p className="e103-deletion-message" role="status">{fileState==="loading"?"등록 파일을 확인하는 중…":fileState==="error"?"파일 목록 조회 실패":message}</p>
    {error && <p className="e103-deletion-error" role="alert">{error}</p>}
    <div className="e103-deletion-actions">
      {files.map((file) => <div className="e103-file-row" key={file.file_id}>
        <span>{file.display_name || "등록 파일"}</span>
        <button className="button button-secondary" type="button" onClick={() => void previewDeletion("file", file)} disabled={busy !== "" || fileState!=="ready"}>
          {busy === "preview" && preview?.file?.file_id === file.file_id ? "확인 중…" : "삭제 검토"}
        </button>
      </div>)}
      <button className="button button-secondary" type="button" onClick={() => void previewDeletion("all_data")} disabled={busy !== "" || fileState==="loading" || fileState==="error"}>
        {busy === "preview" && preview?.scope === "all_data" ? "확인 중…" : "전체 기록 삭제 검토"}
      </button>
    </div>
    {preview && <div className="e103-impact" aria-labelledby="e103-impact-heading">
      <h4 id="e103-impact-heading">{preview.scope === "all_data" ? "전체 기록 삭제 범위" : `파일 삭제 범위 · ${preview.file.display_name || "등록 파일"}`}</h4>
      <dl className="e103-impact-grid">{IMPACT_FIELDS.map(([field, label]) => <div key={field}>
        <dt>{label}</dt><dd>{preview.impact[field] ?? "미확인"}</dd>
      </div>)}</dl>
      <label className="e103-confirm-choice"><input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} disabled={busy !== ""} />
        <span>위 삭제 범위를 확인했으며 삭제에 동의합니다.</span>
      </label>
      <button className="button e103-confirm-button" type="button" onClick={() => void confirmDeletion()} disabled={!confirmed || busy !== ""}>
        {busy === "confirm" ? "처리 중…" : "삭제 확정"}
      </button>
    </div>}
  </section>;
}
