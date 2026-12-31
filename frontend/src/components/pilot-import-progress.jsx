import { statusKo, messageKo } from "../ui-ko.js";
import React, { useEffect, useState } from "react";
import { readApiJson } from "../api/client.js";
import { importProgressState } from "./import-progress-state.js";

export default function PilotImportProgress() {
  const [job, setJob] = useState(null);
  const [message, setMessage] = useState("등록 진행 상황을 불러오는 중…");

  useEffect(() => {
    let active = true;
    let timer;
    let controller;
    let previousRunningJob=null;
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
        if (!active) return;
        setJob(latest);
        const running=latest&&["pending","running"].includes(latest.state);
        const notice=previousRunningJob&&latest?.job_id===previousRunningJob &&
          (!running&&(latest.state==="failed"||latest.state==="cancelled"||(latest.quarantined_items??0)>0))
          ? "일부 기록이 반영되지 않았습니다. Account에서 확인할 수 있습니다." : null;
        if(running)previousRunningJob=latest.job_id;
        else previousRunningJob=null;
        const done=Number.isInteger(latest?.items_completed)?latest.items_completed:"미확인";
        const total=Number.isInteger(latest?.items_total)?latest.items_total:"미확인";
        document.dispatchEvent(new CustomEvent("eidos:import-display",{detail:{running:Boolean(running),label:"기록 처리 "+done+" / "+total+"건",completed:Number.isInteger(done)?done:null,total:Number.isInteger(total)?total:null,notice}}));
        setMessage(latest ? "" : "등록된 분석 작업이 없습니다.");
        if (latest && ["pending", "running"].includes(latest.state)) nextDelay = 5_000;
      } catch (error) {
        if (!active || error.name === "AbortError") return;
        setJob(null);
        setMessage(error.message || "등록 진행 상황을 확인할 수 없습니다.");
        document.dispatchEvent(new CustomEvent("eidos:import-display",{detail:{running:false,label:null,notice:null}}));
      } finally {
        if (active) timer = window.setTimeout(refresh, nextDelay);
      }
    }
    void refresh();
    return () => { active = false; window.clearTimeout(timer); controller?.abort(); document.dispatchEvent(new CustomEvent("eidos:import-display",{detail:null})); };
  }, []);

  const completed = job?.items_completed;
  const total = job?.items_total;
  const { partial } = importProgressState(job);
  return <section className="e101-import-progress" aria-label="나의 등록 진행 상황">
    <h3>등록 진행 상황</h3>
    {job ? <div role="status">
      <p>{partial ? "부분 등록 · 확정된 항목만 표시" : job.state === "completed" ? "등록 완료" : statusKo(job.state)}</p>
      <p>{Number.isInteger(completed) ? completed : "미확인"} / {Number.isInteger(total) ? total : "미확인"}건 처리 · {job.accepted_items ?? "미확인"}건 등록 · {job.quarantined_items ?? "미확인"}건 제외</p>
      {partial && <p>아직 처리 중인 항목이 있습니다. 완료된 월상만 표시합니다.</p>}
      {job.state === "failed" && <p>등록 작업이 중단되었습니다. 이전 월상은 유지되며 운영자에게 확인을 요청할 수 있습니다.</p>}
      {job.state === "completed" && <p>등록이 완료되었습니다. 최종 월상은 기록 조회가 끝나면 표시됩니다.</p>}

    </div> : <p role="status">{messageKo(message)}</p>}
  </section>;
}
