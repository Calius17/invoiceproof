import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, listDocuments, reprocessDocument, uploadDocuments } from "../api";
import type { DocumentStatus, DocumentUploadItem } from "../types";
import { formatBytes, formatDateTime, humanizeLabel, isActiveDocStatus, statusTone } from "../utils/format";

const ACCEPTED_EXTENSIONS = ".pdf,.jpg,.jpeg,.png,.tif,.tiff,.xlsx,.xls,.csv";

interface UploadScreenProps {
  apiKey: string;
  onOpenDocumentRecords: (fileId: string, filename: string) => void;
  onActiveCountChange: (count: number) => void;
}

export function UploadScreen({
  apiKey,
  onOpenDocumentRecords,
  onActiveCountChange,
}: UploadScreenProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [forceUpload, setForceUpload] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadPct, setUploadPct] = useState(0);
  const [uploadBytesLabel, setUploadBytesLabel] = useState("");
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [batchResults, setBatchResults] = useState<DocumentUploadItem[]>([]);

  const [recentDocs, setRecentDocs] = useState<DocumentStatus[]>([]);
  const [loadingDocs, setLoadingDocs] = useState(true);
  const [docsError, setDocsError] = useState<string | null>(null);
  const [reprocessingId, setReprocessingId] = useState<string | null>(null);

  const loadRecent = useCallback(async () => {
    if (!apiKey.trim()) return;
    try {
      const data = await listDocuments(apiKey, { limit: 15, offset: 0 });
      setRecentDocs(data.items);
      const activeCount = data.items.filter((d) => isActiveDocStatus(d.status)).length;
      onActiveCountChange(activeCount);
      setDocsError(null);
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? `${err.code}: ${err.message}`
          : err instanceof Error
            ? err.message
            : "Failed to load processing queue.";
      setDocsError(msg);
    } finally {
      setLoadingDocs(false);
    }
  }, [apiKey, onActiveCountChange]);

  useEffect(() => {
    setLoadingDocs(true);
    loadRecent();
  }, [loadRecent]);

  // Poll every 2 seconds while any recent document is actively processing
  useEffect(() => {
    const hasActive = recentDocs.some((d) => isActiveDocStatus(d.status));
    if (!hasActive) return;
    const timer = window.setInterval(() => {
      void loadRecent();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [recentDocs, loadRecent]);

  const addFiles = (incoming: FileList | File[]) => {
    const list = Array.from(incoming);
    if (list.length === 0) return;
    setSelectedFiles((prev) => {
      const seen = new Set(prev.map((f) => `${f.name}:${f.size}:${f.lastModified}`));
      const next = [...prev];
      for (const file of list) {
        const sig = `${file.name}:${file.size}:${file.lastModified}`;
        if (!seen.has(sig)) {
          seen.add(sig);
          next.push(file);
        }
      }
      return next;
    });
    setUploadError(null);
  };

  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragging(false);
    if (e.dataTransfer.files?.length) {
      addFiles(e.dataTransfer.files);
    }
  };

  const removeSelectedFile = (idx: number) => {
    setSelectedFiles((prev) => prev.filter((_, i) => i !== idx));
  };

  const handleUpload = async () => {
    if (selectedFiles.length === 0 || uploading) return;
    setUploading(true);
    setUploadPct(0);
    setUploadBytesLabel("");
    setUploadError(null);
    setBatchResults([]);

    try {
      const res = await uploadDocuments(selectedFiles, apiKey, {
        force: forceUpload,
        onProgress: (pct, loaded, total) => {
          setUploadPct(pct);
          setUploadBytesLabel(`${formatBytes(loaded)} / ${formatBytes(total)}`);
        },
      });
      const items: DocumentUploadItem[] =
        res.documents && res.documents.length > 0
          ? res.documents
          : [
              {
                id: res.id,
                original_filename: res.original_filename,
                source_kind: res.source_kind,
                status: res.status,
                job_id: res.job_id,
                deduplicated: res.deduplicated,
                error_code: res.error_code,
                error_message: res.error_message,
              },
            ];
      setBatchResults(items);
      setSelectedFiles([]);
      setUploadPct(100);
      await loadRecent();
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? `${err.code}: ${err.message}`
          : err instanceof Error
            ? err.message
            : "Upload failed.";
      setUploadError(msg);
    } finally {
      setUploading(false);
    }
  };

  const handleRetry = async (docId: string) => {
    setReprocessingId(docId);
    setDocsError(null);
    try {
      await reprocessDocument(docId, apiKey, { mode: "failed_only" });
      await loadRecent();
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? `${err.code}: ${err.message}`
          : err instanceof Error
            ? err.message
            : "Retry failed.";
      setDocsError(msg);
    } finally {
      setReprocessingId(null);
    }
  };

  const totalSelectedBytes = selectedFiles.reduce((sum, f) => sum + f.size, 0);

  return (
    <div className="page-stack">
      <section className="page-header">
        <div>
          <h1>Upload Documents</h1>
          <p className="page-subtitle">
            Upload invoices, receipts, scans, or ledgers (PDF, JPG, PNG, TIFF, XLSX, XLS, CSV) for
            background extraction, validation, cross-checking, and indexing.
          </p>
        </div>
      </section>

      <section className="card">
        <div
          className={`dropzone ${dragging ? "dragging" : ""}`}
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={handleDrop}
          onClick={() => fileInputRef.current?.click()}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              fileInputRef.current?.click();
            }
          }}
        >
          <input
            ref={fileInputRef}
            type="file"
            multiple
            accept={ACCEPTED_EXTENSIONS}
            className="sr-only"
            disabled={uploading}
            onChange={(e) => {
              if (e.target.files) {
                addFiles(e.target.files);
              }
              e.target.value = "";
            }}
          />
          <p className="dropzone-title">Drop files here, or click to browse</p>
          <p className="dropzone-hint">
            Supports PDF (digital &amp; scanned), JPG, PNG, multi-frame TIFF, XLSX, XLS, and CSV · Up
            to 50 files per batch
          </p>
        </div>

        {selectedFiles.length > 0 && (
          <div className="selected-queue">
            <div className="selected-queue-header">
              <strong>
                {selectedFiles.length} file{selectedFiles.length === 1 ? "" : "s"} selected (
                {formatBytes(totalSelectedBytes)})
              </strong>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                disabled={uploading}
                onClick={() => setSelectedFiles([])}
              >
                Clear all
              </button>
            </div>
            <ul className="file-chip-list">
              {selectedFiles.map((file, idx) => (
                <li key={`${file.name}-${file.size}-${idx}`} className="file-chip">
                  <span className="file-chip-name">{file.name}</span>
                  <span className="muted num">{formatBytes(file.size)}</span>
                  <button
                    type="button"
                    className="icon-remove"
                    disabled={uploading}
                    aria-label={`Remove ${file.name}`}
                    onClick={() => removeSelectedFile(idx)}
                  >
                    ×
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}

        <div className="upload-actions">
          <label className="checkbox-label">
            <input
              type="checkbox"
              checked={forceUpload}
              disabled={uploading}
              onChange={(e) => setForceUpload(e.target.checked)}
            />
            <span>Force re-upload (bypass SHA-256 duplicate detection)</span>
          </label>
          <button
            type="button"
            className="btn btn-primary"
            disabled={selectedFiles.length === 0 || uploading}
            onClick={handleUpload}
          >
            {uploading
              ? `Uploading… ${uploadPct}%`
              : `Upload & Process${selectedFiles.length > 0 ? ` (${selectedFiles.length})` : ""}`}
          </button>
        </div>

        {uploading && (
          <div className="progress-block" aria-live="polite">
            <div className="progress-header">
              <span>Uploading files to API…</span>
              <span className="num">
                {uploadPct}% {uploadBytesLabel && `(${uploadBytesLabel})`}
              </span>
            </div>
            <div className="progress-track">
              <div className="progress-fill" style={{ width: `${uploadPct}%` }} />
            </div>
          </div>
        )}

        {uploadError && (
          <div className="alert alert-danger" role="alert">
            {uploadError}
          </div>
        )}

        {batchResults.length > 0 && (
          <div className="batch-results">
            <h3>Last Upload Batch ({batchResults.length})</h3>
            <ul className="batch-list">
              {batchResults.map((item, idx) => (
                <li key={`${item.original_filename}-${idx}`} className="batch-row">
                  <div className="batch-row-main">
                    <strong>{item.original_filename}</strong>
                    <span className={`pill pill-${statusTone(item.status)}`}>
                      {humanizeLabel(item.status)}
                    </span>
                    {item.deduplicated && (
                      <span className="pill pill-neutral">deduplicated (existing)</span>
                    )}
                  </div>
                  {item.error_message && (
                    <div className="batch-row-error">
                      {item.error_code}: {item.error_message}
                    </div>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}
      </section>

      <section className="card">
        <div className="section-header">
          <div>
            <h2>Processing Queue &amp; Recent Uploads</h2>
            <p className="muted">
              Automatically polls every 2 seconds while background jobs are running.
            </p>
          </div>
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => void loadRecent()}>
            Refresh
          </button>
        </div>

        {docsError && (
          <div className="alert alert-danger" role="alert">
            {docsError}
          </div>
        )}

        {loadingDocs ? (
          <div className="state-box">Loading recent uploads…</div>
        ) : recentDocs.length === 0 ? (
          <div className="state-box">
            No documents uploaded yet. Drop one or more files above to start processing.
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>File</th>
                  <th>Status</th>
                  <th>Progress</th>
                  <th>Records</th>
                  <th>Uploaded</th>
                  <th className="align-right">Actions</th>
                </tr>
              </thead>
              <tbody>
                {recentDocs.map((doc) => {
                  const totalUnits = doc.total_units ?? 0;
                  const pct =
                    doc.status === "completed"
                      ? 100
                      : totalUnits > 0
                        ? Math.min(100, Math.round((doc.processed_units / totalUnits) * 100))
                        : isActiveDocStatus(doc.status)
                          ? 10
                          : 0;
                  const latestJob = doc.jobs[0];
                  const canRetry = doc.status === "failed" || doc.status === "partial_failed";

                  return (
                    <tr key={doc.id}>
                      <td>
                        <div className="cell-primary">{doc.original_filename}</div>
                        <div className="cell-secondary">
                          {doc.file_ext.toUpperCase()} · {formatBytes(doc.size_bytes)}
                          {latestJob?.stage ? ` · stage: ${humanizeLabel(latestJob.stage)}` : ""}
                        </div>
                        {doc.error_message && (
                          <div className="cell-error">
                            {doc.error_code}: {doc.error_message}
                          </div>
                        )}
                      </td>
                      <td>
                        <span className={`pill pill-${statusTone(doc.status)}`}>
                          {humanizeLabel(doc.status)}
                        </span>
                      </td>
                      <td className="progress-cell">
                        <div className="mini-progress-track">
                          <div
                            className={`mini-progress-fill tone-${statusTone(doc.status)}`}
                            style={{ width: `${pct}%` }}
                          />
                        </div>
                        <span className="muted num">
                          {doc.processed_units}/{doc.total_units ?? "—"} units
                        </span>
                      </td>
                      <td className="num">
                        {doc.record_count}
                        {doc.needs_review_count > 0 && (
                          <span className="pill pill-warning pill-inline">
                            {doc.needs_review_count} review
                          </span>
                        )}
                      </td>
                      <td className="muted num">{formatDateTime(doc.created_at)}</td>
                      <td className="align-right actions-cell">
                        {doc.record_count > 0 && (
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            onClick={() => onOpenDocumentRecords(doc.id, doc.original_filename)}
                          >
                            View Records
                          </button>
                        )}
                        {canRetry && (
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            disabled={reprocessingId === doc.id}
                            onClick={() => void handleRetry(doc.id)}
                          >
                            {reprocessingId === doc.id ? "Retrying…" : "Retry"}
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
