import React from "react";

// Presentation shell for authorized file metadata and actions. When a server
// contract is not connected, show only the planned layout; never invent rows.
export default function RecordFilesPanel({ files = null, onUpload, onDeleteFile, onDeleteAll, children }) {
  const available = Array.isArray(files);
  return <section className="records-files" aria-labelledby="files-heading">
    <div className="records-files-header"><div><h3 id="files-heading">Files</h3><p>ChatGPT · Claude · Gemini</p></div>
      <button className="button button-secondary" type="button" disabled={!onUpload} onClick={onUpload}>+ Upload files</button>
    </div>
    <details className="records-export-guide"><summary>대화 파일 내보내기 방법</summary><label>지원 서비스 선택 <select aria-label="내보내기 서비스 선택" defaultValue="ChatGPT"><option>ChatGPT</option><option disabled>Claude (지원 예정)</option><option disabled>Gemini (지원 예정)</option></select></label><p>ChatGPT 설정 → 데이터 제어 → 데이터 내보내기를 선택하세요. 내려받은 압축 파일에서 conversations JSON 파일을 등록합니다. 이용 권한이 있는 자료만 제출하세요.</p></details>
    <div className="records-file-table-wrap"><table className="records-file-table">
      <thead><tr><th>File</th><th>Source</th><th>Status</th><th>Added</th><th>Actions</th></tr></thead>
      <tbody>{available && files.length ? files.map(file => <tr key={file.id}>
        <td>{file.name}</td><td>{file.source}</td><td>{file.status}</td><td>{file.added}</td>
        <td><button type="button" className="button button-secondary" disabled={!onDeleteFile} onClick={() => onDeleteFile?.(file.id)}>Delete</button></td>
      </tr>) : <tr><td colSpan="5" className="records-file-empty"><span className="file-outline" aria-hidden="true">□</span>
        <strong>{available ? "No files yet" : "Your files"}</strong>
        <span>{available ? "Upload an exported conversation file to begin." : "File names and status will appear when file management is connected."}</span>
      </td></tr>}</tbody>
    </table></div>
    {children}
    <div className="records-file-footer">
      {!available && <span className="preview-label">File controls not yet available</span>}
      <button type="button" className="button button-secondary destructive-preview" disabled={!available || !files.length || !onDeleteAll} onClick={onDeleteAll}>Delete all records</button>
    </div>
  </section>;
}
