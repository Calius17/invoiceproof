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
    second: "2-digit",
  });
}

export function formatMoneyDisplay(value: string | null | undefined, currency?: string | null): string {
  if (value === null || value === undefined || value === "") return "—";
  return currency ? `${value} ${currency}` : value;
}

export function humanizeLabel(value: string | null | undefined): string {
  if (!value) return "—";
  return value.replace(/_/g, " ");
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
