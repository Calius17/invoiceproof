import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ApiError,
  downloadDocumentFile,
  fetchDocumentPreview,
  getRecord,
  patchRecord,
} from "../api";
import type {
  ExtractedRecord,
  LineItemPatchInput,
  RecordPatchPayload,
} from "../types";
import { formatDateTime, formatMoneyDisplay, humanizeLabel, statusTone } from "../utils/format";

interface RecordDetailScreenProps {
  recordId: string;
  apiKey: string;
  onBack: () => void;
  onOpenRecord: (recordId: string) => void;
}

interface EditableFormState {
  document_type: "invoice" | "receipt";
  invoice_number: string;
  invoice_date: string;
  supplier_name: string;
  customer_name: string;
  currency: string;
  subtotal: string;
  tax: string;
  discount: string;
  shipping: string;
  total: string;
  line_items: Array<{
    description: string;
    quantity: string;
    unit_price: string;
    amount: string;
  }>;
  note: string;
}

function recordToForm(rec: ExtractedRecord): EditableFormState {
  return {
    document_type: rec.document_type === "receipt" ? "receipt" : "invoice",
    invoice_number: rec.invoice_number ?? "",
    invoice_date: rec.invoice_date ?? "",
    supplier_name: rec.supplier_name ?? "",
    customer_name: rec.customer_name ?? "",
    currency: rec.currency ?? "",
    subtotal: rec.subtotal ?? "",
    tax: rec.tax ?? "",
    discount: rec.discount ?? "",
    shipping: rec.shipping ?? "",
    total: rec.total ?? "",
    line_items: rec.line_items.map((item) => ({
      description: item.description ?? "",
      quantity: item.quantity ?? "",
      unit_price: item.unit_price ?? "",
      amount: item.amount ?? "",
    })),
    note: "",
  };
}

function renderHighlightedText(rawText: string, evidence: Record<string, string>) {
  const snippets = Array.from(
    new Set(
      Object.values(evidence)
        .map((s) => s.trim())
        .filter((s) => s.length >= 3),
    ),
  ).sort((a, b) => b.length - a.length);

  if (!rawText) {
    return <span className="muted">No extracted text stored for this segment.</span>;
  }
  if (snippets.length === 0) {
    return rawText;
  }

  // Find non-overlapping matches safely without dangerouslySetInnerHTML
  const lower = rawText.toLowerCase();
  const spans: Array<{ start: number; end: number }> = [];
  for (const snippet of snippets) {
    const needle = snippet.toLowerCase();
    let idx = lower.indexOf(needle);
    while (idx !== -1) {
      const end = idx + needle.length;
      const overlaps = spans.some((s) => !(end <= s.start || idx >= s.end));
      if (!overlaps) {
        spans.push({ start: idx, end });
      }
      idx = lower.indexOf(needle, end);
    }
  }
  if (spans.length === 0) {
    return rawText;
  }
  spans.sort((a, b) => a.start - b.start);

  const nodes: React.ReactNode[] = [];
  let cursor = 0;
  spans.forEach((span, i) => {
    if (span.start > cursor) {
      nodes.push(<span key={`t-${i}`}>{rawText.slice(cursor, span.start)}</span>);
    }
    nodes.push(
      <mark key={`m-${i}`} className="evidence-mark">
        {rawText.slice(span.start, span.end)}
      </mark>,
    );
    cursor = span.end;
  });
  if (cursor < rawText.length) {
    nodes.push(<span key="t-end">{rawText.slice(cursor)}</span>);
  }
  return nodes;
}

function formatDiffValue(val: unknown): string {
  if (val === null || val === undefined) return "null";
  if (typeof val === "string") return val;
  try {
    return JSON.stringify(val);
  } catch {
    return String(val);
  }
}

