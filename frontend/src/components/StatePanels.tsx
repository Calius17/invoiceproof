import type { ReactNode } from "react";
import { IconAlertTriangle, IconKey, IconRefresh } from "./Icons";

interface AuthRequiredPanelProps {
  reason?: "missing" | "unauthorized";
  onOpenApiKey: () => void;
}

export function AuthRequiredPanel({
  reason = "unauthorized",
  onOpenApiKey,
}: AuthRequiredPanelProps) {
  const isMissing = reason === "missing";

  return (
    <section className="panel auth-panel" role="status" aria-live="polite">
      <div className="auth-panel-icon" aria-hidden="true">
        <IconKey size={22} />
      </div>
      <div className="auth-panel-body">
        <h2>{isMissing ? "API key needed to connect" : "Your API key wasn’t accepted"}</h2>
        <p>
          {isMissing
            ? "Enter your local API key from .env to view extracted invoices, upload files, and run cross-checks."
            : "The API returned 401 Unauthorized for the current X-API-Key. Update your local API key to continue."}
        </p>
        <div className="auth-panel-actions">
          <button type="button" className="btn btn-primary" onClick={onOpenApiKey}>
            <IconKey size={15} />
            <span>Enter API Key</span>
          </button>
        </div>
      </div>
    </section>
  );
}

interface ErrorPanelProps {
  title?: string;
  message: string;
  code?: string;
  onRetry?: () => void;
}

export function ErrorPanel({
  title = "Unable to load data",
  message,
  code,
  onRetry,
}: ErrorPanelProps) {
  return (
    <div className="error-banner" role="alert">
      <div className="error-banner-main">
        <IconAlertTriangle size={17} className="error-banner-icon" />
        <div>
          <strong>{title}</strong>
          <p className="error-banner-msg">
            {message}
            {code ? <span className="error-banner-code"> ({code})</span> : null}
          </p>
        </div>
      </div>
      {onRetry && (
        <button type="button" className="btn btn-secondary btn-sm" onClick={onRetry}>
          <IconRefresh size={14} />
          <span>Retry</span>
        </button>
      )}
    </div>
  );
}

interface EmptyStateProps {
  icon?: ReactNode;
  title: string;
  description: string;
  action?: ReactNode;
}

export function EmptyState({ icon, title, description, action }: EmptyStateProps) {
  return (
    <div className="empty-state">
      {icon && (
        <div className="empty-state-icon" aria-hidden="true">
          {icon}
        </div>
      )}
      <h3 className="empty-state-title">{title}</h3>
      <p className="empty-state-desc">{description}</p>
      {action && <div className="empty-state-action">{action}</div>}
    </div>
  );
}

export function TableSkeleton({ rows = 6, cols = 6 }: { rows?: number; cols?: number }) {
  return (
    <div className="skeleton-table" aria-busy="true" aria-label="Loading table data">
      <div className="skeleton-head">
        {Array.from({ length: cols }).map((_, idx) => (
          <div key={idx} className="skeleton-bar skeleton-bar-head" />
        ))}
      </div>
      {Array.from({ length: rows }).map((_, rIdx) => (
        <div key={rIdx} className="skeleton-row">
          {Array.from({ length: cols }).map((__, cIdx) => (
            <div key={cIdx} className="skeleton-cell">
              <div
                className="skeleton-bar"
                style={{ width: `${cIdx === 0 ? 78 : cIdx === cols - 1 ? 65 : 85}%` }}
              />
              {cIdx < 2 && <div className="skeleton-bar skeleton-bar-sub" style={{ width: "54%" }} />}
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

export function DetailSkeleton() {
  return (
    <div className="detail-skeleton" aria-busy="true" aria-label="Loading record details">
      <div className="panel skeleton-verdict">
        <div className="skeleton-bar" style={{ width: "260px", height: "18px" }} />
        <div className="skeleton-bar skeleton-bar-sub" style={{ width: "420px" }} />
      </div>
      <div className="proof-workspace">
        <div className="panel skeleton-pane">
          <div className="skeleton-bar" style={{ width: "160px", height: "16px" }} />
          <div className="skeleton-preview-block" />
        </div>
        <div className="panel skeleton-pane">
          <div className="skeleton-bar" style={{ width: "200px", height: "16px" }} />
          <div className="skeleton-form-grid">
            {Array.from({ length: 8 }).map((_, idx) => (
              <div key={idx} className="skeleton-field">
                <div className="skeleton-bar skeleton-bar-sub" style={{ width: "45%" }} />
                <div className="skeleton-bar" style={{ width: "100%", height: "34px" }} />
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
