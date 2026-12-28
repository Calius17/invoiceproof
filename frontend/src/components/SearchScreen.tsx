import { useState } from "react";
import { ApiError, searchRecords } from "../api";
import type { SearchResponse } from "../types";
import { formatMoneyDisplay, humanizeLabel, statusTone } from "../utils/format";

interface SearchScreenProps {
  apiKey: string;
  onSelectRecord: (recordId: string) => void;
}

export function SearchScreen({ apiKey, onSelectRecord }: SearchScreenProps) {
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

  const [response, setResponse] = useState<SearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const runSearch = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (!apiKey.trim()) return;
    if (mode === "semantic" && !query.trim()) {
      setError("Enter a natural-language query to run semantic vector search.");
      return;
    }

    setLoading(true);
    setError(null);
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
      const msg =
        err instanceof ApiError
          ? `${err.code}: ${err.message}`
          : err instanceof Error
            ? err.message
            : "Search failed.";
      setError(msg);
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

  return (
    <div className="page-stack">
      <section className="page-header">
        <div>
          <h1>Search Documents &amp; Records</h1>
          <p className="page-subtitle">
            Search across extracted invoices and receipts using PostgreSQL full-text keyword search,
            768-dimension pgvector semantic search, or hybrid Reciprocal Rank Fusion.
          </p>
        </div>
      </section>

      <section className="card">
        <form onSubmit={(e) => void runSearch(e)} className="search-form">
          <div className="search-bar-row">
            <input
              type="search"
              className="input search-input"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={
                mode === "semantic"
                  ? "Describe what you are looking for, e.g. office printer paper and toner…"
                  : "Search invoice numbers, suppliers, line items, or natural-language topics…"
              }
            />
            <div className="segmented-control" role="radiogroup" aria-label="Search mode">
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
            <button type="submit" className="btn btn-primary" disabled={loading}>
              {loading ? "Searching…" : "Search"}
            </button>
          </div>

          <div className="filters-grid">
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
                <option value="image">Image</option>
                <option value="spreadsheet">Spreadsheet</option>
              </select>
            </label>
            <label className="filter-field">
              <span>Validation Status</span>
              <select
                className="input"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
              >
                <option value="">Any status</option>
                <option value="needs_review">Needs Review</option>
                <option value="valid">Valid</option>
                <option value="failed">Failed</option>
              </select>
            </label>
            <label className="filter-field">
              <span>Supplier</span>
              <input
                type="text"
                className="input"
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
                className="input num"
                value={currency}
                onChange={(e) => setCurrency(e.target.value.toUpperCase())}
                placeholder="USD"
              />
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
                className="input num"
                value={minTotal}
                onChange={(e) => setMinTotal(e.target.value)}
              />
            </label>
            <label className="filter-field">
              <span>Max Total</span>
              <input
                type="text"
                inputMode="decimal"
                className="input num"
                value={maxTotal}
                onChange={(e) => setMaxTotal(e.target.value)}
              />
            </label>
            <div className="filter-actions">
              <button type="button" className="btn btn-ghost btn-sm" onClick={handleReset}>
                Clear
              </button>
            </div>
          </div>
        </form>

        {error && (
          <div className="alert alert-danger" role="alert">
            {error}
          </div>
        )}

        {loading ? (
          <div className="state-box">Running {mode} search…</div>
        ) : !response ? (
          <div className="state-box">
            Enter a query or choose filters and click <strong>Search</strong> to query processed
            records.
          </div>
        ) : response.items.length === 0 ? (
          <div className="state-box">
            No matching records found for {response.query ? `“${response.query}”` : "your filters"}.
          </div>
        ) : (
          <div className="search-results">
            <div className="search-summary">
              <span>
                <strong>{response.total}</strong> result{response.total === 1 ? "" : "s"} · mode:{" "}
                <strong>{response.effective_mode}</strong>
                {response.effective_mode !== response.mode && (
                  <span className="muted">
                    {" "}
                    (requested {response.mode}, fell back to {response.effective_mode})
                  </span>
                )}
              </span>
            </div>

            <ul className="hit-list">
              {response.items.map((hit) => (
                <li key={hit.record_id}>
                  <button
                    type="button"
                    className="hit-card"
                    onClick={() => onSelectRecord(hit.record_id)}
                  >
                    <div className="hit-header">
                      <div className="hit-title-group">
                        <strong>
                          {hit.supplier_name || hit.original_filename}
                        </strong>
                        {hit.invoice_number && (
                          <span className="muted num">#{hit.invoice_number}</span>
                        )}
                        <span className="pill pill-neutral">
                          {humanizeLabel(hit.document_type)}
                        </span>
                        <span className={`pill pill-${statusTone(hit.validation_status)}`}>
                          {humanizeLabel(hit.validation_status)}
                        </span>
                      </div>
                      <div className="hit-amount num">
                        <strong>{formatMoneyDisplay(hit.total, hit.currency)}</strong>
                      </div>
                    </div>

                    <p className="hit-snippet">{hit.snippet || "No preview snippet available."}</p>

                    <div className="hit-meta num">
                      <span>{hit.original_filename}</span>
                      <span>{hit.invoice_date || "No date"}</span>
                      <span>Score: {hit.score.toFixed(4)}</span>
                      {hit.keyword_score !== null && (
                        <span>KW: {hit.keyword_score.toFixed(4)}</span>
                      )}
                      {hit.semantic_score !== null && (
                        <span>Sem: {hit.semantic_score.toFixed(4)}</span>
                      )}
                    </div>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
      </section>
    </div>
  );
}
