import React from "react";

// Presentation shell for authorized file metadata and actions. When a server
// contract is not connected, show only the planned layout; never invent rows.
export default function RecordFilesPanel({ files = null, onUpload, onDeleteFile, onDeleteAll, children }) {
  const available = Array.isArray(files);
  return <section className="records-files" aria-labelledby="files-heading">
    <div className="records-files-header"><div><h3 id="files-heading">Files</h3><p>ChatGPT · Claude · Gemini</p></div>
      <button className="button button-secondary" type="button" disabled={!onUpload} onClick={onUpload}>+ Upload files</button>
    </div>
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