export function RecordDetailScreen({
  recordId,
  apiKey,
  onBack,
  onOpenRecord,
}: RecordDetailScreenProps) {
  const [record, setRecord] = useState<ExtractedRecord | null>(null);
  const [form, setForm] = useState<EditableFormState | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [rightTab, setRightTab] = useState<"edit" | "issues" | "history">("edit");
  const [previewMode, setPreviewMode] = useState<"visual" | "text">("visual");
  const [previewPage, setPreviewPage] = useState(1);
  const [previewTotalPages, setPreviewTotalPages] = useState(1);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [zoomPct, setZoomPct] = useState<100 | 125 | 150>(100);

  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveMessage, setSaveMessage] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);

  const loadRecord = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    setSaveError(null);
    setSaveMessage(null);
    try {
      const rec = await getRecord(recordId, apiKey);
      setRecord(rec);
      setForm(recordToForm(rec));
      setPreviewMode(rec.source_kind === "spreadsheet" ? "text" : "visual");
      setPreviewPage(rec.page_start ?? 1);
      setPreviewTotalPages(rec.page_end ?? rec.page_start ?? 1);
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? `${err.code}: ${err.message}`
          : err instanceof Error
            ? err.message
            : "Failed to load record.";
      setLoadError(msg);
    } finally {
      setLoading(false);
    }
  }, [recordId, apiKey]);

  useEffect(() => {
    void loadRecord();
  }, [loadRecord]);

  // Fetch authenticated PNG preview when in visual mode for PDF / Image records
  useEffect(() => {
    if (!record || record.source_kind === "spreadsheet" || previewMode !== "visual") {
      return;
    }

    const controller = new AbortController();
    let activeBlobUrl: string | null = null;
    setPreviewLoading(true);
    setPreviewError(null);

    fetchDocumentPreview(record.source_file_id, previewPage, apiKey, controller.signal)
      .then(({ blobUrl, totalPages }) => {
        activeBlobUrl = blobUrl;
        setPreviewUrl((prev) => {
          if (prev) URL.revokeObjectURL(prev);
          return blobUrl;
        });
        setPreviewTotalPages(totalPages);
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        const msg =
          err instanceof ApiError
            ? `${err.code}: ${err.message}`
            : err instanceof Error
              ? err.message
              : "Failed to load preview.";
        setPreviewError(msg);
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setPreviewLoading(false);
        }
      });

    return () => {
      controller.abort();
      if (activeBlobUrl) {
        URL.revokeObjectURL(activeBlobUrl);
      }
    };
  }, [record?.source_file_id, record?.source_kind, previewMode, previewPage, apiKey]);

  // Clean up any leftover blob URL on unmount
  useEffect(() => {
    return () => {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
    };
  }, [previewUrl]);

  const uncertainSet = useMemo(
    () => new Set(record?.uncertain_fields ?? []),
    [record?.uncertain_fields],
  );

  const isDirty = useMemo(() => {
    if (!record || !form) return false;
    const base = recordToForm(record);
    return JSON.stringify(base) !== JSON.stringify(form);
  }, [record, form]);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!record || !form || saving) return;

    const toOpt = (v: string): string | null => {
      const trimmed = v.trim();
      return trimmed.length > 0 ? trimmed : null;
    };

    const lineItemsPayload: LineItemPatchInput[] = form.line_items.map((row) => ({
      description: toOpt(row.description),
      quantity: toOpt(row.quantity),
      unit_price: toOpt(row.unit_price),
      amount: toOpt(row.amount),
    }));

    const payload: RecordPatchPayload = {
      document_type: form.document_type,
      invoice_number: toOpt(form.invoice_number),
      invoice_date: toOpt(form.invoice_date),
      supplier_name: toOpt(form.supplier_name),
      customer_name: toOpt(form.customer_name),
      currency: toOpt(form.currency),
      subtotal: toOpt(form.subtotal),
      tax: toOpt(form.tax),
      discount: toOpt(form.discount),
      shipping: toOpt(form.shipping),
      total: toOpt(form.total),
      line_items: lineItemsPayload,
      note: toOpt(form.note),
    };

    setSaving(true);
    setSaveError(null);
    setSaveMessage(null);
    try {
      const updated = await patchRecord(record.id, payload, apiKey);
      setRecord(updated);
      setForm(recordToForm(updated));
      setSaveMessage(
        updated.needs_review
          ? "Saved corrections and re-validated. Review remaining issues below."
          : "Saved corrections and re-validated. All validation checks now pass.",
      );
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? `${err.code}: ${err.message}`
          : err instanceof Error
            ? err.message
            : "Failed to save changes.";
      setSaveError(msg);
    } finally {
      setSaving(false);
    }
  };

  const handleDownload = async () => {
    if (!record || downloading) return;
    setDownloading(true);
    setSaveError(null);
    try {
      await downloadDocumentFile(record.source_file_id, record.original_filename, apiKey);
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? `${err.code}: ${err.message}`
          : err instanceof Error
            ? err.message
            : "Download failed.";
      setSaveError(msg);
    } finally {
      setDownloading(false);
    }
  };

  if (loading) {
    return (
      <div className="page-stack">
        <div className="detail-toolbar">
          <button type="button" className="btn btn-secondary btn-sm" onClick={onBack}>
            ← Back
          </button>
        </div>
        <div className="card">
          <div className="state-box">Loading record details…</div>
        </div>
      </div>
    );
  }

  if (loadError || !record || !form) {
    return (
      <div className="page-stack">
        <div className="detail-toolbar">
          <button type="button" className="btn btn-secondary btn-sm" onClick={onBack}>
            ← Back
          </button>
        </div>
        <div className="card">
          <div className="alert alert-danger" role="alert">
            {loadError || "Record could not be loaded."}
          </div>
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => void loadRecord()}>
            Try Again
          </button>
        </div>
      </div>
    );
  }

  const canVisualPreview = record.source_kind !== "spreadsheet";
  const locationText = record.sheet_name
    ? `Sheet "${record.sheet_name}"${record.row_number ? `, Row ${record.row_number}` : ""}`
    : record.page_start
      ? record.page_end && record.page_end !== record.page_start
        ? `Pages ${record.page_start}–${record.page_end}`
        : `Page ${record.page_start}`
      : `Segment #${record.segment_index + 1}`;

  const evidenceEntries = Object.entries(record.evidence).filter(([, v]) => Boolean(v));

  return (
    <div className="page-stack">
      <div className="detail-toolbar">
        <div className="detail-toolbar-left">
          <button type="button" className="btn btn-secondary btn-sm" onClick={onBack}>
            ← Back
          </button>
          <div>
            <div className="detail-title-row">
              <h1>{record.supplier_name || record.original_filename}</h1>
              <span className={`pill pill-${statusTone(record.validation_status)}`}>
                {humanizeLabel(record.validation_status)}
              </span>
              <span className="pill pill-neutral">{humanizeLabel(record.document_type)}</span>
              {record.is_manually_corrected && (
                <span className="pill pill-info">manually corrected</span>
              )}
            </div>
            <p className="detail-meta">
              {record.original_filename} · {locationText} · extracted via{" "}
              {humanizeLabel(record.extraction_mode)}
            </p>
          </div>
        </div>

        <div className="detail-toolbar-right">
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={downloading}
            onClick={() => void handleDownload()}
          >
            {downloading ? "Downloading…" : "Download Source"}
          </button>
        </div>
      </div>

      <div className="split-workspace">
        {/* LEFT PANE: Source Preview & Extracted Text */}
        <section className="card preview-pane">
          <div className="pane-header">
            <div className="segmented-control" role="tablist" aria-label="Source preview mode">
              {canVisualPreview && (
                <button
                  type="button"
                  role="tab"
                  aria-selected={previewMode === "visual"}
                  className={previewMode === "visual" ? "active" : ""}
                  onClick={() => setPreviewMode("visual")}
                >
                  Source Preview
                </button>
              )}
              <button
                type="button"
                role="tab"
                aria-selected={previewMode === "text"}
                className={previewMode === "text" ? "active" : ""}
                onClick={() => setPreviewMode("text")}
              >
                Text &amp; Evidence
              </button>
            </div>

            {canVisualPreview && previewMode === "visual" && (
              <div className="preview-controls">
                <div className="page-nav">
                  <button
                    type="button"
                    className="btn btn-ghost btn-xs"
                    disabled={previewPage <= 1 || previewLoading}
                    onClick={() => setPreviewPage((p) => Math.max(1, p - 1))}
                  >
                    Prev
                  </button>
                  <span className="num muted">
                    p. {previewPage} / {previewTotalPages}
                  </span>
                  <button
                    type="button"
                    className="btn btn-ghost btn-xs"
                    disabled={previewPage >= previewTotalPages || previewLoading}
                    onClick={() => setPreviewPage((p) => Math.min(previewTotalPages, p + 1))}
                  >
                    Next
                  </button>
                </div>

                <div className="zoom-nav">
                  {([100, 125, 150] as const).map((z) => (
                    <button
                      key={z}
                      type="button"
                      className={`btn btn-ghost btn-xs ${zoomPct === z ? "active" : ""}`}
                      onClick={() => setZoomPct(z)}
                    >
                      {z}%
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>

          {canVisualPreview && previewMode === "visual" ? (
            <div className="preview-canvas">
              {previewLoading && <div className="state-box">Rendering page {previewPage}…</div>}
              {!previewLoading && previewError && (
                <div className="state-box">
                  <div className="alert alert-danger">{previewError}</div>
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={() => setPreviewMode("text")}
                  >
                    Switch to Text &amp; Evidence
                  </button>
                </div>
              )}
              {!previewLoading && !previewError && previewUrl && (
                <img
                  src={previewUrl}
                  alt={`Preview of ${record.original_filename}, page ${previewPage}`}
                  className="preview-image"
                  style={{ width: `${zoomPct}%` }}
                />
              )}
            </div>
          ) : (
            <div className="text-preview-body">
              {record.source_kind === "spreadsheet" && (
                <div className="spreadsheet-banner">
                  <strong>Spreadsheet source:</strong> {record.original_filename} · {locationText}
                </div>
              )}

              {evidenceEntries.length > 0 && (
                <div className="evidence-panel">
                  <h3>Extracted Evidence Snippets</h3>
                  <dl className="evidence-list">
                    {evidenceEntries.map(([field, snippet]) => (
                      <div key={field} className="evidence-row">
                        <dt>{humanizeLabel(field)}</dt>
                        <dd>{snippet}</dd>
                      </div>
                    ))}
                  </dl>
                </div>
              )}

              <div className="raw-text-panel">
                <h3>Raw Extracted Text</h3>
                <pre className="raw-text-box">
                  {renderHighlightedText(record.raw_text, record.evidence)}
                </pre>
              </div>
            </div>
          )}
        </section>

        {/* RIGHT PANE: Editable Fields, Line Items, Errors, Cross-Checks, History */}
        <section className="card editor-pane">
          <div className="pane-header">
            <div className="segmented-control" role="tablist" aria-label="Record details sections">
              <button
                type="button"
                role="tab"
                aria-selected={rightTab === "edit"}
                className={rightTab === "edit" ? "active" : ""}
                onClick={() => setRightTab("edit")}
              >
                Fields &amp; Line Items
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={rightTab === "issues"}
                className={rightTab === "issues" ? "active" : ""}
                onClick={() => setRightTab("issues")}
              >
                Errors &amp; Cross-Checks
                {(record.validation_issues.length > 0 || record.cross_checks.length > 0) && (
                  <span className="tab-badge">
                    {record.validation_issues.length + record.cross_checks.length}
                  </span>
                )}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={rightTab === "history"}
                className={rightTab === "history" ? "active" : ""}
                onClick={() => setRightTab("history")}
              >
                History
                {record.revisions.length > 0 && (
                  <span className="tab-badge">{record.revisions.length}</span>
                )}
              </button>
            </div>
          </div>

          {saveError && (
            <div className="alert alert-danger" role="alert">
              {saveError}
            </div>
          )}
          {saveMessage && <div className="alert alert-success">{saveMessage}</div>}

          {rightTab === "edit" && (
            <div className="editor-content">
              {/* Inline summary of validation errors if any */}
              {record.validation_issues.length > 0 && (
                <div className="subpanel subpanel-warn">
                  <div className="subpanel-header">
                    <h3>Validation Issues ({record.validation_issues.length})</h3>
                  </div>
                  <ul className="issue-list">
                    {record.validation_issues.map((issue, idx) => (
                      <li key={`${issue.code}-${idx}`} className="issue-item">
                        <div className="issue-head">
                          <span className={`pill pill-${statusTone(issue.severity)}`}>
                            {issue.severity}
                          </span>
                          <code className="issue-code">{issue.code}</code>
                          {issue.field && (
                            <span className="muted">field: {humanizeLabel(issue.field)}</span>
                          )}
                        </div>
                        <p className="issue-msg">{issue.message}</p>
                        {(issue.expected_value || issue.actual_value) && (
                          <div className="issue-compare num">
                            {issue.expected_value && (
                              <span>
                                Expected: <strong>{issue.expected_value}</strong>
                              </span>
                            )}
                            {issue.actual_value && (
                              <span>
                                Actual: <strong>{issue.actual_value}</strong>
                              </span>
                            )}
                          </div>
                        )}
                        {issue.related_record_id && (
                          <button
                            type="button"
                            className="link-button"
                            onClick={() => onOpenRecord(issue.related_record_id!)}
                          >
                            Inspect related record →
                          </button>
                        )}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {/* Inline summary of cross-check differences if any */}
              {record.cross_checks.length > 0 && (
                <div className="subpanel">
                  <div className="subpanel-header">
                    <h3>Cross-Check Comparisons ({record.cross_checks.length})</h3>
                  </div>
                  <div className="crosscheck-list">
                    {record.cross_checks.map((cc) => {
                      const diffEntries = Object.entries(cc.diff || {});
                      return (
                        <div key={cc.id} className="crosscheck-card">
                          <div className="crosscheck-head">
                            <div className="crosscheck-badges">
                              <span className={`pill pill-${statusTone(cc.outcome)}`}>
                                {humanizeLabel(cc.outcome)}
                              </span>
                              <span className="pill pill-neutral">
                                {humanizeLabel(cc.check_kind)}
                              </span>
                              <span className="muted">
                                {humanizeLabel(cc.match_tier)} ({cc.match_confidence})
                              </span>
                            </div>
                            <button
                              type="button"
                              className="link-button"
                              onClick={() => onOpenRecord(cc.counterpart_record_id)}
                            >
                              {cc.counterpart_label || "Open counterpart"} →
                            </button>
                          </div>

                          {diffEntries.length > 0 && (
                            <table className="diff-table num">
                              <thead>
                                <tr>
                                  <th>Field</th>
                                  <th>Source</th>
                                  <th>Target</th>
                                  <th>Delta</th>
                                </tr>
                              </thead>
                              <tbody>
                                {diffEntries.map(([field, d]) => (
                                  <tr key={field}>
                                    <td>{humanizeLabel(field)}</td>
                                    <td>{formatDiffValue(d?.source)}</td>
                                    <td>{formatDiffValue(d?.target)}</td>
                                    <td>{d?.delta !== undefined ? formatDiffValue(d.delta) : "—"}</td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}

              <form onSubmit={handleSave} className="edit-form">
                <div className="form-grid">
                  <label className="form-field">
                    <span>Document Type</span>
                    <select
                      className="input"
                      value={form.document_type}
                      onChange={(e) =>
                        setForm({
                          ...form,
                          document_type: e.target.value === "receipt" ? "receipt" : "invoice",
                        })
                      }
                    >
                      <option value="invoice">Invoice</option>
                      <option value="receipt">Receipt</option>
                    </select>
                  </label>

                  <label className="form-field">
                    <span>
                      Invoice Number
                      {uncertainSet.has("invoice_number") && (
                        <em className="uncertain-tag">uncertain</em>
                      )}
                    </span>
                    <input
                      type="text"
                      className={`input num ${uncertainSet.has("invoice_number") ? "input-uncertain" : ""}`}
                      value={form.invoice_number}
                      onChange={(e) => setForm({ ...form, invoice_number: e.target.value })}
                      placeholder="Null if none"
                    />
                  </label>

                  <label className="form-field">
                    <span>
                      Invoice Date (YYYY-MM-DD)
                      {uncertainSet.has("invoice_date") && (
                        <em className="uncertain-tag">uncertain</em>
                      )}
                    </span>
                    <input
                      type="date"
                      className={`input num ${uncertainSet.has("invoice_date") ? "input-uncertain" : ""}`}
                      value={form.invoice_date}
                      onChange={(e) => setForm({ ...form, invoice_date: e.target.value })}
                    />
                    {record.invoice_date_raw && (
                      <small className="field-hint">Raw: {record.invoice_date_raw}</small>
                    )}
                  </label>

                  <label className="form-field">
                    <span>
                      Currency (ISO 4217)
                      {uncertainSet.has("currency") && <em className="uncertain-tag">uncertain</em>}
                    </span>
                    <input
                      type="text"
                      maxLength={3}
                      className={`input num ${uncertainSet.has("currency") ? "input-uncertain" : ""}`}
                      value={form.currency}
                      onChange={(e) =>
                        setForm({ ...form, currency: e.target.value.toUpperCase() })
                      }
                      placeholder="USD, EUR, BDT"
                    />
                  </label>

                  <label className="form-field form-field-wide">
                    <span>
                      Supplier Name
                      {uncertainSet.has("supplier_name") && (
                        <em className="uncertain-tag">uncertain</em>
                      )}
                    </span>
                    <input
                      type="text"
                      className={`input ${uncertainSet.has("supplier_name") ? "input-uncertain" : ""}`}
                      value={form.supplier_name}
                      onChange={(e) => setForm({ ...form, supplier_name: e.target.value })}
                    />
                  </label>

                  <label className="form-field form-field-wide">
                    <span>
                      Customer Name
                      {uncertainSet.has("customer_name") && (
                        <em className="uncertain-tag">uncertain</em>
                      )}
                    </span>
                    <input
                      type="text"
                      className={`input ${uncertainSet.has("customer_name") ? "input-uncertain" : ""}`}
                      value={form.customer_name}
                      onChange={(e) => setForm({ ...form, customer_name: e.target.value })}
                      placeholder="Optional on receipts"
                    />
                  </label>
                </div>

                <div className="money-grid">
                  {(
                    [
                      ["subtotal", "Subtotal"],
                      ["tax", "Tax"],
                      ["discount", "Discount"],
                      ["shipping", "Shipping"],
                      ["total", "Total"],
                    ] as const
                  ).map(([key, label]) => (
                    <label key={key} className="form-field">
                      <span>
                        {label}
                        {uncertainSet.has(key) && <em className="uncertain-tag">uncertain</em>}
                      </span>
                      <input
                        type="text"
                        inputMode="decimal"
                        className={`input num ${key === "total" ? "input-total" : ""} ${
                          uncertainSet.has(key) ? "input-uncertain" : ""
                        }`}
                        value={form[key]}
                        onChange={(e) => setForm({ ...form, [key]: e.target.value })}
                        placeholder="null"
                      />
                    </label>
                  ))}
                </div>

                <div className="line-items-section">
                  <div className="subpanel-header">
                    <h3>Line Items ({form.line_items.length})</h3>
                    <button
                      type="button"
                      className="btn btn-secondary btn-xs"
                      onClick={() =>
                        setForm({
                          ...form,
                          line_items: [
                            ...form.line_items,
                            { description: "", quantity: "", unit_price: "", amount: "" },
                          ],
                        })
                      }
                    >
                      + Add Line Item
                    </button>
                  </div>

                  {form.line_items.length === 0 ? (
                    <div className="state-box compact">No line items extracted.</div>
                  ) : (
                    <div className="table-wrap">
                      <table className="line-items-table">
                        <thead>
                          <tr>
                            <th>Description</th>
                            <th style={{ width: "86px" }}>Qty</th>
                            <th style={{ width: "110px" }}>Unit Price</th>
                            <th style={{ width: "110px" }}>Amount</th>
                            <th style={{ width: "36px" }} />
                          </tr>
                        </thead>
                        <tbody>
                          {form.line_items.map((item, idx) => (
                            <tr key={idx}>
                              <td>
                                <input
                                  type="text"
                                  className="input input-sm"
                                  value={item.description}
                                  onChange={(e) => {
                                    const next = [...form.line_items];
                                    next[idx] = { ...next[idx], description: e.target.value };
                                    setForm({ ...form, line_items: next });
                                  }}
                                  placeholder="Item description"
                                />
                              </td>
                              <td>
                                <input
                                  type="text"
                                  inputMode="decimal"
                                  className="input input-sm num"
                                  value={item.quantity}
                                  onChange={(e) => {
                                    const next = [...form.line_items];
                                    next[idx] = { ...next[idx], quantity: e.target.value };
                                    setForm({ ...form, line_items: next });
                                  }}
                                />
                              </td>
                              <td>
                                <input
                                  type="text"
                                  inputMode="decimal"
                                  className="input input-sm num"
                                  value={item.unit_price}
                                  onChange={(e) => {
                                    const next = [...form.line_items];
                                    next[idx] = { ...next[idx], unit_price: e.target.value };
                                    setForm({ ...form, line_items: next });
                                  }}
                                />
                              </td>
                              <td>
                                <input
                                  type="text"
                                  inputMode="decimal"
                                  className="input input-sm num"
                                  value={item.amount}
                                  onChange={(e) => {
                                    const next = [...form.line_items];
                                    next[idx] = { ...next[idx], amount: e.target.value };
                                    setForm({ ...form, line_items: next });
                                  }}
                                />
                              </td>
                              <td>
                                <button
                                  type="button"
                                  className="icon-remove"
                                  aria-label={`Remove line item ${idx + 1}`}
                                  onClick={() =>
                                    setForm({
                                      ...form,
                                      line_items: form.line_items.filter((_, i) => i !== idx),
                                    })
                                  }
                                >
                                  ×
                                </button>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>

                <label className="form-field">
                  <span>Revision Note (stored in audit history)</span>
                  <input
                    type="text"
                    className="input"
                    value={form.note}
                    onChange={(e) => setForm({ ...form, note: e.target.value })}
                    placeholder="e.g. Verified tax amount against scanned PDF page 2"
                  />
                </label>

                <div className="form-footer">
                  <span className="muted">
                    {isDirty ? "Unsaved changes" : "No unsaved changes"} · Saved total:{" "}
                    <strong className="num">
                      {formatMoneyDisplay(record.total, record.currency)}
                    </strong>
                  </span>
                  <div className="form-footer-actions">
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      disabled={!isDirty || saving}
                      onClick={() => {
                        setForm(recordToForm(record));
                        setSaveError(null);
                      }}
                    >
                      Reset
                    </button>
                    <button
                      type="submit"
                      className="btn btn-primary"
                      disabled={(!isDirty && !form.note.trim()) || saving}
                    >
                      {saving ? "Saving & Re-validating…" : "Save & Re-validate"}
                    </button>
                  </div>
                </div>
              </form>
            </div>
          )}

          {rightTab === "issues" && (
            <div className="editor-content">
              <div className="subpanel">
                <h3>Validation Issues ({record.validation_issues.length})</h3>
                {record.validation_issues.length === 0 ? (
                  <div className="state-box compact">
                    No validation errors or warnings on this record.
                  </div>
                ) : (
                  <ul className="issue-list">
                    {record.validation_issues.map((issue, idx) => (
                      <li key={`${issue.code}-${idx}`} className="issue-item">
                        <div className="issue-head">
                          <span className={`pill pill-${statusTone(issue.severity)}`}>
                            {issue.severity}
                          </span>
                          <code className="issue-code">{issue.code}</code>
                          {issue.field && (
                            <span className="muted">field: {humanizeLabel(issue.field)}</span>
                          )}
                        </div>
                        <p className="issue-msg">{issue.message}</p>
                        {(issue.expected_value || issue.actual_value) && (
                          <div className="issue-compare num">
                            {issue.expected_value && (
                              <span>
                                Expected: <strong>{issue.expected_value}</strong>
                              </span>
                            )}
                            {issue.actual_value && (
                              <span>
                                Actual: <strong>{issue.actual_value}</strong>
                              </span>
                            )}
                          </div>
                        )}
                        {issue.related_record_id && (
                          <button
                            type="button"
                            className="link-button"
                            onClick={() => onOpenRecord(issue.related_record_id!)}
                          >
                            Open related record →
                          </button>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <div className="subpanel">
                <h3>Cross-Check Comparisons ({record.cross_checks.length})</h3>
                {record.cross_checks.length === 0 ? (
                  <div className="state-box compact">
                    No PDF-to-PDF or PDF-to-Excel cross-check matches found for this record.
                  </div>
                ) : (
                  <div className="crosscheck-list">
                    {record.cross_checks.map((cc) => {
                      const diffEntries = Object.entries(cc.diff || {});
                      return (
                        <div key={cc.id} className="crosscheck-card">
                          <div className="crosscheck-head">
                            <div className="crosscheck-badges">
                              <span className={`pill pill-${statusTone(cc.outcome)}`}>
                                {humanizeLabel(cc.outcome)}
                              </span>
                              <span className="pill pill-neutral">
                                {humanizeLabel(cc.check_kind)}
                              </span>
                              <span className="muted">
                                {humanizeLabel(cc.match_tier)} · confidence {cc.match_confidence}
                              </span>
                            </div>
                            <button
                              type="button"
                              className="link-button"
                              onClick={() => onOpenRecord(cc.counterpart_record_id)}
                            >
                              {cc.counterpart_label || "Open counterpart"} →
                            </button>
                          </div>
                          {diffEntries.length === 0 ? (
                            <p className="muted" style={{ margin: "6px 0 0" }}>
                              All compared fields match between documents.
                            </p>
                          ) : (
                            <table className="diff-table num">
                              <thead>
                                <tr>
                                  <th>Field</th>
                                  <th>Source</th>
                                  <th>Target</th>
                                  <th>Delta</th>
                                </tr>
                              </thead>
                              <tbody>
                                {diffEntries.map(([field, d]) => (
                                  <tr key={field}>
                                    <td>{humanizeLabel(field)}</td>
                                    <td>{formatDiffValue(d?.source)}</td>
                                    <td>{formatDiffValue(d?.target)}</td>
                                    <td>{d?.delta !== undefined ? formatDiffValue(d.delta) : "—"}</td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>
          )}

          {rightTab === "history" && (
            <div className="editor-content">
              <div className="subpanel">
                <h3>Manual Revisions ({record.revisions.length})</h3>
                {record.revisions.length === 0 ? (
                  <div className="state-box compact">No manual edits recorded yet.</div>
                ) : (
                  <ul className="timeline-list">
                    {record.revisions.map((rev) => (
                      <li key={rev.id} className="timeline-item">
                        <div className="timeline-head">
                          <strong>Revision #{rev.id}</strong>
                          <span className="muted num">{formatDateTime(rev.created_at)}</span>
                        </div>
                        {rev.note && <p className="revision-note">“{rev.note}”</p>}
                        <div className="revision-diffs">
                          {Object.entries(rev.changed_fields).map(([field, diff]) => (
                            <div key={field} className="revision-diff-row">
                              <span className="revision-field">{humanizeLabel(field)}</span>
                              <span className="revision-old num">{formatDiffValue(diff?.old)}</span>
                              <span aria-hidden="true">→</span>
                              <span className="revision-new num">{formatDiffValue(diff?.new)}</span>
                            </div>
                          ))}
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <div className="subpanel">
                <h3>Processing Events ({record.events.length})</h3>
                {record.events.length === 0 ? (
                  <div className="state-box compact">No processing events recorded.</div>
                ) : (
                  <ul className="timeline-list">
                    {record.events.map((ev) => (
                      <li key={ev.id} className="timeline-item">
                        <div className="timeline-head">
                          <div className="timeline-badges">
                            <span className={`pill pill-${statusTone(ev.level)}`}>{ev.level}</span>
                            <code>{ev.event_type}</code>
                            {ev.stage && <span className="muted">{humanizeLabel(ev.stage)}</span>}
                          </div>
                          <span className="muted num">{formatDateTime(ev.created_at)}</span>
                        </div>
                        <p className="issue-msg">{ev.message}</p>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
