import type { ExtractedRecord, ValidationIssue } from "../types";

export const ACTIVE_DOC_STATUSES = new Set(["queued", "parsing", "extracting", "validating"]);

export function isActiveDocStatus(status: string): boolean {
  return ACTIVE_DOC_STATUSES.has(status);
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatDecimalWithCommas(raw: string | null | undefined): string {
  if (raw === null || raw === undefined) return "—";
  const trimmed = raw.trim();
  if (!trimmed) return "—";
  const match = trimmed.match(/^([+-]?)(\d+)(?:\.(\d+))?$/);
  if (!match) return trimmed;
  const [, sign, intPart, fracPart] = match;
  const grouped = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return fracPart !== undefined ? `${sign}${grouped}.${fracPart}` : `${sign}${grouped}`;
}

export function formatMoneyDisplay(value: string | null | undefined, currency?: string | null): string {
  if (value === null || value === undefined || value.trim() === "") return "—";
  const formatted = formatDecimalWithCommas(value);
  return currency ? `${formatted} ${currency}` : formatted;
}

/**
 * Exact BigInt scaled decimal subtraction (a - b) on string inputs.
 * Never uses IEEE-754 floats for financial numbers.
 */
export function subtractDecimalStrings(
  aRaw: string | null | undefined,
  bRaw: string | null | undefined,
): string | null {
  if (!aRaw || !bRaw) return null;
  const parse = (s: string) => {
    const m = s.trim().replace(/,/g, "").match(/^([+-]?)(\d+)(?:\.(\d+))?$/);
    if (!m) return null;
    const sign = m[1] === "-" ? -1n : 1n;
    const intPart = m[2];
    const fracPart = m[3] ?? "";
    return { sign, intPart, fracPart };
  };
  const pa = parse(aRaw);
  const pb = parse(bRaw);
  if (!pa || !pb) return null;

  const scale = Math.max(pa.fracPart.length, pb.fracPart.length, 2);
  const toScaled = (p: { sign: bigint; intPart: string; fracPart: string }) => {
    const padded = p.fracPart.padEnd(scale, "0");
    return p.sign * BigInt(p.intPart + padded);
  };

  const diff = toScaled(pa) - toScaled(pb);
  const isNeg = diff < 0n;
  const abs = isNeg ? -diff : diff;
  const str = abs.toString().padStart(scale + 1, "0");
  const intOut = str.slice(0, str.length - scale);
  const fracOut = str.slice(str.length - scale);
  return `${isNeg ? "-" : ""}${intOut}.${fracOut}`;
}

export function negateDecimalString(raw: string | null | undefined): string | null {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (/^[+-]?0+(?:\.0+)?$/.test(trimmed)) return trimmed.replace(/^[+-]/, "");
  if (trimmed.startsWith("-")) return trimmed.slice(1);
  if (trimmed.startsWith("+")) return `-${trimmed.slice(1)}`;
  return `-${trimmed}`;
}

export function formatSignedMoney(raw: string | null | undefined, currency?: string | null): string {
  if (!raw) return "—";
  const trimmed = raw.trim();
  if (!trimmed) return "—";
  const isZero = /^[+-]?0+(?:\.0+)?$/.test(trimmed);
  const hasSign = trimmed.startsWith("-") || trimmed.startsWith("+");
  const prefixed = isZero ? trimmed.replace(/^[+-]/, "") : hasSign ? trimmed : `+${trimmed}`;
  const formatted = formatDecimalWithCommas(prefixed);
  return currency ? `${formatted} ${currency}` : formatted;
}

export function humanizeLabel(value: string | null | undefined): string {
  if (!value) return "—";
  return value.replace(/_/g, " ");
}

export function humanizeCheckKind(kind: string): string {
  if (kind === "pdf_to_excel") return "PDF vs Spreadsheet";
  if (kind === "pdf_to_pdf") return "PDF vs PDF";
  return humanizeLabel(kind);
}

export type BadgeTone = "neutral" | "success" | "warning" | "danger" | "info";

export function statusTone(status: string): BadgeTone {
  switch (status) {
    case "completed":
    case "valid":
    case "matched":
    case "succeeded":
    case "ok":
      return "success";
    case "needs_review":
    case "partial_failed":
    case "warning":
    case "duplicate":
      return "warning";
    case "failed":
    case "error":
    case "discrepancy":
    case "degraded":
      return "danger";
    case "queued":
    case "parsing":
    case "extracting":
    case "validating":
    case "running":
      return "info";
    default:
      return "neutral";
  }
}

export function statusLabel(status: string): string {
  switch (status) {
    case "valid":
      return "Verified";
    case "needs_review":
      return "Needs review";
    case "failed":
      return "Failed";
    case "partial_failed":
      return "Partial failure";
    case "completed":
      return "Completed";
    case "discrepancy":
      return "Discrepancy";
    case "duplicate":
      return "Duplicate";
    case "matched":
      return "Matched";
    case "unmatched":
      return "Unmatched";
    default: {
      const text = humanizeLabel(status);
      return text.charAt(0).toUpperCase() + text.slice(1);
    }
  }
}

export function summarizeIssue(issue: ValidationIssue): string {
  switch (issue.code) {
    case "TOTAL_MATH_MISMATCH": {
      const diff = subtractDecimalStrings(issue.actual_value, issue.expected_value);
      if (diff) {
        return `Total math mismatch (${formatSignedMoney(diff)} vs expected)`;
      }
      return "Total math mismatch";
    }
    case "LINE_SUM_MISMATCH": {
      const diff = subtractDecimalStrings(issue.actual_value, issue.expected_value);
      if (diff) {
        return `Line items sum differs from subtotal (${formatSignedMoney(diff)})`;
      }
      return "Line items sum differs from subtotal";
    }
    case "LINE_ITEM_MATH_MISMATCH":
      return "Line item qty × unit price mismatch";
    case "CROSSCHECK_MISMATCH":
      return issue.field
        ? `Cross-check ${humanizeLabel(issue.field)} discrepancy`
        : "Cross-check discrepancy";
    case "DUPLICATE_INVOICE":
      return "Duplicate invoice detected";
    case "LIKELY_DUPLICATE":
      return "Likely duplicate invoice";
    case "MISSING_REQUIRED_FIELD":
      return issue.field
        ? `Missing ${humanizeLabel(issue.field)}`
        : "Missing required field";
    case "BAD_NUMBER":
      return issue.field
        ? `Invalid number in ${humanizeLabel(issue.field)}`
        : "Invalid numeric value";
    case "VALUE_NOT_IN_SOURCE":
      return issue.field
        ? `${humanizeLabel(issue.field)} not found in source text`
        : "Value not found in source text";
    case "LOW_OCR_CONFIDENCE":
      return "Low OCR scan confidence";
    case "FUTURE_DATE":
      return "Invoice date is in the future";
    case "IMPOSSIBLE_DATE":
      return "Invalid calendar date";
    case "EXTRACTION_FAILED":
      return "Extraction failed";
    default:
      return issue.message || humanizeLabel(issue.code);
  }
}

export interface RecordReasonSummary {
  primary: string;
  secondaryCount: number;
  tone: BadgeTone;
}

export function getRecordReasonSummary(rec: ExtractedRecord): RecordReasonSummary {
  if (rec.extraction_status === "failed") {
    return {
      primary: "Extraction failed — review or reprocess",
      secondaryCount: Math.max(0, rec.validation_issues.length - 1),
      tone: "danger",
    };
  }

  const errors = rec.validation_issues.filter((i) => i.severity === "error");
  const warnings = rec.validation_issues.filter((i) => i.severity !== "error");

  const priorityOrder = [
    "TOTAL_MATH_MISMATCH",
    "CROSSCHECK_MISMATCH",
    "LINE_SUM_MISMATCH",
    "LINE_ITEM_MATH_MISMATCH",
    "DUPLICATE_INVOICE",
    "BAD_NUMBER",
    "MISSING_REQUIRED_FIELD",
    "FUTURE_DATE",
    "IMPOSSIBLE_DATE",
    "VALUE_NOT_IN_SOURCE",
    "LIKELY_DUPLICATE",
    "LOW_OCR_CONFIDENCE",
  ];

  const rankIssue = (i: ValidationIssue) => {
    const idx = priorityOrder.indexOf(i.code);
    return idx === -1 ? 99 : idx;
  };

  if (errors.length > 0) {
    const sorted = [...errors].sort((a, b) => rankIssue(a) - rankIssue(b));
    return {
      primary: summarizeIssue(sorted[0]),
      secondaryCount: rec.validation_issues.length - 1,
      tone: "danger",
    };
  }

  const discrepancyCc = rec.cross_checks.find((c) => c.outcome === "discrepancy");
  if (discrepancyCc) {
    const fields = Object.keys(discrepancyCc.diff || {});
    return {
      primary:
        fields.length > 0
          ? `${humanizeCheckKind(discrepancyCc.check_kind)} differs on ${fields.map(humanizeLabel).join(", ")}`
          : `${humanizeCheckKind(discrepancyCc.check_kind)} discrepancy`,
      secondaryCount: warnings.length,
      tone: "danger",
    };
  }

  if (warnings.length > 0) {
    const sorted = [...warnings].sort((a, b) => rankIssue(a) - rankIssue(b));
    return {
      primary: summarizeIssue(sorted[0]),
      secondaryCount: warnings.length - 1,
      tone: "warning",
    };
  }

  if (rec.uncertain_fields.length > 0) {
    return {
      primary: `Uncertain: ${rec.uncertain_fields.slice(0, 2).map(humanizeLabel).join(", ")}`,
      secondaryCount: Math.max(0, rec.uncertain_fields.length - 2),
      tone: "warning",
    };
  }

  const matchedCc = rec.cross_checks.find((c) => c.outcome === "matched");
  if (matchedCc) {
    return {
      primary: `Matched via ${humanizeCheckKind(matchedCc.check_kind)}`,
      secondaryCount: 0,
      tone: "success",
    };
  }

  return {
    primary: rec.is_manually_corrected
      ? "Verified after manual correction"
      : "All validation checks passed",
    secondaryCount: 0,
    tone: "success",
  };
}

/**
 * Lower number = higher urgency in review queue ("problems first").
 */
export function recordProblemRank(rec: ExtractedRecord): number {
  if (rec.extraction_status === "failed") return 0;
  const hasErrors = rec.validation_issues.some((i) => i.severity === "error");
  const hasDiscrepancy = rec.cross_checks.some((c) => c.outcome === "discrepancy");
  if (hasErrors && hasDiscrepancy) return 1;
  if (hasErrors) return 2;
  if (hasDiscrepancy) return 3;
  if (rec.needs_review) return 4;
  if (rec.validation_issues.length > 0) return 5;
  return 6;
}
