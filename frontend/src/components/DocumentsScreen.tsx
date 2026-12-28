import { useCallback, useEffect, useState } from "react";
import { ApiError, downloadDocumentFile, listDocuments, reprocessDocument } from "../api";
import type { DocumentStatus } from "../types";
import {
  formatBytes,
  formatDateTime,
  humanizeLabel,
  isActiveDocStatus,
  statusTone,
} from "../utils/format";

const STATUS_TABS = [
  { value: "", label: "All" },
  { value: "completed", label: "Completed" },
  { value: "partial_failed", label: "Partial Failed" },
  { value: "failed", label: "Failed" },
  { value: "queued", label: "Queued" },
  { value: "parsing", label: "Parsing" },
  { value: "extracting", label: "Extracting" },
  { value: "validating", label: "Validating" },
];

const PAGE_SIZE = 20;

interface DocumentsScreenProps {
  apiKey: string;
  onOpenDocumentRecords: (fileId: string, filename: string) => void;
  onGoToUpload: () => void;
  onActiveCountChange: (count: number) => void;
}

export function DocumentsScreen({
  apiKey,
  onOpenDocumentRecords,
  onGoToUpload,
  onActiveCountChange,
}: DocumentsScreenProps) {
  const [statusFilter, setStatusFilter] = useState("");
  const [offset, setOffset] = useState(0);
  const [documents, setDocuments] = useState<DocumentStatus[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!apiKey.trim()) return;
    try {
      const data = await listDocuments(apiKey, {
        status: statusFilter || undefined,
        limit: PAGE_SIZE,
        offset,
      });
      setDocuments(data.items);
      setTotal(data.total);
      onActiveCountChange(data.items.filter((d) => isActiveDocStatus(d.status)).length);
      setError(null);
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? `${err.code}: ${err.message}`
          : err instanceof Error
            ? err.message
            : "Failed to load documents.";
      setError(msg);
    } finally {
      setLoading(false);
    }
  }, [apiKey, statusFilter, offset, onActiveCountChange]);

  useEffect(() => {
    setLoading(true);
    void load();
  }, [load]);

  useEffect(() => {
    if (!documents.some((d) => isActiveDocStatus(d.status))) return;
    const timer = window.setInterval(() => {
      void load();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [documents, load]);

  const handleReprocess = async (doc: DocumentStatus, mode: "failed_only" | "full") => {
    setBusyId(doc.id);
    setActionNotice(null);
    setError(null);
    try {
      const res = await reprocessDocument(doc.id, apiKey, { mode, overwrite_manual: false });
      setActionNotice(
        `Queued attempt #${res.attempt} for "${doc.original_filename}" (${humanizeLabel(mode)}).`,
      );
      await load();
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? `${err.code}: ${err.message}`
          : err instanceof Error
            ? err.message
            : "Failed to reprocess document.";
      setError(msg);
    } finally {
      setBusyId(null);
    }
  };

  const handleDownload = async (doc: DocumentStatus) => {
    setBusyId(doc.id);
    setError(null);
    try {
      await downloadDocumentFile(doc.id, doc.original_filename, apiKey);
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? `${err.code}: ${err.message}`
          : err instanceof Error
            ? err.message
            : "Download failed.";
      setError(msg);
    } finally {
      setBusyId(null);
    }
  };

  const pageStart = total === 0 ? 0 : offset + 1;
  const pageEnd = Math.min(offset + documents.length, total);

  return (
    <div className="page-stack">
      <section className="page-header">
        <div>
          <h1>Uploaded Documents</h1>
          <p className="page-subtitle">
            Monitor file ingestion status, page/sheet progress, job attempts, and retry failed jobs.
          </p>
        </div>
        <div className="header-actions">
          <button type="button" className="btn btn-secondary" onClick={() => void load()}>
            Refresh
          </button>
          <button type="button" className="btn btn-primary" onClick={onGoToUpload}>
            Upload Files
          </button>
        </div>
      </section>

      <section className="card">
        <div className="filter-pills" role="tablist" aria-label="Document status filter">
          {STATUS_TABS.map((tab) => (
            <button
              key={tab.value || "all"}
              type="button"
              role="tab"
              aria-selected={statusFilter === tab.value}
              className={`filter-pill ${statusFilter === tab.value ? "active" : ""}`}
              onClick={() => {
                setStatusFilter(tab.value);
                setOffset(0);
              }}
            >
              {tab.label}
            </button>
          ))}
        </div>

        {actionNotice && <div className="alert alert-info">{actionNotice}</div>}
        {error && (
          <div className="alert alert-danger" role="alert">
            {error}
          </div>
        )}

        {loading ? (
          <div className="state-box">Loading documents…</div>
        ) : documents.length === 0 ? (
          <div className="state-box">
            {statusFilter
              ? `No documents with status "${humanizeLabel(statusFilter)}".`
              : "No documents uploaded yet."}
          </div>
        ) : (
          <>
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Document</th>
                    <th>Status</th>
                    <th>Units</th>
                    <th>Records</th>
                    <th>Latest Job</th>
                    <th>Updated</th>
                    <th className="align-right">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {documents.map((doc) => {
                    const latestJob = doc.jobs[0];
                    const isActive = isActiveDocStatus(doc.status);
                    const canRetryFailed =
                      doc.status === "failed" || doc.status === "partial_failed";

                    return (
                      <tr key={doc.id}>
                        <td>
                          <div className="cell-primary">{doc.original_filename}</div>
                          <div className="cell-secondary">
                            {doc.source_kind} · {doc.file_ext.toUpperCase()} ·{" "}
                            {formatBytes(doc.size_bytes)}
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
                        <td className="num">
                          {doc.processed_units}/{doc.total_units ?? "—"}
                        </td>
                        <td className="num">
                          <span>{doc.record_count}</span>
                          {doc.needs_review_count > 0 && (
                            <span className="pill pill-warning pill-inline">
                              {doc.needs_review_count} review
                            </span>
                          )}
                        </td>
                        <td>
                          {latestJob ? (
                            <div>
                              <div className="cell-secondary">
                                Attempt #{latestJob.attempt} · {humanizeLabel(latestJob.state)}
                              </div>
                              {latestJob.stage && (
                                <div className="cell-secondary">
                                  Stage: {humanizeLabel(latestJob.stage)}
                                </div>
                              )}
                            </div>
                          ) : (
                            <span className="muted">—</span>
                          )}
                        </td>
                        <td className="muted num">{formatDateTime(doc.updated_at)}</td>
                        <td className="align-right actions-cell">
                          {doc.record_count > 0 && (
                            <button
                              type="button"
                              className="btn btn-secondary btn-sm"
                              onClick={() => onOpenDocumentRecords(doc.id, doc.original_filename)}
                            >
                              Records
                            </button>
                          )}
                          {canRetryFailed && (
                            <button
                              type="button"
                              className="btn btn-primary btn-sm"
                              disabled={busyId === doc.id}
                              onClick={() => void handleReprocess(doc, "failed_only")}
                            >
                              {busyId === doc.id ? "Queuing…" : "Retry"}
                            </button>
                          )}
                          {!isActive && !canRetryFailed && (
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              disabled={busyId === doc.id}
                              onClick={() => void handleReprocess(doc, "full")}
                              title="Force full reprocessing (preserves manually corrected records)"
                            >
                              Reprocess
                            </button>
                          )}
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            disabled={busyId === doc.id}
                            onClick={() => void handleDownload(doc)}
                          >
                            Download
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <div className="pagination-bar">
              <span className="muted num">
                Showing {pageStart}–{pageEnd} of {total}
              </span>
              <div className="pagination-actions">
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  disabled={offset === 0}
                  onClick={() => setOffset((o) => Math.max(0, o - PAGE_SIZE))}
                >
                  Previous
                </button>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  disabled={offset + PAGE_SIZE >= total}
                  onClick={() => setOffset((o) => o + PAGE_SIZE)}
                >
                  Next
                </button>
              </div>
            </div>
          </>
        )}
      </section>
    </div>
  );
}
