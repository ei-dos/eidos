import { statusKo, messageKo } from "../ui-ko.js";
import React, { useEffect, useState } from "react";
import { readApiJson } from "../api/client.js";
import { committedPreviewMarkers, importProgressState } from "./import-progress-state.js";

export default function PilotImportProgress() {
  const [job, setJob] = useState(null);
  const [message, setMessage] = useState("등록 진행 상황을 불러오는 중…");
  const [preview, setPreview] = useState(null);

  useEffect(() => {
    let active = true;
    let timer;
    let controller;
    async function refresh() {
      controller = new AbortController();
      let nextDelay = 30_000;
      try {
        const response = await fetch("/v1/pilot/import-progress", {
          credentials: "same-origin", headers: { Accept: "application/json" },
          cache: "no-store", signal: controller.signal,
        });
        const result = await readApiJson(response, "등록 진행 상황을 확인할 수 없습니다.");
        if (!active) return;
        const latest = Array.isArray(result.jobs) ? result.jobs[0] || null : null;
        let committedPreview = null;
        if (latest?.state === "completed" && latest.accepted_items > 0) {
          const previewResponse = await fetch(`/v1/pilot/import-progress/${encodeURIComponent(latest.job_id)}/preview`, {
            credentials: "same-origin", headers: { Accept: "application/json" },
            cache: "no-store", signal: controller.signal,
          });
          committedPreview = await readApiJson(previewResponse, "중간 월상을 확인할 수 없습니다.");
        }
        if (!active) return;
        setJob(latest);
        setPreview(committedPreview?.status === "partial" ? committedPreview : null);
        setMessage(latest ? "" : "등록된 분석 작업이 없습니다.");
        if (latest && ["pending", "running"].includes(latest.state)) nextDelay = 5_000;
        if (latest?.state === "completed") nextDelay = 15_000;
      } catch (error) {
        if (!active || error.name === "AbortError") return;
        setJob(null);
        setPreview(null);
        setMessage(error.message || "등록 진행 상황을 확인할 수 없습니다.");
      } finally {
        if (active) timer = window.setTimeout(refresh, nextDelay);
      }
    }
    void refresh();
    return () => { active = false; window.clearTimeout(timer); controller?.abort(); };
  }, []);

  const completed = job?.items_completed;
  const total = job?.items_total;
  const { partial, label } = importProgressState(job);
  const markers = committedPreviewMarkers(preview);
  return <section className="e101-import-progress" aria-label="나의 등록 진행 상황">
    <h3>등록 진행 상황</h3>
    {job ? <div role="status">
      <p>{partial ? "부분 등록 · 확정된 항목만 표시" : job.state === "completed" ? "등록 완료" : statusKo(job.state)}</p>
      <p>{Number.isInteger(completed) ? completed : "미확인"} / {Number.isInteger(total) ? total : "미확인"}건 처리 · {job.accepted_items ?? "미확인"}건 등록 · {job.quarantined_items ?? "미확인"}건 제외</p>
      {partial && <p>중간 월상은 아직 확정되지 않았습니다. 기존 월상은 별도로 유지됩니다.</p>}
      {job.state === "failed" && <p>등록 작업이 중단되었습니다. 이전 월상은 유지되며 운영자에게 확인을 요청할 수 있습니다.</p>}
      {job.state === "completed" && <p>파일 등록과 최종 월상 생성은 별도 단계입니다.</p>}
      {preview && <div className="e101-partial-preview" aria-label="저장된 중간 월상">
        <p><strong>중간 월상 미리보기</strong> · {preview.projected_items} / {preview.accepted_items}건 반영 · {preview.active_cell_count}개 점등 셀. 중간 결과이며 원문은 확정 월상에서 확인할 수 있습니다.</p>
        <svg viewBox="0 0 280 280" role="img" aria-label={`${preview.active_cell_count} 개 점등 셀`}>
          <circle cx="140" cy="140" r="124" fill="none" stroke="currentColor" opacity="0.25" />
          {markers.map((point) => <circle key={point.slotId} cx={point.cx} cy={point.cy}
            r="1.6" fill="currentColor" opacity={point.opacity} />)}
        </svg>
      </div>}
    </div> : <p role="status">{messageKo(message)}</p>}
  </section>;
}
