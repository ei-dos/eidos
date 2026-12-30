import React from "react";

// The server-backed list and deletion preview are rendered by the child;
// keep a single file-management entry, without invented metadata or duplicates.
export default function RecordFilesPanel({ onUpload, children }) {
  return <section className="records-files" aria-labelledby="files-heading">
    <header className="records-files-header">
      <div><h3 id="files-heading">파일</h3><p>ChatGPT · Claude · Gemini</p></div>
      <button className="button button-secondary" type="button" disabled={!onUpload} onClick={onUpload}>기록 등록</button>
    </header>
    {children}
  </section>;
}
