import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, listRecords } from "../api";
import type { ExtractedRecord, RecordFilterQuery } from "../types";
import {
  formatMoneyDisplay,
  getRecordReasonSummary,
  humanizeCheckKind,
  humanizeLabel,
  recordProblemRank,
} from "../utils/format";
import {
  IconClipboardCheck,
  IconRefresh,
  IconSliders,
  IconUpload,
  IconX,
} from "./Icons";
import { AuthRequiredPanel, EmptyState, ErrorPanel, TableSkeleton } from "./StatePanels";
import { StatusBadge } from "./StatusBadge";

const PAGE_SIZE = 25;

const QUEUE_TABS = [
  { value: "", label: "All records" },
  { value: "needs_review", label: "Needs review" },
  { value: "failed", label: "Failed" },
  { value: "valid", label: "Verified" },
] as const;

interface QueueCounts {
  all: number | null;
  needs_review: number | null;
  failed: number | null;
  valid: number | null;
}

interface RecordsScreenProps {
  apiKey: string;
  fileFilter: { id: string; filename: string } | null;
  onClearFileFilter: () => void;
  onSelectRecord: (recordId: string) => void;
  onGoToUpload: () => void;
  onUnauthorized: () => void;
  onOpenApiKey: () => void;
  onNeedsReviewCountChange: (count: number | null) => void;
}

