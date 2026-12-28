import { useCallback, useEffect, useState } from "react";
import { ApiError, listRecords } from "../api";
import type { ExtractedRecord, RecordFilterQuery } from "../types";
import { formatMoneyDisplay, humanizeLabel, statusTone } from "../utils/format";

const PAGE_SIZE = 25;

const STATUS_FILTERS = [
  { value: "", label: "All Records" },
  { value: "needs_review", label: "Needs Review" },
  { value: "valid", label: "Valid" },
  { value: "failed", label: "Extraction Failed" },
];

interface RecordsScreenProps {
  apiKey: string;
  fileFilter: { id: string; filename: string } | null;
  onClearFileFilter: () => void;
  onSelectRecord: (recordId: string) => void;
}

export function RecordsScreen({
  apiKey,
  fileFilter,
  onClearFileFilter,
  onSelectRecord,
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
  const [offset, setOffset] = useState(0);

  const [appliedFilters, setAppliedFilters] = useState<RecordFilterQuery>({});
  const [records, setRecords] = useState<ExtractedRecord[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!apiKey.trim()) return;
    setLoading(true);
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
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? `${err.code}: ${err.message}`
          : err instanceof Error
            ? err.message
            : "Failed to load records.";
      setError(msg);
    } finally {
      setLoading(false);
    }
  }, [apiKey, appliedFilters, fileFilter?.id, statusFilter, offset]);

  useEffect(() => {
    void load();
  }, [load]);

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

  const pageStart = total === 0 ? 0 : offset + 1;
  const pageEnd = Math.min(offset + records.length, total);

  return (
    <div className="page-stack">
      <section className="page-header">
        <div>
          <h1>Extracted Records</h1>
          <p className="page-subtitle">
            Review extracted invoices and receipts, filter by validation or cross-check status, and
            open any record to inspect its source and apply corrections.
          </p>
        </div>
        <div className="header-actions">
          <button type="button" className="btn btn-secondary" onClick={() => void load()}>
            Refresh
          </button>
        </div>
      </section>

      {fileFilter && (
        <div className="active-context-bar">
          <span>
            Showing records from document: <strong>{fileFilter.filename}</strong>
          </span>
          <button type="button" className="btn btn-ghost btn-sm" onClick={onClearFileFilter}>
            Show all documents
          </button>
        </div>
      )}

      <section className="card">
        <div className="filter-pills" role="tablist" aria-label="Record status filter">
          {STATUS_FILTERS.map((tab) => (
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

        <form className="filters-grid" onSubmit={handleApplyFilters}>
          <label className="filter-field">
            <span>Supplier</span>
            <input
              type="text"
              className="input"
              value={supplier}
              onChange={(e) => setSupplier(e.target.value)}
              placeholder="e.g. Padma, Acme"
            />
          </label>
          <label className="filter-field">
            <span>Invoice #</span>
            <input
              type="text"
              className="input"
              value={invoiceNumber}
              onChange={(e) => setInvoiceNumber(e.target.value)}
              placeholder="e.g. INV-1001"
            />
          </label>
          <label className="filter-field">
            <span>Document Type</span>
            <select
              className="input"
              value={documentType}
              onChange={(e) => setDocumentType(e.target.value)}
            >
              <option value="">All types</option>
              <option value="invoice">Invoice</option>
              <option value="receipt">Receipt</option>
            </select>
          </label>
          <label className="filter-field">
            <span>Source Format</span>
            <select
              className="input"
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
            <span>Cross-Check</span>
            <select
              className="input"
              value={crosscheckOutcome}
              onChange={(e) => setCrosscheckOutcome(e.target.value)}
            >
              <option value="">Any</option>
              <option value="discrepancy">Discrepancy</option>
              <option value="duplicate">Duplicate</option>
              <option value="matched">Matched</option>
              <option value="unmatched">Unmatched</option>
            </select>
          </label>
          <label className="filter-field">
            <span>Date From</span>
            <input
              type="date"
              className="input"
              value={dateFrom}
              onChange={(e) => setDateFrom(e.target.value)}
            />
          </label>
          <label className="filter-field">
            <span>Date To</span>
            <input
              type="date"
              className="input"
              value={dateTo}
              onChange={(e) => setDateTo(e.target.value)}
            />
          </label>
          <label className="filter-field">
            <span>Min Total</span>
            <input
              type="text"
              inputMode="decimal"
              className="input"
              value={minTotal}
              onChange={(e) => setMinTotal(e.target.value)}
              placeholder="0.00"
            />
          </label>
          <label className="filter-field">
            <span>Max Total</span>
            <input
              type="text"
              inputMode="decimal"
              className="input"
              value={maxTotal}
              onChange={(e) => setMaxTotal(e.target.value)}
              placeholder="10000.00"
            />
          </label>
          <div className="filter-actions">
            <button type="submit" className="btn btn-primary btn-sm">
              Apply Filters
            </button>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={handleResetFilters}
            >
              Reset
            </button>
          </div>
        </form>

        {error && (
          <div className="alert alert-danger" role="alert">
            {error}
          </div>
        )}

        {loading ? (
          <div className="state-box">Loading extracted records…</div>
        ) : records.length === 0 ? (
          <div className="state-box">
            No records match the current filters. Try clearing filters or uploading documents.
          </div>
        ) : (
          <>
            <div className="table-wrap">
              <table className="data-table clickable-rows">
                <thead>
                  <tr>
                    <th>Supplier &amp; Customer</th>
                    <th>Invoice # / Date</th>
                    <th>Type</th>
                    <th>Source</th>
                    <th className="align-right">Total</th>
                    <th>Validation</th>
                    <th>Cross-Check</th>
                  </tr>
                </thead>
                <tbody>
                  {records.map((rec) => {
                    const errorCount = rec.validation_issues.filter(
                      (i) => i.severity === "error",
                    ).length;
                    const warnCount = rec.validation_issues.length - errorCount;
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

                    return (
                      <tr
                        key={rec.id}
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
                          <div className="cell-primary">
                            {rec.supplier_name || <span className="muted">Unknown supplier</span>}
                          </div>
                          {rec.customer_name && (
                            <div className="cell-secondary">To: {rec.customer_name}</div>
                          )}
                        </td>
                        <td>
                          <div className="cell-primary num">
                            {rec.invoice_number || <span className="muted">—</span>}
                          </div>
                          <div className="cell-secondary num">
                            {rec.invoice_date || rec.invoice_date_raw || "No date"}
                          </div>
                        </td>
                        <td>
                          <span className="pill pill-neutral">
                            {humanizeLabel(rec.document_type)}
                          </span>
                          {rec.is_manually_corrected && (
                            <span className="pill pill-info pill-inline">edited</span>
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
                        <td className="align-right num">
                          <strong>{formatMoneyDisplay(rec.total, rec.currency)}</strong>
                        </td>
                        <td>
                          <span
                            className={`pill pill-${statusTone(
                              rec.extraction_status === "failed" ? "failed" : rec.validation_status,
                            )}`}
                          >
                            {rec.extraction_status === "failed"
                              ? "extraction failed"
                              : humanizeLabel(rec.validation_status)}
                          </span>
                          {(errorCount > 0 || warnCount > 0) && (
                            <div className="cell-secondary">
                              {errorCount > 0 ? `${errorCount} err` : ""}
                              {errorCount > 0 && warnCount > 0 ? " · " : ""}
                              {warnCount > 0 ? `${warnCount} warn` : ""}
                            </div>
                          )}
                        </td>
                        <td>
                          {primaryCc ? (
                            <div>
                              <span className={`pill pill-${statusTone(primaryCc.outcome)}`}>
                                {humanizeLabel(primaryCc.outcome)}
                              </span>
                              <div className="cell-secondary">
                                {humanizeLabel(primaryCc.check_kind)}
                              </div>
                            </div>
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
