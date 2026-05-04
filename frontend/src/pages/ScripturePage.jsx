// src/pages/ScripturePage.jsx
// Scripture ingestion and management. Upload PDFs/text for bulk chunking + embedding.
// Shows the current scripture list with per-language chunk counts (fetched live from
// analytics_service.scriptures_summary). Preflight check runs before any upload
// to validate file size and format. Delete removes all chunks for a scripture.
import { useState, useEffect, useRef } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { Btn, Badge, Toast } from "../components/primitives.jsx";
import { api } from "../lib/api.js";

export default function ScripturePage() {
  const t = useTheme();
  const [books, setBooks] = useState([]);
  const [show, setShow] = useState(false);
  const [toast, setToast] = useState(null);
  const [files, setFiles] = useState([]);
  const [preflight, setPreflight] = useState(null);
  const [createBackup, setCreateBackup] = useState(true);
  const [syncRC, setSyncRC] = useState(true);
  const [job, setJob] = useState(null);
  const [loading, setLoading] = useState(true);
  const pollRef = useRef(null);

  async function refresh() {
    setLoading(true);
    try {
      const r = await api.listScriptures();
      setBooks(r.scriptures || []);
    } catch (err) {
      setToast({ message: `Failed to load: ${err.message}`, type: "error" });
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    refresh();
    return () => { if (pollRef.current) clearInterval(pollRef.current); };
  }, []);

  async function onFilesChosen(fileList) {
    if (!fileList || fileList.length === 0) return;
    const arr = Array.from(fileList).filter(f => f.name.endsWith(".txt"));
    setFiles(arr);
    setPreflight(null);
    setJob(null);
    try {
      const res = await api.preflight(arr.map(f => f.name));
      setPreflight(res.items);
    } catch (err) {
      setToast({ message: `Preflight failed: ${err.message}`, type: "error" });
    }
  }

  async function confirmUpload() {
    if (!files.length) return;
    try {
      const res = await api.uploadBulk(files, createBackup, syncRC);
      setToast({ message: `Upload started — ${res.total_files} file(s) queued`, type: "info" });
      pollJob(res.job_id);
    } catch (err) {
      setToast({ message: `Upload failed: ${err.message}`, type: "error" });
    }
  }

  function pollJob(jobId) {
    if (pollRef.current) clearInterval(pollRef.current);
    pollRef.current = setInterval(async () => {
      try {
        const j = await api.job(jobId);
        setJob(j);
        if (j.status === "complete" || j.status === "error") {
          clearInterval(pollRef.current); pollRef.current = null;
          setToast({ message: "Ingestion complete", type: "success" });
          refresh();
          setShow(false);
          setFiles([]);
          setPreflight(null);
        }
      } catch (err) {
        clearInterval(pollRef.current); pollRef.current = null;
        setToast({ message: err.message, type: "error" });
      }
    }, 2000);
  }

  const pSummary = preflight ? {
    total: preflight.length,
    news: preflight.filter(p => p.action === "new").length,
    replaces: preflight.filter(p => p.action === "replace").length,
    bad: preflight.filter(p => p.action === "skip_unparseable").length,
  } : null;

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", overflow: "hidden" }}>
      {toast && <Toast {...toast} onClose={() => setToast(null)}/>}

      <div style={{ padding: "12px 20px", borderBottom: `1px solid ${t.border}`, background: t.bgAlt, flexShrink: 0, display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <div>
          <h2 style={{ fontSize: "1.05rem", fontWeight: 700, color: t.text, margin: 0, fontFamily: "'Instrument Serif',Georgia,serif" }}>Scripture Management</h2>
          <p style={{ fontSize: "0.66rem", color: t.textMuted, margin: "2px 0 0" }}>
            Upload books → chunked + embedded → Firestore vector store → RAG retrieval
          </p>
        </div>
        <Btn variant="primary" onClick={() => setShow(!show)}>
          <I.Upload size={14}/> {show ? "Cancel" : "Upload Books"}
        </Btn>
      </div>

      <div style={{ flex: 1, overflowY: "auto", padding: 20 }}>
        {show && (
          <div style={{ background: t.surface, border: `1px solid ${t.border}`, borderRadius: 12, padding: 20, marginBottom: 20 }}>
            <h3 style={{ fontSize: "0.86rem", fontWeight: 600, color: t.text, margin: "0 0 12px" }}>Bulk Upload</h3>
            <p style={{ fontSize: "0.72rem", color: t.textMuted, marginBottom: 16 }}>
              Select <code style={{ color: t.textSoft }}>godName_bookName_language.txt</code> files. Metadata is auto-parsed from filenames.
            </p>

            <input type="file" multiple accept=".txt"
                   onChange={e => onFilesChosen(e.target.files)}
                   style={{ marginBottom: 12, color: t.textSoft, fontSize: "0.82rem" }}/>

            {files.length > 0 && (
              <div style={{ fontSize: "0.72rem", color: t.textMuted, marginBottom: 8 }}>
                Selected {files.length} file{files.length === 1 ? "" : "s"}
              </div>
            )}

            {preflight && (
              <>
                <div style={{ fontSize: "0.72rem", color: t.textMuted, margin: "12px 0" }}>
                  {pSummary?.news} new · {pSummary?.replaces} will replace · {pSummary?.bad} unparseable
                </div>
                <div style={{ background: t.bg, border: `1px solid ${t.border}`, borderRadius: 8, overflow: "hidden", marginBottom: 12, maxHeight: 240, overflowY: "auto" }}>
                  <div style={{ display: "grid", gridTemplateColumns: "2fr 1fr 1fr 1fr 1fr 80px", padding: "8px 12px", borderBottom: `1px solid ${t.border}`, fontSize: "0.6rem", color: t.textMuted, textTransform: "uppercase", letterSpacing: "0.06em", fontWeight: 600 }}>
                    <span>File</span><span>God</span><span>Book</span><span>Lang</span><span>Existing</span><span>Action</span>
                  </div>
                  {preflight.map((p, i) => (
                    <div key={i} style={{ display: "grid", gridTemplateColumns: "2fr 1fr 1fr 1fr 1fr 80px", padding: "7px 12px", borderBottom: `1px solid ${t.border}`, alignItems: "center", fontSize: "0.74rem", color: t.textSoft }}>
                      <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{p.filename}</span>
                      <span>{p.god || "—"}</span>
                      <span>{p.book || "—"}</span>
                      <span style={{ fontFamily: "'DM Mono',monospace" }}>{p.language}</span>
                      <span>{p.existing_chunks}</span>
                      <Badge color={p.action === "new" ? "success" : p.action === "replace" ? "warning" : "error"}>
                        {p.action === "skip_unparseable" ? "SKIP" : p.action.toUpperCase()}
                      </Badge>
                    </div>
                  ))}
                </div>

                <div style={{ display: "flex", gap: 16, flexWrap: "wrap", marginBottom: 12 }}>
                  <label style={{ fontSize: "0.75rem", color: t.textSoft, display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                    <input type="checkbox" checked={createBackup} onChange={e => setCreateBackup(e.target.checked)}/>
                    Back up replaced chunks
                  </label>
                  <label style={{ fontSize: "0.75rem", color: t.textSoft, display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                    <input type="checkbox" checked={syncRC} onChange={e => setSyncRC(e.target.checked)}/>
                    Sync Remote Config
                  </label>
                </div>

                <Btn variant="primary" onClick={confirmUpload} disabled={!!job && job.status === "processing"}>
                  <I.Upload size={14}/>
                  {job?.status === "processing" ? `Processing ${job.completed_files}/${job.total_files}…` : `Upload ${pSummary?.total} file(s)`}
                </Btn>
              </>
            )}

            {job && (
              <div style={{ marginTop: 16, padding: 12, background: t.bg, border: `1px solid ${t.border}`, borderRadius: 8 }}>
                <div style={{ fontSize: "0.78rem", fontWeight: 600, color: t.text, marginBottom: 8 }}>
                  Job: {job.job_id} — {job.status}
                </div>
                <div style={{ fontSize: "0.7rem", color: t.textMuted, marginBottom: 8 }}>
                  {job.completed_files} / {job.total_files} complete
                </div>
                {(job.files || []).slice(0, 5).map((f, i) => (
                  <div key={i} style={{ display: "flex", gap: 8, alignItems: "center", fontSize: "0.7rem", color: t.textSoft, padding: "3px 0" }}>
                    <Badge color={f.status === "ready" ? "success" : f.status === "processing" ? "accent2" : f.status === "error" ? "error" : "muted"}>
                      {f.status}
                    </Badge>
                    <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{f.filename}</span>
                    {f.chunks_created != null && <span style={{ color: t.textMuted }}>({f.chunks_created} chunks)</span>}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Books list */}
        <div style={{ background: t.surface, border: `1px solid ${t.border}`, borderRadius: 12, overflow: "hidden" }}>
          <div style={{ display: "grid", gridTemplateColumns: "2fr 1fr 2fr 100px", padding: "10px 16px", borderBottom: `1px solid ${t.border}`, fontSize: "0.66rem", color: t.textMuted, textTransform: "uppercase", letterSpacing: "0.06em", fontWeight: 600 }}>
            <span>God</span><span>Book</span><span>Languages (chunks)</span><span>Total</span>
          </div>
          {loading ? (
            <div style={{ padding: 40, textAlign: "center", color: t.textMuted, fontSize: "0.82rem" }}>Loading…</div>
          ) : books.length === 0 ? (
            <div style={{ padding: 40, textAlign: "center", color: t.textMuted, fontSize: "0.82rem" }}>
              No scriptures ingested yet. Click "Upload Books" above.
            </div>
          ) : books.map(b => (
            <div key={b.doc_id} style={{ display: "grid", gridTemplateColumns: "2fr 1fr 2fr 100px", padding: "11px 16px", borderBottom: `1px solid ${t.border}`, alignItems: "center", fontSize: "0.82rem" }}>
              <span style={{ color: t.text, fontWeight: 500 }}>{b.god || "—"}</span>
              <span style={{ color: t.textSoft }}>{b.book || b.title}</span>
              <span style={{ color: t.textSoft, fontFamily: "'DM Mono',monospace", fontSize: "0.76rem" }}>
                {Object.entries(b.languages || {}).map(([lang, info]) => `${lang} (${info.chunks || 0})`).join(", ") || "—"}
              </span>
              <span style={{ color: t.text, fontFamily: "'DM Mono',monospace", fontWeight: 600 }}>{b.total_chunks}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
