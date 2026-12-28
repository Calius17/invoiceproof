import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, listDocuments, reprocessDocument, uploadDocuments } from "../api";
import type { DocumentStatus } from "../types";
import {
  formatBytes,
  formatDateTime,
  humanizeLabel,
  isActiveDocStatus,
} from "../utils/format";
import { IconFiles, IconRefresh, IconUpload, IconX } from "./Icons";
import { AuthRequiredPanel, EmptyState, ErrorPanel, TableSkeleton } from "./StatePanels";
import { StatusBadge } from "./StatusBadge";

const ACCEPTED_EXTENSIONS = ".pdf,.jpg,.jpeg,.png,.tif,.tiff,.xlsx,.xls,.csv";
const FORMAT_CHIPS = ["PDF", "JPG", "PNG", "TIFF", "XLSX", "XLS", "CSV"];

interface UploadQueueItem {
  localId: string;
  file: File;
  state: "ready" | "uploading" | "accepted" | "deduplicated" | "rejected";
  uploadPct: number;
  loadedBytes: number;
  documentId: string | null;
  serverStatus: string | null;
  errorCode: string | null;
  errorMessage: string | null;
}

interface UploadScreenProps {
  apiKey: string;
  onOpenDocumentRecords: (fileId: string, filename: string) => void;
  onActiveCountChange: (count: number) => void;
  onUnauthorized: () => void;
  onOpenApiKey: () => void;
}

