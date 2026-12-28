import {
  IconAlertTriangle,
  IconCheckCircle,
  IconClock,
  IconInfoCircle,
  IconXCircle,
} from "./Icons";
import { statusLabel, statusTone, type BadgeTone } from "../utils/format";

interface StatusBadgeProps {
  status: string;
  label?: string;
  tone?: BadgeTone;
  compact?: boolean;
}

function ToneIcon({ tone }: { tone: BadgeTone }) {
  switch (tone) {
    case "success":
      return <IconCheckCircle size={13} className="badge-icon" />;
    case "warning":
      return <IconAlertTriangle size={13} className="badge-icon" />;
    case "danger":
      return <IconXCircle size={13} className="badge-icon" />;
    case "info":
      return <IconClock size={13} className="badge-icon" />;
    default:
      return <IconInfoCircle size={13} className="badge-icon" />;
  }
}

export function StatusBadge({ status, label, tone, compact }: StatusBadgeProps) {
  const resolvedTone = tone ?? statusTone(status);
  const resolvedLabel = label ?? statusLabel(status);

  return (
    <span className={`badge badge-${resolvedTone} ${compact ? "badge-compact" : ""}`}>
      <ToneIcon tone={resolvedTone} />
      <span>{resolvedLabel}</span>
    </span>
  );
}