export function RecordsScreen({
  apiKey,
  fileFilter,
  onClearFileFilter,
  onSelectRecord,
  onGoToUpload,
  onUnauthorized,
  onOpenApiKey,
  onNeedsReviewCountChange,
}: RecordsScreenProps) {
  const [statusFilter, setStatusFilter] = useState("");
  const [documentType, setDocumentType] = useState("");
  const [sourceKind, setSourceKind] = useState("");
  const [crosscheckOutcome, setCrosscheckOutcome] = useState("");
  const [supplier, setSupplier] = useState("");
  const [invoiceNumber, setInvoiceNumber] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [minTotal, setMinTotal] = useState("");
  const [maxTotal, setMaxTotal] = useState("");
  const [showAdvancedFilters, setShowAdvancedFilters] = useState(false);
  const [offset, setOffset] = useState(0);

  const [appliedFilters, setAppliedFilters] = useState<RecordFilterQuery>({});
  const [records, setRecords] = useState<ExtractedRecord[]>([]);
  const [total, setTotal] = useState(0);
  const [counts, setCounts] = useState<QueueCounts>({
    all: null,
    needs_review: null,
    failed: null,
    valid: null,
  });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{ message: string; code?: string } | null>(null);
  const [unauthorized, setUnauthorized] = useState(false);

  const loadCounts = useCallback(async () => {
    if (!apiKey.trim()) return;
    try {
      const base = { ...appliedFilters, file_id: fileFilter?.id, limit: 1, offset: 0 };
      const [allRes, reviewRes, failedRes, validRes] = await Promise.all([
        listRecords(apiKey, base),
        listRecords(apiKey, { ...base, status: "needs_review" }),
        listRecords(apiKey, { ...base, status: "failed" }),
        listRecords(apiKey, { ...base, status: "valid" }),
      ]);
      setCounts({
        all: allRes.total,
        needs_review: reviewRes.total,
        failed: failedRes.total,
        valid: validRes.total,
      });
      if (!fileFilter && Object.keys(appliedFilters).length === 0) {
        onNeedsReviewCountChange(reviewRes.total);
      }
    } catch {
      // Main load handles errors and 401 state cleanly
    }
  }, [apiKey, appliedFilters, fileFilter, onNeedsReviewCountChange]);

  const load = useCallback(async (): Promise<boolean> => {
    if (!apiKey.trim()) return false;
    setLoading(true);
    setUnauthorized(false);
    try {
      const data = await listRecords(apiKey, {
        ...appliedFilters,
        file_id: fileFilter?.id,
        status: statusFilter || undefined,
        limit: PAGE_SIZE,
        offset,
      });
      setRecords(data.items);
      setTotal(data.total);
      setError(null);
      if (statusFilter === "needs_review" && !fileFilter && Object.keys(appliedFilters).length === 0) {
        onNeedsReviewCountChange(data.total);
      }
      return true;
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setUnauthorized(true);
        setError(null);
        onUnauthorized();
      } else if (err instanceof ApiError) {
        setError({ message: err.message, code: err.code });
      } else {
        setError({
          message: err instanceof Error ? err.message : "Failed to load records.",
        });
      }
      return false;
    } finally {
      setLoading(false);
    }
  }, [apiKey, appliedFilters, fileFilter, statusFilter, offset, onUnauthorized, onNeedsReviewCountChange]);

  useEffect(() => {
    let active = true;
    const run = async () => {
      const ok = await load();
      if (active && ok) {
        void loadCounts();
      }
    };
    void run();
    return () => {
      active = false;
    };
  }, [load, loadCounts]);

  // Put problems first within the fetched page (API also supports status=needs_review for full server filtering)
  const orderedRecords = useMemo(() => {
    if (statusFilter === "valid") return records;
    return [...records].sort((a, b) => recordProblemRank(a) - recordProblemRank(b));
  }, [records, statusFilter]);

  const handleApplyFilters = (e: React.FormEvent) => {
    e.preventDefault();
    setOffset(0);
    setAppliedFilters({
      document_type: documentType || undefined,
      source_kind: sourceKind || undefined,
      crosscheck_outcome: crosscheckOutcome || undefined,
      supplier: supplier.trim() || undefined,
      invoice_number: invoiceNumber.trim() || undefined,
      date_from: dateFrom || undefined,
      date_to: dateTo || undefined,
      min_total: minTotal.trim() || undefined,
      max_total: maxTotal.trim() || undefined,
    });
  };

  const handleResetFilters = () => {
    setStatusFilter("");
    setDocumentType("");
    setSourceKind("");
    setCrosscheckOutcome("");
    setSupplier("");
    setInvoiceNumber("");
    setDateFrom("");
    setDateTo("");
    setMinTotal("");
    setMaxTotal("");
    setOffset(0);
    setAppliedFilters({});
    if (fileFilter) {
      onClearFileFilter();
    }
  };

  const advancedCount = [sourceKind, dateFrom, dateTo, minTotal, maxTotal].filter(Boolean).length;
  const hasAnyFilter =
    Boolean(statusFilter) ||
    Boolean(fileFilter) ||
    Object.values(appliedFilters).some((v) => v !== undefined && v !== "");

  const pageStart = total === 0 ? 0 : offset + 1;
  const pageEnd = Math.min(offset + records.length, total);

  const countForTab = (val: string): number | null => {
    if (val === "") return counts.all;
    if (val === "needs_review") return counts.needs_review;
    if (val === "failed") return counts.failed;
    if (val === "valid") return counts.valid;
    return null;
  };

  if (unauthorized) {
    return (
      <div className="page-stack">
        <header className="page-header">
          <div>
            <h1>Review Queue</h1>
            <p className="page-subtitle">
              Verify extracted invoices and receipts, resolve arithmetic mismatches, and audit
              cross-document discrepancies.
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
          <h1>Review Queue</h1>
          <p className="page-subtitle">
            Problems surface first. Select any row to verify extracted figures beside the source
            document.
          </p>
        </div>
        <div className="header-actions">
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => {
              void load();
              void loadCounts();
            }}
          >
            <IconRefresh size={14} />
            <span>Refresh</span>
          </button>
          <button type="button" className="btn btn-primary btn-sm" onClick={onGoToUpload}>
            <IconUpload size={14} />
            <span>Upload files</span>
          </button>
        </div>
      </header>

      {fileFilter && (
        <div className="context-strip" role="status">
          <span>
            Filtered to source file: <strong>{fileFilter.filename}</strong>
          </span>
          <button type="button" className="btn btn-ghost btn-xs" onClick={onClearFileFilter}>
            <IconX size={13} />
            <span>Clear file filter</span>
          </button>
        </div>
      )}

      <section className="panel table-panel">
        {/* Queue Status Tabs */}
        <div className="panel-toolbar">
          <div className="queue-tabs" role="tablist" aria-label="Review queue filter">
            {QUEUE_TABS.map((tab) => {
              const cnt = countForTab(tab.value);
              const isActive = statusFilter === tab.value;
              return (
                <button
                  key={tab.value || "all"}
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  className={`queue-tab ${isActive ? "active" : ""}`}
                  onClick={() => {
                    setStatusFilter(tab.value);
                    setOffset(0);
                  }}
                >
                  <span>{tab.label}</span>
                  {cnt !== null && (
                    <span
                      className={`queue-tab-count num ${
                        tab.value === "needs_review" && cnt > 0
                          ? "count-warning"
                          : tab.value === "failed" && cnt > 0
                            ? "count-danger"
                            : ""
                      }`}
                    >
                      {cnt}
                    </span>
                  )}
                </button>
              );
            })}
          </div>

          {!statusFilter && records.length > 0 && (
            <span className="queue-sort-hint">Ordered: problems first</span>
          )}
        </div>

        {/* Structured Filters */}
        <form className="filter-bar" onSubmit={handleApplyFilters}>
          <div className="filter-bar-primary">
            <label className="filter-field">
              <span>Supplier</span>
              <input
                type="text"
                className="input input-sm"
                value={supplier}
                onChange={(e) => setSupplier(e.target.value)}
                placeholder="Filter supplier…"
              />
            </label>
            <label className="filter-field">
              <span>Invoice #</span>
              <input
                type="text"
                className="input input-sm num"
                value={invoiceNumber}
                onChange={(e) => setInvoiceNumber(e.target.value)}
                placeholder="e.g. POS-1001"
              />
            </label>
            <label className="filter-field">
              <span>Cross-check</span>
              <select
                className="input input-sm"
                value={crosscheckOutcome}
                onChange={(e) => setCrosscheckOutcome(e.target.value)}
              >
                <option value="">Any outcome</option>
                <option value="discrepancy">Discrepancy</option>
                <option value="duplicate">Duplicate</option>
                <option value="matched">Matched</option>
                <option value="unmatched">Unmatched</option>
              </select>
            </label>
            <label className="filter-field">
              <span>Type</span>
              <select
                className="input input-sm"
                value={documentType}
                onChange={(e) => setDocumentType(e.target.value)}
              >
                <option value="">All types</option>
                <option value="invoice">Invoice</option>
                <option value="receipt">Receipt</option>
              </select>
            </label>

            <div className="filter-bar-actions">
              <button
                type="button"
                className={`btn btn-secondary btn-sm ${showAdvancedFilters || advancedCount > 0 ? "btn-active" : ""}`}
                aria-expanded={showAdvancedFilters}
                onClick={() => setShowAdvancedFilters((v) => !v)}
              >
                <IconSliders size={14} />
                <span>More{advancedCount > 0 ? ` (${advancedCount})` : ""}</span>
              </button>
              <button type="submit" className="btn btn-primary btn-sm">
                Apply
              </button>
              {hasAnyFilter && (
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={handleResetFilters}
                >
                  Reset
                </button>
              )}
            </div>
          </div>

          {showAdvancedFilters && (
            <div className="filter-bar-secondary">
              <label className="filter-field">
                <span>Source format</span>
                <select
                  className="input input-sm"
                  value={sourceKind}
                  onChange={(e) => setSourceKind(e.target.value)}
                >
                  <option value="">All formats</option>
                  <option value="pdf">PDF</option>
                  <option value="image">Image (JPG/PNG/TIFF)</option>
                  <option value="spreadsheet">Spreadsheet (XLSX/XLS/CSV)</option>
                </select>
              </label>
              <label className="filter-field">
                <span>Date from</span>
                <input
                  type="date"
                  className="input input-sm num"
                  value={dateFrom}
                  onChange={(e) => setDateFrom(e.target.value)}
                />
              </label>
              <label className="filter-field">
                <span>Date to</span>
                <input
                  type="date"
                  className="input input-sm num"
                  value={dateTo}
                  onChange={(e) => setDateTo(e.target.value)}
                />
              </label>
              <label className="filter-field">
                <span>Min total</span>
                <input
                  type="text"
                  inputMode="decimal"
                  className="input input-sm num align-right"
                  value={minTotal}
                  onChange={(e) => setMinTotal(e.target.value)}
                  placeholder="0.00"
                />
              </label>
              <label className="filter-field">
                <span>Max total</span>
                <input
                  type="text"
                  inputMode="decimal"
                  className="input input-sm num align-right"
                  value={maxTotal}
                  onChange={(e) => setMaxTotal(e.target.value)}
                  placeholder="10,000.00"
                />
              </label>
            </div>
          )}
        </form>

        {error && (
          <div className="panel-alert-wrap">
            <ErrorPanel
              title="Could not load records"
              message={error.message}
              code={error.code}
              onRetry={() => void load()}
            />
          </div>
        )}

        {loading ? (
          <TableSkeleton rows={7} cols={6} />
        ) : orderedRecords.length === 0 ? (
          <EmptyState
            icon={<IconClipboardCheck size={22} />}
            title={
              statusFilter === "needs_review"
                ? "Review queue is clear"
                : hasAnyFilter
                  ? "No matching records"
                  : "No extracted records yet"
            }
            description={
              statusFilter === "needs_review"
                ? "All processed invoices and receipts currently pass validation and cross-checks."
                : hasAnyFilter
                  ? "Adjust or reset your active filters to see other processed records."
                  : "Upload PDFs, scanned images, or spreadsheets to start extracting and verifying financial data."
            }
            action={
              hasAnyFilter ? (
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={handleResetFilters}
                >
                  Reset filters
                </button>
              ) : (
                <button type="button" className="btn btn-primary btn-sm" onClick={onGoToUpload}>
                  <IconUpload size={14} />
                  <span>Upload documents</span>
                </button>
              )
            }
          />
        ) : (
          <>
            <div className="table-wrap">
              <table className="data-table clickable-rows">
                <thead>
                  <tr>
                    <th style={{ width: "136px" }}>Status</th>
                    <th>Supplier &amp; invoice</th>
                    <th>Reason / findings</th>
                    <th style={{ width: "148px" }}>Cross-check</th>
                    <th>Source</th>
                    <th className="align-right" style={{ width: "144px" }}>
                      Amount
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {orderedRecords.map((rec) => {
                    const reason = getRecordReasonSummary(rec);
                    const primaryCc =
                      rec.cross_checks.find((c) => c.outcome === "discrepancy") ??
                      rec.cross_checks.find((c) => c.outcome === "duplicate") ??
                      rec.cross_checks[0];

                    const locationLabel = rec.sheet_name
                      ? `${rec.sheet_name}${rec.row_number ? ` · row ${rec.row_number}` : ""}`
                      : rec.page_start
                        ? rec.page_end && rec.page_end !== rec.page_start
                          ? `pp. ${rec.page_start}–${rec.page_end}`
                          : `p. ${rec.page_start}`
                        : `seg #${rec.segment_index + 1}`;

                    const hasError =
                      rec.extraction_status === "failed" ||
                      rec.validation_issues.some((i) => i.severity === "error") ||
                      primaryCc?.outcome === "discrepancy";

                    const rowStatus =
                      rec.extraction_status === "failed" ? "failed" : rec.validation_status;
                    const rowTone =
                      rowStatus === "needs_review" && hasError ? "danger" : undefined;

                    return (
                      <tr
                        key={rec.id}
                        className={hasError ? "row-flagged" : ""}
                        tabIndex={0}
                        onClick={() => onSelectRecord(rec.id)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            onSelectRecord(rec.id);
                          }
                        }}
                      >
                        <td>
                          <div className="status-cell">
                            <StatusBadge status={rowStatus} tone={rowTone} compact />
                            {rec.is_manually_corrected && (
                              <span className="cell-subtag">Edited</span>
                            )}
                          </div>
                        </td>

                        <td>
                          <div className="cell-primary">
                            {rec.supplier_name || <span className="muted">Unknown supplier</span>}
                          </div>
                          <div className="cell-secondary num">
                            <span>{rec.invoice_number || "No invoice #"}</span>
                            <span aria-hidden="true">·</span>
                            <span>{rec.invoice_date || rec.invoice_date_raw || "No date"}</span>
                            <span aria-hidden="true">·</span>
                            <span className="capitalize">{humanizeLabel(rec.document_type)}</span>
                          </div>
                        </td>

                        <td>
                          <div className={`reason-text reason-${reason.tone}`}>
                            {reason.primary}
                          </div>
                          {reason.secondaryCount > 0 && (
                            <div className="cell-secondary num">
                              +{reason.secondaryCount} more finding
                              {reason.secondaryCount === 1 ? "" : "s"}
                            </div>
                          )}
                        </td>

                        <td>
                          {primaryCc ? (
                            <div className="status-cell">
                              <StatusBadge status={primaryCc.outcome} compact />
                              <span className="cell-secondary">
                                {humanizeCheckKind(primaryCc.check_kind)}
                              </span>
                            </div>
                          ) : (
                            <span className="muted">—</span>
                          )}
                        </td>

                        <td>
                          <div className="cell-primary truncate" title={rec.original_filename}>
                            {rec.original_filename}
                          </div>
                          <div className="cell-secondary">
                            {rec.source_kind} · {locationLabel}
                          </div>
                        </td>

                        <td className="align-right num amount-cell">
                          <strong>{formatMoneyDisplay(rec.total, rec.currency)}</strong>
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
