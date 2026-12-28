import { useState } from "react";
import { ApiError, searchRecords } from "../api";
import type { SearchResponse } from "../types";
import { formatMoneyDisplay, humanizeLabel } from "../utils/format";
import { IconSearch, IconSliders } from "./Icons";
import { AuthRequiredPanel, EmptyState, ErrorPanel, TableSkeleton } from "./StatePanels";
import { StatusBadge } from "./StatusBadge";

interface SearchScreenProps {
  apiKey: string;
  onSelectRecord: (recordId: string) => void;
  onUnauthorized: () => void;
  onOpenApiKey: () => void;
}

export function SearchScreen({
  apiKey,
  onSelectRecord,
  onUnauthorized,
  onOpenApiKey,
}: SearchScreenProps) {
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<"hybrid" | "keyword" | "semantic">("hybrid");
  const [documentType, setDocumentType] = useState("");
  const [sourceKind, setSourceKind] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [supplier, setSupplier] = useState("");
  const [currency, setCurrency] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [minTotal, setMinTotal] = useState("");
  const [maxTotal, setMaxTotal] = useState("");
  const [showFilters, setShowFilters] = useState(false);

  const [response, setResponse] = useState<SearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<{ message: string; code?: string } | null>(null);
  const [unauthorized, setUnauthorized] = useState(false);

  const runSearch = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (!apiKey.trim()) return;
    if (mode === "semantic" && !query.trim()) {
      setError({ message: "Enter a natural-language query to run semantic vector search." });
      return;
    }

    setLoading(true);
    setError(null);
    setUnauthorized(false);
    try {
      const data = await searchRecords(apiKey, {
        q: query.trim(),
        mode,
        document_type: documentType || undefined,
        source_kind: sourceKind || undefined,
        status: statusFilter || undefined,
        supplier: supplier.trim() || undefined,
        currency: currency.trim().toUpperCase() || undefined,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
        min_total: minTotal.trim() || undefined,
        max_total: maxTotal.trim() || undefined,
        limit: 30,
        offset: 0,
      });
      setResponse(data);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setUnauthorized(true);
        setError(null);
        onUnauthorized();
      } else if (err instanceof ApiError) {
        setError({ message: err.message, code: err.code });
      } else {
        setError({
          message: err instanceof Error ? err.message : "Search failed.",
        });
      }
    } finally {
      setLoading(false);
    }
  };

  const handleReset = () => {
    setQuery("");
    setMode("hybrid");
    setDocumentType("");
    setSourceKind("");
    setStatusFilter("");
    setSupplier("");
    setCurrency("");
    setDateFrom("");
    setDateTo("");
    setMinTotal("");
    setMaxTotal("");
    setResponse(null);
    setError(null);
  };

  const activeFilterCount = [
    documentType,
    sourceKind,
    statusFilter,
    supplier,
    currency,
    dateFrom,
    dateTo,
    minTotal,
    maxTotal,
  ].filter(Boolean).length;

  if (unauthorized) {
    return (
      <div className="page-stack">
        <header className="page-header">
          <div>
            <h1>Search</h1>
            <p className="page-subtitle">
              Query processed invoices and receipts with full-text keyword and pgvector semantic
              search.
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
          <h1>Search</h1>
          <p className="page-subtitle">
            Search across extracted invoices, line items, and source text using hybrid, keyword, or
            semantic vector ranking.
          </p>
        </div>
      </header>

      <section className="panel table-panel">
        <form onSubmit={(e) => void runSearch(e)} className="search-controls">
          <div className="search-bar-row">
            <div className="search-input-wrap">
              <IconSearch size={16} className="search-input-icon" />
              <input
                type="search"
                className="input search-input-with-icon"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder={
                  mode === "semantic"
                    ? "Describe items or concepts, e.g. office printer paper and toner…"
                    : "Search invoice numbers, suppliers, line items, or natural-language queries…"
                }
              />
            </div>

            <div className="segmented" role="radiogroup" aria-label="Search mode">
              {(
                [
                  ["hybrid", "Hybrid"],
                  ["keyword", "Keyword"],
                  ["semantic", "Semantic"],
                ] as const
              ).map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  role="radio"
                  aria-checked={mode === value}
                  className={mode === value ? "active" : ""}
                  onClick={() => setMode(value)}
                >
                  {label}
                </button>
              ))}
            </div>

            <button
              type="button"
              className={`btn btn-secondary btn-sm ${showFilters || activeFilterCount > 0 ? "btn-active" : ""}`}
              aria-expanded={showFilters}
              onClick={() => setShowFilters((v) => !v)}
            >
              <IconSliders size={14} />
              <span>Filters{activeFilterCount > 0 ? ` (${activeFilterCount})` : ""}</span>
            </button>

            <button type="submit" className="btn btn-primary btn-sm" disabled={loading}>
              {loading ? "Searching…" : "Search"}
            </button>
          </div>

          {showFilters && (
            <div className="filter-bar-secondary search-filter-grid">
              <label className="filter-field">
                <span>Document type</span>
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
              <label className="filter-field">
                <span>Source format</span>
                <select
                  className="input input-sm"
                  value={sourceKind}
                  onChange={(e) => setSourceKind(e.target.value)}
                >
                  <option value="">All formats</option>
                  <option value="pdf">PDF</option>
                  <option value="image">Image</option>
                  <option value="spreadsheet">Spreadsheet</option>
                </select>
              </label>
              <label className="filter-field">
                <span>Status</span>
                <select
                  className="input input-sm"
                  value={statusFilter}
                  onChange={(e) => setStatusFilter(e.target.value)}
                >
                  <option value="">Any status</option>
                  <option value="needs_review">Needs review</option>
                  <option value="valid">Verified</option>
                  <option value="failed">Failed</option>
                </select>
              </label>
              <label className="filter-field">
                <span>Supplier</span>
                <input
                  type="text"
                  className="input input-sm"
                  value={supplier}
                  onChange={(e) => setSupplier(e.target.value)}
                  placeholder="Contains…"
                />
              </label>
              <label className="filter-field">
                <span>Currency</span>
                <input
                  type="text"
                  maxLength={3}
                  className="input input-sm num"
                  value={currency}
                  onChange={(e) => setCurrency(e.target.value.toUpperCase())}
                  placeholder="USD"
                />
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
              <div className="filter-bar-actions">
                <button type="button" className="btn btn-ghost btn-sm" onClick={handleReset}>
                  Clear all
                </button>
              </div>
            </div>
          )}
        </form>

        {error && (
          <div className="panel-alert-wrap">
            <ErrorPanel
              title="Search could not complete"
              message={error.message}
              code={error.code}
              onRetry={() => void runSearch()}
            />
          </div>
        )}

        {loading ? (
          <TableSkeleton rows={6} cols={5} />
        ) : !response ? (
          <EmptyState
            icon={<IconSearch size={22} />}
            title="Search across processed documents"
            description="Enter an invoice number, supplier name, or natural-language description (such as “office printer paper and toner”) and run a hybrid, keyword, or semantic search."
          />
        ) : response.items.length === 0 ? (
          <EmptyState
            icon={<IconSearch size={22} />}
            title="No matching records found"
            description={`No records matched ${response.query ? `“${response.query}”` : "your selected filters"}. Try broadening filters or switching to Hybrid search.`}
            action={
              <button type="button" className="btn btn-secondary btn-sm" onClick={handleReset}>
                Clear search
              </button>
            }
          />
        ) : (
          <>
            <div className="search-result-strip">
              <span className="num">
                <strong>{response.total}</strong> result{response.total === 1 ? "" : "s"}
              </span>
              <span className="muted">·</span>
              <span className="muted">
                Mode: <strong className="ink-text">{response.effective_mode}</strong>
                {response.effective_mode !== response.mode
                  ? ` (fell back from ${response.mode})`
                  : ""}
              </span>
            </div>

            <div className="table-wrap">
              <table className="data-table clickable-rows">
                <thead>
                  <tr>
                    <th style={{ width: "136px" }}>Status</th>
                    <th>Supplier, invoice &amp; matched excerpt</th>
                    <th style={{ width: "190px" }}>Source</th>
                    <th className="align-right" style={{ width: "136px" }}>
                      Score
                    </th>
                    <th className="align-right" style={{ width: "144px" }}>
                      Amount
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {response.items.map((hit) => (
                    <tr
                      key={hit.record_id}
                      tabIndex={0}
                      onClick={() => onSelectRecord(hit.record_id)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          onSelectRecord(hit.record_id);
                        }
                      }}
                    >
                      <td>
                        <div className="status-cell">
                          <StatusBadge
                            status={
                              hit.extraction_status === "failed"
                                ? "failed"
                                : hit.validation_status
                            }
                            compact
                          />
                          {hit.is_manually_corrected && (
                            <span className="cell-subtag">Edited</span>
                          )}
                        </div>
                      </td>
                      <td>
                        <div className="cell-primary">
                          {hit.supplier_name || hit.original_filename}
                          {hit.invoice_number && (
                            <span className="hit-inv-num num"> #{hit.invoice_number}</span>
                          )}
                        </div>
                        <div className="cell-secondary num">
                          <span>{hit.invoice_date || "No date"}</span>
                          <span aria-hidden="true">·</span>
                          <span className="capitalize">{humanizeLabel(hit.document_type)}</span>
                        </div>
                        {hit.snippet && <p className="search-snippet">{hit.snippet}</p>}
                      </td>
                      <td>
                        <div className="cell-primary truncate" title={hit.original_filename}>
                          {hit.original_filename}
                        </div>
                        <div className="cell-secondary">{hit.source_kind}</div>
                      </td>
                      <td className="align-right num">
                        <div className="cell-primary">{hit.score.toFixed(4)}</div>
                        <div className="cell-secondary">
                          {hit.keyword_score !== null ? `KW ${hit.keyword_score.toFixed(2)}` : ""}
                          {hit.keyword_score !== null && hit.semantic_score !== null ? " · " : ""}
                          {hit.semantic_score !== null ? `Sem ${hit.semantic_score.toFixed(2)}` : ""}
                        </div>
                      </td>
                      <td className="align-right num amount-cell">
                        <strong>{formatMoneyDisplay(hit.total, hit.currency)}</strong>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>
    </div>
  );
}
