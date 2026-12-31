import React from "react";

// The server-backed list and deletion preview are rendered by the child;
// keep a single file-management entry, without invented metadata or duplicates.
export default function RecordFilesPanel({ recordCount, onUpload, children }) {
  return <section className="records-files" aria-labelledby="files-heading">
    <header className="records-files-header">
      <div><h3 id="files-heading">기록 관리</h3><p>{Number.isInteger(recordCount)&&recordCount>0?recordCount.toLocaleString("ko-KR")+"개의 열람 가능한 대화":"등록 방법과 파일 관리"}</p></div>
      <button className="button button-secondary" type="button" disabled={!onUpload} onClick={onUpload}>등록 안내</button>
    </header>
    <details className="record-management-details"><summary>등록 진행 상황 · 파일 및 삭제</summary>{children}</details>
  </section>;
}
