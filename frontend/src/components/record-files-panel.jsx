import { statusKo } from "../ui-ko.js";
import React from "react";

// Presentation shell for authorized file metadata and actions. When a server
// contract is not connected, show only the planned layout; never invent rows.
export default function RecordFilesPanel({ files = null, onUpload, onDeleteFile, onDeleteAll, children }) {
  const available = Array.isArray(files);
  return <section className="records-files" aria-labelledby="files-heading">
    <div className="records-files-header"><div><h3 id="files-heading">파일</h3><p>ChatGPT · Claude · Gemini</p></div>
      <button className="button button-secondary" type="button" disabled={!onUpload} onClick={onUpload}>+ 파일 등록</button>
    </div>
    <details className="records-export-guide"><summary>대화 파일 내보내기 방법</summary><label>지원 서비스 선택 <select aria-label="내보내기 서비스 선택" defaultValue="ChatGPT"><option>ChatGPT</option><option disabled>Claude (지원 예정)</option><option disabled>Gemini (지원 예정)</option></select></label><p>ChatGPT 설정 → 데이터 제어 → 데이터 내보내기를 선택하세요. 내려받은 압축 파일에서 conversations JSON 파일을 등록합니다. 이용 권한이 있는 자료만 제출하세요.</p></details>
    <div className="records-file-table-wrap"><table className="records-file-table">
      <thead><tr><th>파일명</th><th>서비스</th><th>상태</th><th>등록일</th><th>관리</th></tr></thead>
      <tbody>{available && files.length ? files.map(file => <tr key={file.id}>
        <td>{file.name}</td><td>{file.source}</td><td>{statusKo(file.status)}</td><td>{file.added}</td>
        <td><button type="button" className="button button-secondary" disabled={!onDeleteFile} onClick={() => onDeleteFile?.(file.id)}>삭제</button></td>
      </tr>) : <tr><td colSpan="5" className="records-file-empty"><span className="file-outline" aria-hidden="true">□</span>
        <strong>{available ? "등록된 파일이 없습니다" : "나의 파일"}</strong>
        <span>{available ? "내보낸 대화 파일을 등록하세요." : "파일 관리 기능이 연결되면 파일명과 상태를 확인할 수 있습니다."}</span>
      </td></tr>}</tbody>
    </table></div>
    {children}
    <div className="records-file-footer">
      {!available && <span className="preview-label">파일 관리 연결 예정</span>}
      <button type="button" className="button button-secondary destructive-preview" disabled={!available || !files.length || !onDeleteAll} onClick={onDeleteAll}>전체 기록 삭제</button>
    </div>
  </section>;
}
