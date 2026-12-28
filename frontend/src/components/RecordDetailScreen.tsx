import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ApiError,
  downloadDocumentFile,
  fetchDocumentPreview,
  getRecord,
  patchRecord,
} from "../api";
import type {
  CrossCheck,
  ExtractedRecord,
  LineItemPatchInput,
  RecordPatchPayload,
  ValidationIssue,
} from "../types";
import {
  formatDateTime,
  formatDecimalWithCommas,
  formatMoneyDisplay,
  formatSignedMoney,
  humanizeCheckKind,
  humanizeLabel,
  negateDecimalString,
  subtractDecimalStrings,
  summarizeIssue,
} from "../utils/format";
import {
  IconAlertTriangle,
  IconArrowLeft,
  IconArrowRight,
  IconCheckCircle,
  IconDownload,
  IconPlus,
  IconX,
  IconXCircle,
} from "./Icons";
import { AuthRequiredPanel, DetailSkeleton, ErrorPanel } from "./StatePanels";
import { StatusBadge } from "./StatusBadge";

interface RecordDetailScreenProps {
  recordId: string;
  apiKey: string;
  onBack: () => void;
  onOpenRecord: (recordId: string) => void;
  onUnauthorized: () => void;
  onOpenApiKey: () => void;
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

function isNonZeroDecimal(raw: string | null | undefined): boolean {
  if (!raw) return false;
  const cleaned = raw.trim().replace(/,/g, "");
  if (!cleaned) return false;
  return !/^[+-]?0+(?:\.0+)?$/.test(cleaned);
}

function formatDiffValue(val: unknown, isMoneyField: boolean): string {
  if (val === null || val === undefined || val === "") return "—";
  if (typeof val === "string") {
    return isMoneyField ? formatDecimalWithCommas(val) : val;
  }
  try {
    return JSON.stringify(val);
  } catch {
    return String(val);
  }
}

const MONEY_DIFF_FIELDS = new Set(["total", "subtotal", "tax", "discount", "shipping"]);

function orientCrossCheckDiff(
  record: ExtractedRecord,
  cc: CrossCheck,
): Array<{
  field: string;
  isMoney: boolean;
  thisValue: string;
  counterpartValue: string;
  delta: string | null;
}> {
  // Backend crosscheck orientation:
  // - pdf_to_excel: source is always pdf/image, target is always spreadsheet.
  // - pdf_to_pdf: source is the record with the smaller UUID, target is the larger UUID.
  const thisIsSource =
    cc.check_kind === "pdf_to_excel"
      ? record.source_kind !== "spreadsheet"
      : record.id.toLowerCase() < cc.counterpart_record_id.toLowerCase();

  return Object.entries(cc.diff || {}).map(([field, entry]) => {
    const isMoney = MONEY_DIFF_FIELDS.has(field);
    const rawThis = thisIsSource ? entry?.source : entry?.target;
    const rawOther = thisIsSource ? entry?.target : entry?.source;
    const rawDelta =
      typeof entry?.delta === "string"
        ? thisIsSource
          ? entry.delta
          : negateDecimalString(entry.delta)
        : null;

    return {
      field,
      isMoney,
      thisValue: formatDiffValue(rawThis, isMoney),
      counterpartValue: formatDiffValue(rawOther, isMoney),
      delta: rawDelta ? formatSignedMoney(rawDelta) : null,
    };
  });
}

function renderHighlightedText(
  rawText: string,
  evidence: Record<string, string>,
  focusedField: string | null,
) {
  const entries = Object.entries(evidence)
    .map(([field, val]) => ({ field, snippet: val.trim() }))
    .filter((e) => e.snippet.length >= 3)
    .sort((a, b) => b.snippet.length - a.snippet.length);

  if (!rawText) {
    return <span className="muted">No extracted text stored for this segment.</span>;
  }
  if (entries.length === 0) {
    return rawText;
  }

  const lower = rawText.toLowerCase();
  const spans: Array<{ start: number; end: number; focused: boolean }> = [];
  for (const { field, snippet } of entries) {
    const needle = snippet.toLowerCase();
    let idx = lower.indexOf(needle);
    while (idx !== -1) {
      const end = idx + needle.length;
      const overlaps = spans.some((s) => !(end <= s.start || idx >= s.end));
      if (!overlaps) {
        spans.push({ start: idx, end, focused: focusedField === field });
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
      <mark
        key={`m-${i}`}
        className={`evidence-mark ${span.focused ? "evidence-mark-focused" : ""}`}
      >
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

function ArithmeticProofCard({
  record,
  totalIssue,
  lineSumIssue,
  lineItemIssues,
}: {
  record: ExtractedRecord;
  totalIssue?: ValidationIssue;
  lineSumIssue?: ValidationIssue;
  lineItemIssues: ValidationIssue[];
}) {
  const hasMathProblem = Boolean(totalIssue || lineSumIssue || lineItemIssues.length > 0);
  const canShowVerifiedTotal =
    !hasMathProblem && record.subtotal !== null && record.total !== null;

  if (!hasMathProblem && !canShowVerifiedTotal) {
    return null;
  }

  const currency = record.currency;
  const totalDelta = totalIssue
    ? subtractDecimalStrings(totalIssue.actual_value, totalIssue.expected_value)
    : null;
  const lineSumDelta = lineSumIssue
    ? subtractDecimalStrings(lineSumIssue.actual_value, lineSumIssue.expected_value)
    : null;

  return (
    <div className={`proof-card ${hasMathProblem ? "proof-card-danger" : "proof-card-success"}`}>
      <div className="proof-card-header">
        <div className="proof-card-title">
          {hasMathProblem ? (
            <IconXCircle size={16} className="tone-icon-danger" />
          ) : (
            <IconCheckCircle size={16} className="tone-icon-success" />
          )}
          <h3>{hasMathProblem ? "Arithmetic Mismatch Proof" : "Arithmetic Proof Verified"}</h3>
        </div>
        <StatusBadge
          status={hasMathProblem ? "error" : "valid"}
          label={hasMathProblem ? "Math mismatch" : "Balanced"}
          compact
        />
      </div>

      {(totalIssue || canShowVerifiedTotal) && (
        <div className="ledger-proof">
          <div className="ledger-proof-label">
            Total equation: subtotal + tax
            {isNonZeroDecimal(record.shipping) ? " + shipping" : ""}
            {isNonZeroDecimal(record.discount) ? " − discount" : ""} = expected vs. printed
          </div>
          <table className="ledger-table">
            <tbody>
              <tr>
                <td>Subtotal</td>
                <td className="num align-right">
                  {formatDecimalWithCommas(record.subtotal)}
                </td>
              </tr>
              <tr>
                <td>+ Tax</td>
                <td className="num align-right">
                  {formatDecimalWithCommas(record.tax ?? "0.00")}
                </td>
              </tr>
              {isNonZeroDecimal(record.shipping) && (
                <tr>
                  <td>+ Shipping</td>
                  <td className="num align-right">
                    {formatDecimalWithCommas(record.shipping)}
                  </td>
                </tr>
              )}
              {isNonZeroDecimal(record.discount) && (
                <tr>
                  <td>− Discount</td>
                  <td className="num align-right">
                    {formatDecimalWithCommas(record.discount)}
                  </td>
                </tr>
              )}
              <tr className="ledger-row-expected">
                <td>
                  <strong>= Expected total</strong>
                </td>
                <td className="num align-right">
                  <strong>
                    {formatMoneyDisplay(
                      totalIssue?.expected_value ?? record.total,
                      currency,
                    )}
                  </strong>
                </td>
              </tr>
              <tr className={totalIssue ? "ledger-row-mismatch" : "ledger-row-matched"}>
                <td>
                  <strong>Printed total on document</strong>
                </td>
                <td className="num align-right">
                  <strong>
                    {formatMoneyDisplay(
                      totalIssue?.actual_value ?? record.total,
                      currency,
                    )}
                  </strong>
                </td>
              </tr>
              {totalIssue && totalDelta && (
                <tr className="ledger-row-delta">
                  <td>Difference (printed − expected)</td>
                  <td className="num align-right">
                    <strong>{formatSignedMoney(totalDelta, currency)}</strong>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}

      {lineSumIssue && (
        <div className="ledger-proof ledger-proof-secondary">
          <div className="ledger-proof-label">
            Line items sum ({record.line_items.length} items) vs. printed subtotal
          </div>
          <table className="ledger-table">
            <tbody>
              <tr>
                <td>Sum of line item amounts</td>
                <td className="num align-right">
                  {formatMoneyDisplay(lineSumIssue.expected_value, currency)}
                </td>
              </tr>
              <tr className="ledger-row-mismatch">
                <td>
                  <strong>Printed subtotal</strong>
                </td>
                <td className="num align-right">
                  <strong>{formatMoneyDisplay(lineSumIssue.actual_value, currency)}</strong>
                </td>
              </tr>
              {lineSumDelta && (
                <tr className="ledger-row-delta">
                  <td>Difference</td>
                  <td className="num align-right">
                    <strong>{formatSignedMoney(lineSumDelta, currency)}</strong>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}

      {lineItemIssues.length > 0 && (
        <div className="ledger-proof ledger-proof-secondary">
          <div className="ledger-proof-label">Line item calculation mismatches</div>
          <ul className="math-line-list">
            {lineItemIssues.map((issue, i) => {
              const delta = subtractDecimalStrings(issue.actual_value, issue.expected_value);
              return (
                <li key={`${issue.field}-${i}`} className="math-line-item">
                  <span>{issue.message}</span>
                  {delta && (
                    <strong className="num math-line-delta">
                      {formatSignedMoney(delta, currency)}
                    </strong>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}

function CrossCheckComparisonList({
  record,
  onOpenRecord,
}: {
  record: ExtractedRecord;
  onOpenRecord: (recordId: string) => void;
}) {
  if (record.cross_checks.length === 0) return null;

  return (
    <div className="crosscheck-stack">
      {record.cross_checks.map((cc) => {
        const rows = orientCrossCheckDiff(record, cc);
        const isDiscrepancy = cc.outcome === "discrepancy";
        const isDuplicate = cc.outcome === "duplicate";
        const cardTone = isDiscrepancy ? "danger" : isDuplicate ? "warning" : "success";

        return (
          <div key={cc.id} className={`proof-card proof-card-${cardTone}`}>
            <div className="proof-card-header">
              <div className="proof-card-title-group">
                <StatusBadge status={cc.outcome} compact />
                <span className="cc-kind-label">{humanizeCheckKind(cc.check_kind)}</span>
                <span className="muted cc-tier-meta num">
                  {humanizeLabel(cc.match_tier)} · {cc.match_confidence}
                </span>
              </div>
              <button
                type="button"
                className="link-button"
                onClick={() => onOpenRecord(cc.counterpart_record_id)}
              >
                <span>{cc.counterpart_label || "Inspect counterpart"}</span>
                <IconArrowRight size={13} />
              </button>
            </div>

            {rows.length === 0 ? (
              <p className="cc-match-note">
                {isDuplicate
                  ? "Exact duplicate match: all compared fields match the counterpart document."
                  : "All compared fields match between this record and the counterpart."}
              </p>
            ) : (
              <div className="table-wrap">
                <table className="side-by-side-table">
                  <thead>
                    <tr>
                      <th>Field</th>
                      <th className="align-right">
                        This record
                        <span className="th-sub">{record.source_kind}</span>
                      </th>
                      <th className="align-right">
                        Counterpart
                        <span className="th-sub">
                          {cc.counterpart_label || "Matched record"}
                        </span>
                      </th>
                      <th className="align-right">Difference</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((row) => (
                      <tr key={row.field}>
                        <td className="field-name-cell">{humanizeLabel(row.field)}</td>
                        <td className={`align-right ${row.isMoney ? "num" : ""}`}>
                          <strong>{row.thisValue}</strong>
                        </td>
                        <td className={`align-right ${row.isMoney ? "num" : ""}`}>
                          {row.counterpartValue}
                        </td>
                        <td className="align-right num diff-delta-cell">
                          {row.delta ? (
                            <span className="delta-tag">{row.delta}</span>
                          ) : (
                            <span className="muted">Differs</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

export function RecordDetailScreen({
  recordId,
  apiKey,
  onBack,
  onOpenRecord,
  onUnauthorized,
  onOpenApiKey,
}: RecordDetailScreenProps) {
  const [record, setRecord] = useState<ExtractedRecord | null>(null);
  const [form, setForm] = useState<EditableFormState | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<{ message: string; code?: string } | null>(null);
  const [unauthorized, setUnauthorized] = useState(false);

  const [rightTab, setRightTab] = useState<"edit" | "issues" | "history">("edit");
  const [previewMode, setPreviewMode] = useState<"visual" | "text">("visual");
  const [focusedEvidenceField, setFocusedEvidenceField] = useState<string | null>(null);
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
    setUnauthorized(false);
    setSaveError(null);
    setSaveMessage(null);
    setFocusedEvidenceField(null);
    try {
      const rec = await getRecord(recordId, apiKey);
      setRecord(rec);
      setForm(recordToForm(rec));
      setPreviewMode(rec.source_kind === "spreadsheet" ? "text" : "visual");
      setPreviewPage(rec.page_start ?? 1);
      setPreviewTotalPages(rec.page_end ?? rec.page_start ?? 1);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setUnauthorized(true);
        onUnauthorized();
      } else if (err instanceof ApiError) {
        setLoadError({ message: err.message, code: err.code });
      } else {
        setLoadError({
          message: err instanceof Error ? err.message : "Failed to load record.",
        });
      }
    } finally {
      setLoading(false);
    }
  }, [recordId, apiKey, onUnauthorized]);

  useEffect(() => {
    void loadRecord();
  }, [loadRecord]);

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
        if (err instanceof ApiError && err.status === 401) {
          setUnauthorized(true);
          onUnauthorized();
          return;
        }
        const msg =
          err instanceof ApiError
            ? err.message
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
  }, [record?.source_file_id, record?.source_kind, previewMode, previewPage, apiKey, onUnauthorized]);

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
    return JSON.stringify(recordToForm(record)) !== JSON.stringify(form);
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
          ? "Saved and re-validated. Remaining issues are highlighted above."
          : "Saved and re-validated. All validation checks now pass.",
      );
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setUnauthorized(true);
        onUnauthorized();
        return;
      }
      const msg =
        err instanceof ApiError
          ? err.message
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
      if (err instanceof ApiError && err.status === 401) {
        setUnauthorized(true);
        onUnauthorized();
        return;
      }
      setSaveError(err instanceof Error ? err.message : "Download failed.");
    } finally {
      setDownloading(false);
    }
  };

  const jumpToEvidence = (field: string) => {
    setFocusedEvidenceField(field);
    setPreviewMode("text");
  };

  if (unauthorized) {
    return (
      <div className="page-stack">
        <div className="breadcrumb-row">
          <button type="button" className="btn btn-secondary btn-sm" onClick={onBack}>
            <IconArrowLeft size={14} />
            <span>Back to Review Queue</span>
          </button>
        </div>
        <AuthRequiredPanel reason="unauthorized" onOpenApiKey={onOpenApiKey} />
      </div>
    );
  }

  if (loading) {
    return (
      <div className="page-stack">
        <div className="breadcrumb-row">
          <button type="button" className="btn btn-secondary btn-sm" onClick={onBack}>
            <IconArrowLeft size={14} />
            <span>Back</span>
          </button>
        </div>
        <DetailSkeleton />
      </div>
    );
  }

  if (loadError || !record || !form) {
    return (
      <div className="page-stack">
        <div className="breadcrumb-row">
          <button type="button" className="btn btn-secondary btn-sm" onClick={onBack}>
            <IconArrowLeft size={14} />
            <span>Back</span>
          </button>
        </div>
        <ErrorPanel
          title="Could not load record"
          message={loadError?.message || "Record could not be loaded."}
          code={loadError?.code}
          onRetry={() => void loadRecord()}
        />
      </div>
    );
  }

  const canVisualPreview = record.source_kind !== "spreadsheet";
  const locationText = record.sheet_name
    ? `Sheet “${record.sheet_name}”${record.row_number ? `, row ${record.row_number}` : ""}`
    : record.page_start
      ? record.page_end && record.page_end !== record.page_start
        ? `Pages ${record.page_start}–${record.page_end}`
        : `Page ${record.page_start}`
      : `Segment #${record.segment_index + 1}`;

  const evidenceEntries = Object.entries(record.evidence).filter(([, v]) => Boolean(v?.trim()));

  const totalMathIssue = record.validation_issues.find((i) => i.code === "TOTAL_MATH_MISMATCH");
  const lineSumIssue = record.validation_issues.find((i) => i.code === "LINE_SUM_MISMATCH");
  const lineItemMathIssues = record.validation_issues.filter(
    (i) => i.code === "LINE_ITEM_MATH_MISMATCH",
  );
  const mathCodes = new Set(["TOTAL_MATH_MISMATCH", "LINE_SUM_MISMATCH", "LINE_ITEM_MATH_MISMATCH"]);
  const otherIssues = record.validation_issues.filter(
    (i) => !mathCodes.has(i.code) && i.code !== "CROSSCHECK_MISMATCH",
  );

  const errorIssues = record.validation_issues.filter((i) => i.severity === "error");
  const warningIssues = record.validation_issues.filter((i) => i.severity !== "error");
  const discrepancyCount = record.cross_checks.filter((c) => c.outcome === "discrepancy").length;
  const duplicateCount = record.cross_checks.filter((c) => c.outcome === "duplicate").length;

  const verdictTone: "success" | "warning" | "danger" =
    record.extraction_status === "failed" || errorIssues.length > 0 || discrepancyCount > 0
      ? "danger"
      : record.needs_review || warningIssues.length > 0 || duplicateCount > 0
        ? "warning"
        : "success";

  const verdictTitle =
    record.extraction_status === "failed"
      ? "Extraction failed — manual entry or reprocessing required"
      : verdictTone === "danger"
        ? "Needs review — verification issues found"
        : verdictTone === "warning"
          ? "Review recommended — warnings flagged"
          : record.is_manually_corrected
            ? "Verified — corrected and all checks pass"
            : "Verified — all checks passed";

  const verdictReasons: string[] = [];
  if (errorIssues.length > 0) {
    verdictReasons.push(`${errorIssues.length} error${errorIssues.length === 1 ? "" : "s"}`);
  }
  if (discrepancyCount > 0) {
    verdictReasons.push(
      `${discrepancyCount} cross-check discrepanc${discrepancyCount === 1 ? "y" : "ies"}`,
    );
  }
  if (duplicateCount > 0) {
    verdictReasons.push(`${duplicateCount} duplicate match${duplicateCount === 1 ? "" : "es"}`);
  }
  if (warningIssues.length > 0) {
    verdictReasons.push(`${warningIssues.length} warning${warningIssues.length === 1 ? "" : "s"}`);
  }
  if (record.uncertain_fields.length > 0) {
    verdictReasons.push(
      `${record.uncertain_fields.length} uncertain field${record.uncertain_fields.length === 1 ? "" : "s"}`,
    );
  }

  const renderEvidenceChip = (fieldKey: string) => {
    const snippet = record.evidence[fieldKey];
    if (!snippet) return null;
    return (
      <button
        type="button"
        className="evidence-trace-btn"
        title={`Source quote: ${snippet}`}
        onClick={() => jumpToEvidence(fieldKey)}
      >
        Source: “{snippet.length > 34 ? `${snippet.slice(0, 34)}…` : snippet}”
      </button>
    );
  };

  return (
    <div className="page-stack">
      {/* Top navigation breadcrumb + title */}
      <header className="detail-header">
        <div className="detail-header-left">
          <button type="button" className="btn btn-secondary btn-sm" onClick={onBack}>
            <IconArrowLeft size={14} />
            <span>Back</span>
          </button>
          <div className="detail-identity">
            <div className="detail-identity-row">
              <h1>{record.supplier_name || record.original_filename}</h1>
              <span className="tag-neutral">{humanizeLabel(record.document_type)}</span>
              {record.is_manually_corrected && (
                <span className="tag-info">Manually corrected</span>
              )}
            </div>
            <p className="detail-meta">
              <span>{record.original_filename}</span>
              <span aria-hidden="true">·</span>
              <span>{locationText}</span>
              <span aria-hidden="true">·</span>
              <span>via {humanizeLabel(record.extraction_mode)}</span>
            </p>
          </div>
        </div>

        <div className="detail-header-actions">
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={downloading}
            onClick={() => void handleDownload()}
          >
            <IconDownload size={14} />
            <span>{downloading ? "Downloading…" : "Download source"}</span>
          </button>
        </div>
      </header>

      {/* Top Verdict Banner */}
      <section className={`verdict-banner verdict-${verdictTone}`} aria-label="Verification verdict">
        <div className="verdict-main">
          <div className="verdict-icon" aria-hidden="true">
            {verdictTone === "success" ? (
              <IconCheckCircle size={20} />
            ) : verdictTone === "warning" ? (
              <IconAlertTriangle size={20} />
            ) : (
              <IconXCircle size={20} />
            )}
          </div>
          <div className="verdict-copy">
            <div className="verdict-title-row">
              <h2>{verdictTitle}</h2>
              {verdictReasons.length > 0 && (
                <span className="verdict-counts">{verdictReasons.join(" · ")}</span>
              )}
            </div>
            {record.validation_issues.length > 0 ? (
              <ul className="verdict-highlights">
                {record.validation_issues.slice(0, 3).map((issue, idx) => (
                  <li key={`${issue.code}-${idx}`}>{summarizeIssue(issue)}</li>
                ))}
                {record.validation_issues.length > 3 && (
                  <li className="muted">
                    +{record.validation_issues.length - 3} more — see Issues tab
                  </li>
                )}
              </ul>
            ) : (
              <p className="verdict-sub">
                {record.cross_checks.some((c) => c.outcome === "matched")
                  ? "Required fields, arithmetic totals, and cross-document checks are all verified."
                  : "Required fields and arithmetic totals verified against the source document."}
              </p>
            )}
          </div>
        </div>

        <div className="verdict-figures">
          <div className="verdict-figure">
            <span className="verdict-figure-label">Invoice #</span>
            <span className="verdict-figure-value num">
              {record.invoice_number || "—"}
            </span>
          </div>
          <div className="verdict-figure">
            <span className="verdict-figure-label">Date</span>
            <span className="verdict-figure-value num">
              {record.invoice_date || record.invoice_date_raw || "—"}
            </span>
          </div>
          <div className="verdict-figure verdict-figure-total">
            <span className="verdict-figure-label">Printed total</span>
            <span className="verdict-figure-value verdict-total-num num">
              {formatMoneyDisplay(record.total, record.currency)}
            </span>
          </div>
        </div>
      </section>

      {/* Split Proof Workspace: Source Preview beside Fields */}
      <div className="proof-workspace">
        {/* LEFT PANE: Sticky Source Preview & Text Evidence */}
        <section className="panel preview-pane" aria-label="Source document">
          <div className="pane-toolbar">
            <div className="segmented" role="tablist" aria-label="Source view">
              {canVisualPreview && (
                <button
                  type="button"
                  role="tab"
                  aria-selected={previewMode === "visual"}
                  className={previewMode === "visual" ? "active" : ""}
                  onClick={() => setPreviewMode("visual")}
                >
                  Source preview
                </button>
              )}
              <button
                type="button"
                role="tab"
                aria-selected={previewMode === "text"}
                className={previewMode === "text" ? "active" : ""}
                onClick={() => setPreviewMode("text")}
              >
                Text &amp; evidence
                {evidenceEntries.length > 0 && (
                  <span className="segmented-count num">{evidenceEntries.length}</span>
                )}
              </button>
            </div>

            {canVisualPreview && previewMode === "visual" && (
              <div className="preview-controls">
                <div className="control-group">
                  <button
                    type="button"
                    className="btn btn-ghost btn-xs"
                    disabled={previewPage <= 1 || previewLoading}
                    onClick={() => setPreviewPage((p) => Math.max(1, p - 1))}
                  >
                    Prev
                  </button>
                  <span className="page-counter num">
                    p. {previewPage}/{previewTotalPages}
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

                <div className="control-group" role="group" aria-label="Preview zoom">
                  {([100, 125, 150] as const).map((z) => (
                    <button
                      key={z}
                      type="button"
                      className={`btn btn-ghost btn-xs num ${zoomPct === z ? "active" : ""}`}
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
            <div className="preview-stage">
              {previewLoading && (
                <div className="preview-skeleton" aria-busy="true">
                  <div className="skeleton-preview-block" />
                  <span className="muted">Rendering page {previewPage}…</span>
                </div>
              )}
              {!previewLoading && previewError && (
                <div className="preview-error-wrap">
                  <ErrorPanel title="Preview unavailable" message={previewError} />
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={() => setPreviewMode("text")}
                  >
                    Switch to Text &amp; evidence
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
            <div className="text-evidence-stage">
              {record.source_kind === "spreadsheet" && (
                <div className="source-meta-strip">
                  <strong>Spreadsheet row:</strong> {record.original_filename} · {locationText}
                </div>
              )}

              {evidenceEntries.length > 0 && (
                <div className="evidence-box">
                  <div className="evidence-box-header">
                    <h3>Traced evidence snippets</h3>
                    <span className="muted">Click a field to highlight in text</span>
                  </div>
                  <div className="evidence-grid">
                    {evidenceEntries.map(([field, snippet]) => (
                      <button
                        key={field}
                        type="button"
                        className={`evidence-chip-row ${focusedEvidenceField === field ? "active" : ""}`}
                        onClick={() =>
                          setFocusedEvidenceField((cur) => (cur === field ? null : field))
                        }
                      >
                        <span className="evidence-field-name">{humanizeLabel(field)}</span>
                        <span className="evidence-snippet-text mono">{snippet}</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}

              <div className="raw-text-block">
                <h3>Extracted source text</h3>
                <pre className="raw-text-pre mono">
                  {renderHighlightedText(record.raw_text, record.evidence, focusedEvidenceField)}
                </pre>
              </div>
            </div>
          )}
        </section>

        {/* RIGHT PANE: Proof Cards + Editable Fields / Issues / History */}
        <section className="panel inspector-pane" aria-label="Extracted fields and verification">
          <div className="pane-toolbar">
            <div className="segmented" role="tablist" aria-label="Inspector sections">
              <button
                type="button"
                role="tab"
                aria-selected={rightTab === "edit"}
                className={rightTab === "edit" ? "active" : ""}
                onClick={() => setRightTab("edit")}
              >
                Verify &amp; edit
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={rightTab === "issues"}
                className={rightTab === "issues" ? "active" : ""}
                onClick={() => setRightTab("issues")}
              >
                Issues &amp; cross-checks
                {(record.validation_issues.length > 0 || record.cross_checks.length > 0) && (
                  <span className="segmented-count num">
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
                Audit trail
                {record.revisions.length > 0 && (
                  <span className="segmented-count num">{record.revisions.length}</span>
                )}
              </button>
            </div>
          </div>

          {saveError && (
            <div className="inline-notice inline-notice-danger" role="alert">
              <IconXCircle size={15} />
              <span>{saveError}</span>
            </div>
          )}
          {saveMessage && (
            <div className="inline-notice inline-notice-success" role="status">
              <IconCheckCircle size={15} />
              <span>{saveMessage}</span>
            </div>
          )}

          {rightTab === "edit" && (
            <div className="inspector-body">
              {/* 1. Arithmetic proof (mismatch equation or verified ledger balance) */}
              <ArithmeticProofCard
                record={record}
                totalIssue={totalMathIssue}
                lineSumIssue={lineSumIssue}
                lineItemIssues={lineItemMathIssues}
              />

              {/* 2. Side-by-side cross-check differences */}
              <CrossCheckComparisonList record={record} onOpenRecord={onOpenRecord} />

              {/* 3. Other validation findings (missing fields, duplicates, OCR, dates) */}
              {otherIssues.length > 0 && (
                <div className="proof-card proof-card-warning">
                  <div className="proof-card-header">
                    <div className="proof-card-title">
                      <IconAlertTriangle size={16} className="tone-icon-warning" />
                      <h3>Other Validation Findings ({otherIssues.length})</h3>
                    </div>
                  </div>
                  <ul className="findings-list">
                    {otherIssues.map((issue, idx) => (
                      <li key={`${issue.code}-${idx}`} className="finding-row">
                        <div className="finding-top">
                          <StatusBadge status={issue.severity} compact />
                          <span className="finding-title">{summarizeIssue(issue)}</span>
                          <code className="code-tag">{issue.code}</code>
                        </div>
                        <p className="finding-detail">{issue.message}</p>
                        {issue.related_record_id && (
                          <button
                            type="button"
                            className="link-button"
                            onClick={() => onOpenRecord(issue.related_record_id!)}
                          >
                            <span>Inspect related record</span>
                            <IconArrowRight size={13} />
                          </button>
                        )}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {/* 4. Structured Fields & Line Items Editor */}
              <form onSubmit={handleSave} className="edit-form">
                <div className="form-section">
                  <h3 className="form-section-title">Header details</h3>
                  <div className="form-grid">
                    <label className="form-field">
                      <span className="form-label-row">Document type</span>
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
                      <span className="form-label-row">
                        <span>Invoice number</span>
                        {uncertainSet.has("invoice_number") && (
                          <span className="uncertain-pill">Uncertain</span>
                        )}
                      </span>
                      <input
                        type="text"
                        className={`input num ${uncertainSet.has("invoice_number") ? "input-uncertain" : ""}`}
                        value={form.invoice_number}
                        onChange={(e) => setForm({ ...form, invoice_number: e.target.value })}
                        placeholder="Null if none"
                      />
                      {renderEvidenceChip("invoice_number")}
                    </label>

                    <label className="form-field">
                      <span className="form-label-row">
                        <span>Invoice date</span>
                        {uncertainSet.has("invoice_date") && (
                          <span className="uncertain-pill">Uncertain</span>
                        )}
                      </span>
                      <input
                        type="date"
                        className={`input num ${uncertainSet.has("invoice_date") ? "input-uncertain" : ""}`}
                        value={form.invoice_date}
                        onChange={(e) => setForm({ ...form, invoice_date: e.target.value })}
                      />
                      {record.invoice_date_raw && (
                        <span className="field-hint">Printed: {record.invoice_date_raw}</span>
                      )}
                      {renderEvidenceChip("invoice_date")}
                    </label>

                    <label className="form-field">
                      <span className="form-label-row">
                        <span>Currency</span>
                        {uncertainSet.has("currency") && (
                          <span className="uncertain-pill">Uncertain</span>
                        )}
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
                      {renderEvidenceChip("currency")}
                    </label>

                    <label className="form-field form-field-wide">
                      <span className="form-label-row">
                        <span>Supplier name</span>
                        {uncertainSet.has("supplier_name") && (
                          <span className="uncertain-pill">Uncertain</span>
                        )}
                      </span>
                      <input
                        type="text"
                        className={`input ${uncertainSet.has("supplier_name") ? "input-uncertain" : ""}`}
                        value={form.supplier_name}
                        onChange={(e) => setForm({ ...form, supplier_name: e.target.value })}
                      />
                      {renderEvidenceChip("supplier_name")}
                    </label>

                    <label className="form-field form-field-wide">
                      <span className="form-label-row">
                        <span>Customer name</span>
                        {uncertainSet.has("customer_name") && (
                          <span className="uncertain-pill">Uncertain</span>
                        )}
                      </span>
                      <input
                        type="text"
                        className={`input ${uncertainSet.has("customer_name") ? "input-uncertain" : ""}`}
                        value={form.customer_name}
                        onChange={(e) => setForm({ ...form, customer_name: e.target.value })}
                        placeholder="Optional on receipts"
                      />
                      {renderEvidenceChip("customer_name")}
                    </label>
                  </div>
                </div>

                <div className="form-section">
                  <h3 className="form-section-title">Amounts (exact decimal)</h3>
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
                        <span className="form-label-row">
                          <span>{label}</span>
                          {uncertainSet.has(key) && (
                            <span className="uncertain-pill">Uncertain</span>
                          )}
                        </span>
                        <input
                          type="text"
                          inputMode="decimal"
                          className={`input num align-right ${key === "total" ? "input-total" : ""} ${
                            uncertainSet.has(key) ? "input-uncertain" : ""
                          }`}
                          value={form[key]}
                          onChange={(e) => setForm({ ...form, [key]: e.target.value })}
                          placeholder="—"
                        />
                        {renderEvidenceChip(key)}
                      </label>
                    ))}
                  </div>
                </div>

                <div className="form-section">
                  <div className="form-section-head">
                    <h3 className="form-section-title">
                      Line items ({form.line_items.length})
                    </h3>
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
                      <IconPlus size={13} />
                      <span>Add row</span>
                    </button>
                  </div>

                  {form.line_items.length === 0 ? (
                    <div className="compact-empty">No line items extracted for this record.</div>
                  ) : (
                    <div className="table-wrap">
                      <table className="line-items-table">
                        <thead>
                          <tr>
                            <th>Description</th>
                            <th className="align-right" style={{ width: "84px" }}>
                              Qty
                            </th>
                            <th className="align-right" style={{ width: "110px" }}>
                              Unit price
                            </th>
                            <th className="align-right" style={{ width: "112px" }}>
                              Amount
                            </th>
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
                                  className="input input-sm num align-right"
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
                                  className="input input-sm num align-right"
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
                                  className="input input-sm num align-right"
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
                                  className="icon-btn-sm icon-btn-danger"
                                  aria-label={`Remove line item ${idx + 1}`}
                                  onClick={() =>
                                    setForm({
                                      ...form,
                                      line_items: form.line_items.filter((_, i) => i !== idx),
                                    })
                                  }
                                >
                                  <IconX size={14} />
                                </button>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>

                <div className="form-section">
                  <label className="form-field">
                    <span className="form-label-row">Audit note (optional)</span>
                    <input
                      type="text"
                      className="input"
                      value={form.note}
                      onChange={(e) => setForm({ ...form, note: e.target.value })}
                      placeholder="e.g. Verified tax amount against scanned PDF page 2"
                    />
                  </label>
                </div>

                <div className="save-bar">
                  <div className="save-bar-status">
                    <span className={isDirty ? "dirty-indicator" : "muted"}>
                      {isDirty ? "Unsaved changes" : "All changes saved"}
                    </span>
                    <span className="muted">·</span>
                    <span className="muted">
                      Saved total:{" "}
                      <strong className="num">
                        {formatMoneyDisplay(record.total, record.currency)}
                      </strong>
                    </span>
                  </div>
                  <div className="save-bar-actions">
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
                      className="btn btn-primary btn-sm"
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
            <div className="inspector-body">
              <div className="subpanel">
                <h3 className="form-section-title">
                  All Validation Findings ({record.validation_issues.length})
                </h3>
                {record.validation_issues.length === 0 ? (
                  <div className="compact-empty">
                    No validation errors or warnings on this record.
                  </div>
                ) : (
                  <ul className="findings-list">
                    {record.validation_issues.map((issue, idx) => (
                      <li key={`${issue.code}-${idx}`} className="finding-row">
                        <div className="finding-top">
                          <StatusBadge status={issue.severity} compact />
                          <span className="finding-title">{summarizeIssue(issue)}</span>
                          <code className="code-tag">{issue.code}</code>
                          {issue.field && (
                            <span className="muted">field: {humanizeLabel(issue.field)}</span>
                          )}
                        </div>
                        <p className="finding-detail">{issue.message}</p>
                        {(issue.expected_value || issue.actual_value) && (
                          <div className="expected-actual-row num">
                            {issue.expected_value && (
                              <span>
                                Expected: <strong>{formatDecimalWithCommas(issue.expected_value)}</strong>
                              </span>
                            )}
                            {issue.actual_value && (
                              <span>
                                Printed: <strong>{formatDecimalWithCommas(issue.actual_value)}</strong>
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
                            <span>Open related record</span>
                            <IconArrowRight size={13} />
                          </button>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <div className="subpanel">
                <h3 className="form-section-title">
                  Cross-Check Comparisons ({record.cross_checks.length})
                </h3>
                {record.cross_checks.length === 0 ? (
                  <div className="compact-empty">
                    No PDF-to-PDF or PDF-to-Spreadsheet cross-check matches found for this record.
                  </div>
                ) : (
                  <CrossCheckComparisonList record={record} onOpenRecord={onOpenRecord} />
                )}
              </div>
            </div>
          )}

          {rightTab === "history" && (
            <div className="inspector-body">
              <div className="subpanel">
                <h3 className="form-section-title">
                  Manual Revisions ({record.revisions.length})
                </h3>
                {record.revisions.length === 0 ? (
                  <div className="compact-empty">No manual corrections recorded yet.</div>
                ) : (
                  <ul className="audit-list">
                    {record.revisions.map((rev) => (
                      <li key={rev.id} className="audit-item">
                        <div className="audit-item-head">
                          <strong>Revision #{rev.id}</strong>
                          <span className="muted num">{formatDateTime(rev.created_at)}</span>
                        </div>
                        {rev.note && <p className="audit-note">“{rev.note}”</p>}
                        <div className="audit-diffs">
                          {Object.entries(rev.changed_fields).map(([field, diff]) => (
                            <div key={field} className="audit-diff-row">
                              <span className="audit-field">{humanizeLabel(field)}</span>
                              <span className="audit-old num">
                                {formatDiffValue(diff?.old, MONEY_DIFF_FIELDS.has(field))}
                              </span>
                              <span className="muted" aria-hidden="true">
                                →
                              </span>
                              <span className="audit-new num">
                                {formatDiffValue(diff?.new, MONEY_DIFF_FIELDS.has(field))}
                              </span>
                            </div>
                          ))}
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <div className="subpanel">
                <h3 className="form-section-title">
                  Processing Events ({record.events.length})
                </h3>
                {record.events.length === 0 ? (
                  <div className="compact-empty">No processing events recorded.</div>
                ) : (
                  <ul className="audit-list">
                    {record.events.map((ev) => (
                      <li key={ev.id} className="audit-item">
                        <div className="audit-item-head">
                          <div className="audit-event-badges">
                            <StatusBadge status={ev.level} compact />
                            <code className="code-tag">{ev.event_type}</code>
                            {ev.stage && <span className="muted">{humanizeLabel(ev.stage)}</span>}
                          </div>
                          <span className="muted num">{formatDateTime(ev.created_at)}</span>
                        </div>
                        <p className="finding-detail">{ev.message}</p>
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
