import { useCallback, useEffect, useState } from "react";
import { ApiError, downloadDocumentFile, listDocuments, reprocessDocument } from "../api";
import type { DocumentStatus } from "../types";
import {
  formatBytes,
  formatDateTime,
  humanizeLabel,
  isActiveDocStatus,
} from "../utils/format";
import { IconCheckCircle, IconDownload, IconFiles, IconRefresh, IconUpload } from "./Icons";
import { AuthRequiredPanel, EmptyState, ErrorPanel, TableSkeleton } from "./StatePanels";
import { StatusBadge } from "./StatusBadge";

const STATUS_TABS = [
  { value: "", label: "All" },
  { value: "completed", label: "Completed" },
  { value: "partial_failed", label: "Partial failure" },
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
  onUnauthorized: () => void;
  onOpenApiKey: () => void;
}

export function DocumentsScreen({
  apiKey,
  onOpenDocumentRecords,
  onGoToUpload,
  onActiveCountChange,
  onUnauthorized,
  onOpenApiKey,
}: DocumentsScreenProps) {
  const [statusFilter, setStatusFilter] = useState("");
  const [offset, setOffset] = useState(0);
  const [documents, setDocuments] = useState<DocumentStatus[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{ message: string; code?: string } | null>(null);
  const [unauthorized, setUnauthorized] = useState(false);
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
      setUnauthorized(false);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setUnauthorized(true);
        setError(null);
        onUnauthorized();
      } else if (err instanceof ApiError) {
        setError({ message: err.message, code: err.code });
      } else {
        setError({
          message: err instanceof Error ? err.message : "Failed to load documents.",
        });
      }
    } finally {
      setLoading(false);
    }
  }, [apiKey, statusFilter, offset, onActiveCountChange, onUnauthorized]);

  useEffect(() => {
    setLoading(true);
    void load();
  }, [load]);

  useEffect(() => {
    if (unauthorized) return;
    if (!documents.some((d) => isActiveDocStatus(d.status))) return;
    const timer = window.setInterval(() => {
      void load();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [documents, load, unauthorized]);

  const handleReprocess = async (doc: DocumentStatus, mode: "failed_only" | "full") => {
    setBusyId(doc.id);
    setActionNotice(null);
    setError(null);
    try {
      const res = await reprocessDocument(doc.id, apiKey, { mode, overwrite_manual: false });
      setActionNotice(
        `Queued attempt #${res.attempt} for “${doc.original_filename}” (${humanizeLabel(mode)}).`,
      );
      await load();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setUnauthorized(true);
        onUnauthorized();
        return;
      }
      setError({
        message: err instanceof Error ? err.message : "Failed to reprocess document.",
        code: err instanceof ApiError ? err.code : undefined,
      });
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
      if (err instanceof ApiError && err.status === 401) {
        setUnauthorized(true);
        onUnauthorized();
        return;
      }
      setError({
        message: err instanceof Error ? err.message : "Download failed.",
        code: err instanceof ApiError ? err.code : undefined,
      });
    } finally {
      setBusyId(null);
    }
  };

  const pageStart = total === 0 ? 0 : offset + 1;
  const pageEnd = Math.min(offset + documents.length, total);

  if (unauthorized) {
    return (
      <div className="page-stack">
        <header className="page-header">
          <div>
            <h1>Documents</h1>
            <p className="page-subtitle">
              Track uploaded source files, page/sheet progress, job history, and retries.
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
          <h1>Documents</h1>
          <p className="page-subtitle">
            Monitor source file ingestion, page/sheet progress, job attempts, and failed-job
            reprocessing.
          </p>
        </div>
        <div className="header-actions">
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => void load()}>
            <IconRefresh size={14} />
            <span>Refresh</span>
          </button>
          <button type="button" className="btn btn-primary btn-sm" onClick={onGoToUpload}>
            <IconUpload size={14} />
            <span>Upload files</span>
          </button>
        </div>
      </header>

      <section className="panel table-panel">
        <div className="panel-toolbar">
          <div className="queue-tabs" role="tablist" aria-label="Document status filter">
            {STATUS_TABS.map((tab) => (
              <button
                key={tab.value || "all"}
                type="button"
                role="tab"
                aria-selected={statusFilter === tab.value}
                className={`queue-tab ${statusFilter === tab.value ? "active" : ""}`}
                onClick={() => {
                  setStatusFilter(tab.value);
                  setOffset(0);
                }}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>

        {actionNotice && (
          <div className="panel-alert-wrap">
            <div className="inline-notice inline-notice-success" role="status">
              <IconCheckCircle size={15} />
              <span>{actionNotice}</span>
            </div>
          </div>
        )}

        {error && (
          <div className="panel-alert-wrap">
            <ErrorPanel
              title="Could not load documents"
              message={error.message}
              code={error.code}
              onRetry={() => void load()}
            />
          </div>
        )}

        {loading ? (
          <TableSkeleton rows={6} cols={7} />
        ) : documents.length === 0 ? (
          <EmptyState
            icon={<IconFiles size={22} />}
            title={
              statusFilter
                ? `No ${humanizeLabel(statusFilter)} documents`
                : "No documents uploaded yet"
            }
            description={
              statusFilter
                ? "Switch to All to see documents in other processing states."
                : "Upload invoices, receipts, scans, or spreadsheets to begin ingestion."
            }
            action={
              statusFilter ? (
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => {
                    setStatusFilter("");
                    setOffset(0);
                  }}
                >
                  Show all documents
                </button>
              ) : (
                <button type="button" className="btn btn-primary btn-sm" onClick={onGoToUpload}>
                  <IconUpload size={14} />
                  <span>Upload files</span>
                </button>
              )
            }
          />
        ) : (
          <>
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Document</th>
                    <th style={{ width: "140px" }}>Status</th>
                    <th style={{ width: "160px" }}>Progress</th>
                    <th className="align-right" style={{ width: "120px" }}>
                      Records
                    </th>
                    <th style={{ width: "165px" }}>Latest job</th>
                    <th style={{ width: "155px" }}>Updated</th>
                    <th className="align-right" style={{ width: "220px" }}>
                      Actions
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {documents.map((doc) => {
                    const latestJob = doc.jobs[0];
                    const isActive = isActiveDocStatus(doc.status);
                    const canRetryFailed =
                      doc.status === "failed" || doc.status === "partial_failed";
                    const totalUnits = doc.total_units ?? 0;
                    const pct =
                      doc.status === "completed"
                        ? 100
                        : totalUnits > 0
                          ? Math.min(100, Math.round((doc.processed_units / totalUnits) * 100))
                          : isActive
                            ? 15
                            : 0;

                    return (
                      <tr key={doc.id}>
                        <td>
                          <div className="cell-primary">{doc.original_filename}</div>
                          <div className="cell-secondary num">
                            {doc.source_kind} · {doc.file_ext.toUpperCase()} ·{" "}
                            {formatBytes(doc.size_bytes)}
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
                        <td>
                          {latestJob ? (
                            <div>
                              <div className="cell-primary num">
                                Attempt #{latestJob.attempt}
                              </div>
                              <div className="cell-secondary">
                                {humanizeLabel(latestJob.state)}
                                {latestJob.stage ? ` · ${humanizeLabel(latestJob.stage)}` : ""}
                              </div>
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
                              className="btn btn-secondary btn-xs"
                              onClick={() => onOpenDocumentRecords(doc.id, doc.original_filename)}
                            >
                              Records
                            </button>
                          )}
                          {canRetryFailed && (
                            <button
                              type="button"
                              className="btn btn-primary btn-xs"
                              disabled={busyId === doc.id}
                              onClick={() => void handleReprocess(doc, "failed_only")}
                            >
                              {busyId === doc.id ? "Queuing…" : "Retry"}
                            </button>
                          )}
                          {!isActive && !canRetryFailed && (
                            <button
                              type="button"
                              className="btn btn-ghost btn-xs"
                              disabled={busyId === doc.id}
                              onClick={() => void handleReprocess(doc, "full")}
                              title="Force full reprocessing (preserves manually corrected records)"
                            >
                              Reprocess
                            </button>
                          )}
                          <button
                            type="button"
                            className="icon-btn-sm"
                            disabled={busyId === doc.id}
                            title={`Download ${doc.original_filename}`}
                            aria-label={`Download ${doc.original_filename}`}
                            onClick={() => void handleDownload(doc)}
                          >
                            <IconDownload size={14} />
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