export function UploadScreen({
  apiKey,
  onOpenDocumentRecords,
  onActiveCountChange,
  onUnauthorized,
  onOpenApiKey,
}: UploadScreenProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [queueItems, setQueueItems] = useState<UploadQueueItem[]>([]);
  const [forceUpload, setForceUpload] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);

  const [recentDocs, setRecentDocs] = useState<DocumentStatus[]>([]);
  const [loadingDocs, setLoadingDocs] = useState(true);
  const [docsError, setDocsError] = useState<{ message: string; code?: string } | null>(null);
  const [unauthorized, setUnauthorized] = useState(false);
  const [reprocessingId, setReprocessingId] = useState<string | null>(null);

  const loadRecent = useCallback(async () => {
    if (!apiKey.trim()) return;
    try {
      const data = await listDocuments(apiKey, { limit: 15, offset: 0 });
      setRecentDocs(data.items);
      const activeCount = data.items.filter((d) => isActiveDocStatus(d.status)).length;
      onActiveCountChange(activeCount);
      setDocsError(null);
      setUnauthorized(false);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setUnauthorized(true);
        setDocsError(null);
        onUnauthorized();
      } else if (err instanceof ApiError) {
        setDocsError({ message: err.message, code: err.code });
      } else {
        setDocsError({
          message: err instanceof Error ? err.message : "Failed to load processing queue.",
        });
      }
    } finally {
      setLoadingDocs(false);
    }
  }, [apiKey, onActiveCountChange, onUnauthorized]);

  useEffect(() => {
    setLoadingDocs(true);
    void loadRecent();
  }, [loadRecent]);

  useEffect(() => {
    if (unauthorized) return;
    const hasActive = recentDocs.some((d) => isActiveDocStatus(d.status));
    if (!hasActive) return;
    const timer = window.setInterval(() => {
      void loadRecent();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [recentDocs, loadRecent, unauthorized]);

  const docsById = useMemo(() => {
    const map = new Map<string, DocumentStatus>();
    for (const d of recentDocs) {
      map.set(d.id, d);
    }
    return map;
  }, [recentDocs]);

  const addFiles = (incoming: FileList | File[]) => {
    const list = Array.from(incoming);
    if (list.length === 0) return;
    setQueueItems((prev) => {
      const existingReadySigs = new Set(
        prev
          .filter((item) => item.state === "ready")
          .map((item) => `${item.file.name}:${item.file.size}:${item.file.lastModified}`),
      );
      const next = [...prev];
      for (const file of list) {
        const sig = `${file.name}:${file.size}:${file.lastModified}`;
        if (!existingReadySigs.has(sig)) {
          existingReadySigs.add(sig);
          next.push({
            localId: `${sig}:${Date.now()}:${Math.random().toString(36).slice(2, 7)}`,
            file,
            state: "ready",
            uploadPct: 0,
            loadedBytes: 0,
            documentId: null,
            serverStatus: null,
            errorCode: null,
            errorMessage: null,
          });
        }
      }
      return next;
    });
  };

  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragging(false);
    if (e.dataTransfer.files?.length) {
      addFiles(e.dataTransfer.files);
    }
  };

  const removeQueueItem = (localId: string) => {
    setQueueItems((prev) => prev.filter((item) => item.localId !== localId));
  };

  const clearCompletedOrReady = () => {
    setQueueItems((prev) => prev.filter((item) => item.state === "uploading"));
  };

  const handleUpload = async () => {
    const pending = queueItems.filter((i) => i.state === "ready");
    if (pending.length === 0 || uploading) return;

    setUploading(true);
    let stoppedByAuth = false;

    for (const item of pending) {
      if (stoppedByAuth) break;

      setQueueItems((prev) =>
        prev.map((q) =>
          q.localId === item.localId
            ? { ...q, state: "uploading", uploadPct: 0, errorCode: null, errorMessage: null }
            : q,
        ),
      );

      try {
        const res = await uploadDocuments([item.file], apiKey, {
          force: forceUpload,
          onProgress: (pct, loaded) => {
            setQueueItems((prev) =>
              prev.map((q) =>
                q.localId === item.localId ? { ...q, uploadPct: pct, loadedBytes: loaded } : q,
              ),
            );
          },
        });

        const docItem = res.documents?.[0] ?? {
          id: res.id,
          original_filename: res.original_filename,
          source_kind: res.source_kind,
          status: res.status,
          job_id: res.job_id,
          deduplicated: res.deduplicated,
          error_code: res.error_code,
          error_message: res.error_message,
        };

        if (docItem.error_message && !docItem.id) {
          setQueueItems((prev) =>
            prev.map((q) =>
              q.localId === item.localId
                ? {
                    ...q,
                    state: "rejected",
                    uploadPct: 100,
                    errorCode: docItem.error_code,
                    errorMessage: docItem.error_message,
                  }
                : q,
            ),
          );
        } else {
          setQueueItems((prev) =>
            prev.map((q) =>
              q.localId === item.localId
                ? {
                    ...q,
                    state: docItem.deduplicated ? "deduplicated" : "accepted",
                    uploadPct: 100,
                    documentId: docItem.id,
                    serverStatus: docItem.status,
                    errorCode: docItem.error_code,
                    errorMessage: docItem.error_message,
                  }
                : q,
            ),
          );
        }
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          stoppedByAuth = true;
          setUnauthorized(true);
          onUnauthorized();
          setQueueItems((prev) =>
            prev.map((q) => (q.localId === item.localId ? { ...q, state: "ready", uploadPct: 0 } : q)),
          );
          break;
        }
        const errorCode = err instanceof ApiError ? err.code : "UPLOAD_ERROR";
        const errorMessage = err instanceof Error ? err.message : "Upload failed.";
        setQueueItems((prev) =>
          prev.map((q) =>
            q.localId === item.localId
              ? {
                  ...q,
                  state: "rejected",
                  uploadPct: 0,
                  errorCode,
                  errorMessage,
                }
              : q,
          ),
        );
      }
    }

    setUploading(false);
    if (!stoppedByAuth) {
      await loadRecent();
    }
  };

  const handleRetry = async (docId: string) => {
    setReprocessingId(docId);
    setDocsError(null);
    try {
      await reprocessDocument(docId, apiKey, { mode: "failed_only" });
      await loadRecent();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setUnauthorized(true);
        onUnauthorized();
        return;
      }
      setDocsError({
        message: err instanceof Error ? err.message : "Retry failed.",
        code: err instanceof ApiError ? err.code : undefined,
      });
    } finally {
      setReprocessingId(null);
    }
  };

  const readyItems = queueItems.filter((i) => i.state === "ready");
  const totalReadyBytes = readyItems.reduce((sum, i) => sum + i.file.size, 0);

  if (unauthorized) {
    return (
      <div className="page-stack">
        <header className="page-header">
          <div>
            <h1>Upload Documents</h1>
            <p className="page-subtitle">
              Add invoices, receipts, scanned pages, or accounting spreadsheets for extraction and
              cross-verification.
            </p>
          </div>
        </header>
        <AuthRequiredPanel reason="unauthorized" onOpenApiKey={onOpenApiKey} />
      </div>
    );
  }

  return (
    <div className="page-stack">
      <header className="page-header">
        <div>
          <h1>Upload Documents</h1>
          <p className="page-subtitle">
            Drop invoices, receipts, scans, or spreadsheets. Files are validated, parsed, extracted,
            and cross-checked in the background.
          </p>
        </div>
      </header>

      <section className="panel upload-panel">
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
          <div className="dropzone-icon" aria-hidden="true">
            <IconUpload size={22} />
          </div>
          <p className="dropzone-title">Drop files here, or click to select</p>
          <p className="dropzone-hint">
            Multi-page PDFs, scanned images, multi-frame TIFFs, and multi-sheet workbooks · Up to 50
            files per batch
          </p>
          <div className="format-chip-row" aria-label="Supported formats">
            {FORMAT_CHIPS.map((ext) => (
              <span key={ext} className="format-chip">
                {ext}
              </span>
            ))}
          </div>
        </div>

        <div className="upload-controls-bar">
          <label className="checkbox-label">
            <input
              type="checkbox"
              checked={forceUpload}
              disabled={uploading}
              onChange={(e) => setForceUpload(e.target.checked)}
            />
            <span>Force re-upload (bypass SHA-256 duplicate check)</span>
          </label>
          <div className="upload-controls-right">
            {queueItems.length > 0 && (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                disabled={uploading}
                onClick={clearCompletedOrReady}
              >
                Clear list
              </button>
            )}
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={readyItems.length === 0 || uploading}
              onClick={() => void handleUpload()}
            >
              <IconUpload size={14} />
              <span>
                {uploading
                  ? "Uploading…"
                  : readyItems.length > 0
                    ? `Upload ${readyItems.length} file${readyItems.length === 1 ? "" : "s"} (${formatBytes(totalReadyBytes)})`
                    : "Upload & Process"}
              </span>
            </button>
          </div>
        </div>

        {/* Per-file upload progress & live result table */}
        {queueItems.length > 0 && (
          <div className="upload-batch-table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>File</th>
                  <th style={{ width: "160px" }}>Status</th>
                  <th style={{ width: "220px" }}>Progress / result</th>
                  <th className="align-right" style={{ width: "136px" }}>
                    Action
                  </th>
                </tr>
              </thead>
              <tbody>
                {queueItems.map((item) => {
                  const liveDoc = item.documentId ? docsById.get(item.documentId) : undefined;
                  const ext = item.file.name.includes(".")
                    ? item.file.name.split(".").pop()?.toUpperCase()
                    : "FILE";

                  const liveTotal = liveDoc?.total_units ?? 0;
                  const livePct =
                    liveDoc?.status === "completed"
                      ? 100
                      : liveDoc && liveTotal > 0
                        ? Math.min(100, Math.round((liveDoc.processed_units / liveTotal) * 100))
                        : liveDoc && isActiveDocStatus(liveDoc.status)
                          ? 15
                          : 0;

                  const effectiveStatus = liveDoc
                    ? liveDoc.status
                    : item.state === "uploading"
                      ? "running"
                      : item.state === "rejected"
                        ? "failed"
                        : item.state === "deduplicated"
                          ? "duplicate"
                          : item.state === "accepted"
                            ? item.serverStatus || "queued"
                            : "ready";

                  const effectiveLabel = liveDoc
                    ? undefined
                    : item.state === "uploading"
                      ? `Uploading ${item.uploadPct}%`
                      : item.state === "rejected"
                        ? "Rejected"
                        : item.state === "deduplicated"
                          ? "Duplicate file"
                          : item.state === "ready"
                            ? "Ready"
                            : undefined;

                  return (
                    <tr key={item.localId}>
                      <td>
                        <div className="cell-primary">{item.file.name}</div>
                        <div className="cell-secondary num">
                          {ext} · {formatBytes(item.file.size)}
                        </div>
                        {(item.errorMessage || liveDoc?.error_message) && (
                          <div className="cell-error">
                            {liveDoc?.error_message || item.errorMessage}
                          </div>
                        )}
                      </td>
                      <td>
                        <StatusBadge
                          status={effectiveStatus}
                          label={effectiveLabel}
                          tone={item.state === "ready" ? "neutral" : undefined}
                          compact
                        />
                      </td>
                      <td>
                        {item.state === "uploading" ? (
                          <div className="progress-cell">
                            <div className="progress-track">
                              <div
                                className="progress-fill fill-info"
                                style={{ width: `${item.uploadPct}%` }}
                              />
                            </div>
                            <span className="cell-secondary num">
                              {item.uploadPct}% ({formatBytes(item.loadedBytes)})
                            </span>
                          </div>
                        ) : liveDoc ? (
                          <div className="progress-cell">
                            <div className="progress-track">
                              <div
                                className={`progress-fill fill-${
                                  liveDoc.status === "completed"
                                    ? "success"
                                    : liveDoc.status === "failed"
                                      ? "danger"
                                      : liveDoc.status === "partial_failed"
                                        ? "warning"
                                        : "info"
                                }`}
                                style={{ width: `${livePct}%` }}
                              />
                            </div>
                            <span className="cell-secondary num">
                              {liveDoc.status === "completed"
                                ? `${liveDoc.record_count} record${liveDoc.record_count === 1 ? "" : "s"}${
                                    liveDoc.needs_review_count > 0
                                      ? ` · ${liveDoc.needs_review_count} review`
                                      : ""
                                  }`
                                : `${liveDoc.processed_units}/${liveDoc.total_units ?? "—"} units`}
                            </span>
                          </div>
                        ) : item.state === "deduplicated" ? (
                          <span className="cell-secondary">Matched existing upload by SHA-256</span>
                        ) : item.state === "rejected" ? (
                          <span className="cell-error">{item.errorCode || "Validation failed"}</span>
                        ) : item.state === "accepted" ? (
                          <span className="cell-secondary">Queued for background worker</span>
                        ) : (
                          <span className="cell-secondary">Waiting to upload</span>
                        )}
                      </td>
                      <td className="align-right">
                        {item.state === "ready" ? (
                          <button
                            type="button"
                            className="icon-btn-sm"
                            aria-label={`Remove ${item.file.name}`}
                            disabled={uploading}
                            onClick={() => removeQueueItem(item.localId)}
                          >
                            <IconX size={14} />
                          </button>
                        ) : liveDoc && liveDoc.record_count > 0 ? (
                          <button
                            type="button"
                            className="btn btn-secondary btn-xs"
                            onClick={() =>
                              onOpenDocumentRecords(liveDoc.id, liveDoc.original_filename)
                            }
                          >
                            View records
                          </button>
                        ) : liveDoc &&
                          (liveDoc.status === "failed" || liveDoc.status === "partial_failed") ? (
                          <button
                            type="button"
                            className="btn btn-secondary btn-xs"
                            disabled={reprocessingId === liveDoc.id}
                            onClick={() => void handleRetry(liveDoc.id)}
                          >
                            {reprocessingId === liveDoc.id ? "Retrying…" : "Retry"}
                          </button>
                        ) : (
                          <span className="muted">—</span>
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

      {/* Live Processing Queue & Recent Uploads */}
      <section className="panel table-panel">
        <div className="panel-toolbar">
          <div>
            <h2 className="panel-title">Recent Uploads &amp; Processing Queue</h2>
            <p className="panel-subtitle">
              Polls every 2 seconds automatically while background jobs are running.
            </p>
          </div>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => void loadRecent()}
          >
            <IconRefresh size={14} />
            <span>Refresh</span>
          </button>
        </div>

        {docsError && (
          <div className="panel-alert-wrap">
            <ErrorPanel
              title="Could not refresh queue"
              message={docsError.message}
              code={docsError.code}
              onRetry={() => void loadRecent()}
            />
          </div>
        )}

        {loadingDocs ? (
          <TableSkeleton rows={5} cols={6} />
        ) : recentDocs.length === 0 ? (
          <EmptyState
            icon={<IconFiles size={22} />}
            title="No documents uploaded yet"
            description="Drop one or more PDF, image, Excel, or CSV files above to start processing."
          />
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>File</th>
                  <th style={{ width: "136px" }}>Status</th>
                  <th style={{ width: "190px" }}>Progress</th>
                  <th className="align-right" style={{ width: "132px" }}>
                    Records
                  </th>
                  <th style={{ width: "160px" }}>Uploaded</th>
                  <th className="align-right" style={{ width: "152px" }}>
                    Actions
                  </th>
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
                          ? 15
                          : 0;
                  const latestJob = doc.jobs[0];
                  const canRetry = doc.status === "failed" || doc.status === "partial_failed";

                  return (
                    <tr key={doc.id}>
                      <td>
                        <div className="cell-primary">{doc.original_filename}</div>
                        <div className="cell-secondary num">
                          {doc.file_ext.toUpperCase()} · {formatBytes(doc.size_bytes)}
                          {latestJob?.stage ? ` · stage: ${humanizeLabel(latestJob.stage)}` : ""}
                        </div>
                        {doc.error_message && (
                          <div className="cell-error">{doc.error_message}</div>
                        )}
                      </td>
                      <td>
                        <StatusBadge status={doc.status} compact />
                      </td>
                      <td>
                        <div className="progress-cell">
                          <div className="progress-track">
                            <div
                              className={`progress-fill fill-${
                                doc.status === "completed"
                                  ? "success"
                                  : doc.status === "failed"
                                    ? "danger"
                                    : doc.status === "partial_failed"
                                      ? "warning"
                                      : "info"
                              }`}
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                          <span className="cell-secondary num">
                            {doc.processed_units}/{doc.total_units ?? "—"} units
                          </span>
                        </div>
                      </td>
                      <td className="align-right num">
                        <strong>{doc.record_count}</strong>
                        {doc.needs_review_count > 0 && (
                          <div className="cell-warn-inline">
                            {doc.needs_review_count} review
                          </div>
                        )}
                      </td>
                      <td className="muted num">{formatDateTime(doc.created_at)}</td>
                      <td className="align-right actions-cell">
                        {doc.record_count > 0 && (
                          <button
                            type="button"
                            className="btn btn-secondary btn-xs"
                            onClick={() => onOpenDocumentRecords(doc.id, doc.original_filename)}
                          >
                            Records
                          </button>
                        )}
                        {canRetry && (
                          <button
                            type="button"
                            className="btn btn-primary btn-xs"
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
