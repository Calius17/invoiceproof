import { useEffect, useRef, useState } from "react";
import { getApiKeySource } from "../config";
import type { HealthResponse } from "../types";
import {
  IconClipboardCheck,
  IconFiles,
  IconKey,
  IconMenu,
  IconRefresh,
  IconSearch,
  IconShieldCheck,
  IconUpload,
  IconX,
} from "./Icons";

export type NavTab = "records" | "upload" | "documents" | "search";

interface SidebarProps {
  activeTab: NavTab;
  onSelectTab: (tab: NavTab) => void;
  apiKey: string;
  onSaveApiKey: (key: string) => void;
  keyDialogOpen: boolean;
  onSetKeyDialogOpen: (open: boolean) => void;
  authRejected: boolean;
  health: HealthResponse | null;
  healthError: string | null;
  onRefreshHealth: () => void;
  activeJobCount: number;
  needsReviewCount: number | null;
}

export function Sidebar({
  activeTab,
  onSelectTab,
  apiKey,
  onSaveApiKey,
  keyDialogOpen,
  onSetKeyDialogOpen,
  authRejected,
  health,
  healthError,
  onRefreshHealth,
  activeJobCount,
  needsReviewCount,
}: SidebarProps) {
  const [mobileOpen, setMobileOpen] = useState(false);
  const [draftKey, setDraftKey] = useState(apiKey);
  const [reveal, setReveal] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    setDraftKey(apiKey);
  }, [apiKey]);

  useEffect(() => {
    if (keyDialogOpen) {
      setDraftKey(apiKey);
      window.setTimeout(() => inputRef.current?.focus(), 20);
    }
  }, [keyDialogOpen, apiKey]);

  useEffect(() => {
    if (!keyDialogOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onSetKeyDialogOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [keyDialogOpen, onSetKeyDialogOpen]);

  const keySource = getApiKeySource();
  const keySourceLabel = !apiKey.trim()
    ? "Not configured"
    : keySource === "local_storage"
      ? "Browser localStorage"
      : keySource === "vite_env"
        ? "VITE_API_KEY env"
        : "Default dev key";

  const handleApplyKey = (e: React.FormEvent) => {
    e.preventDefault();
    onSaveApiKey(draftKey.trim());
    onSetKeyDialogOpen(false);
  };

  const handleNavClick = (tab: NavTab) => {
    onSelectTab(tab);
    setMobileOpen(false);
  };

  const navItems: Array<{
    id: NavTab;
    label: string;
    icon: JSX.Element;
    badge?: number | null;
    badgeTone?: "warning" | "info";
  }> = [
    {
      id: "records",
      label: "Review Queue",
      icon: <IconClipboardCheck size={17} />,
      badge: needsReviewCount && needsReviewCount > 0 ? needsReviewCount : null,
      badgeTone: "warning",
    },
    {
      id: "upload",
      label: "Upload",
      icon: <IconUpload size={17} />,
      badge: activeJobCount > 0 ? activeJobCount : null,
      badgeTone: "info",
    },
    {
      id: "documents",
      label: "Documents",
      icon: <IconFiles size={17} />,
    },
    {
      id: "search",
      label: "Search",
      icon: <IconSearch size={17} />,
    },
  ];

  const healthStatus = health?.status === "ok" ? "ok" : healthError ? "err" : "pending";

  return (
    <>
      {/* Mobile Header Bar (< 960px) */}
      <header className="mobile-topbar">
        <button
          type="button"
          className="icon-btn"
          aria-label="Open navigation menu"
          aria-expanded={mobileOpen}
          onClick={() => setMobileOpen(true)}
        >
          <IconMenu size={18} />
        </button>
        <button
          type="button"
          className="brand-inline"
          onClick={() => handleNavClick("records")}
        >
          <span className="brand-mark" aria-hidden="true">
            <IconShieldCheck size={15} />
          </span>
          <strong>invoiceproof</strong>
        </button>
        <button
          type="button"
          className={`btn btn-secondary btn-xs ${authRejected ? "btn-attention" : ""}`}
          onClick={() => onSetKeyDialogOpen(true)}
        >
          <IconKey size={13} />
          <span>API Key</span>
        </button>
      </header>

      {/* Backdrop for mobile sidebar */}
      {mobileOpen && (
        <div
          className="sidebar-backdrop"
          aria-hidden="true"
          onClick={() => setMobileOpen(false)}
        />
      )}

      {/* Left Sidebar */}
      <aside className={`sidebar ${mobileOpen ? "open" : ""}`} aria-label="Workspace navigation">
        <div className="sidebar-header">
          <button
            type="button"
            className="brand-button"
            onClick={() => handleNavClick("records")}
          >
            <span className="brand-mark" aria-hidden="true">
              <IconShieldCheck size={16} />
            </span>
            <span className="brand-text">
              <strong>invoiceproof</strong>
              <small>Audit &amp; Verification</small>
            </span>
          </button>
          <button
            type="button"
            className="icon-btn sidebar-close"
            aria-label="Close navigation menu"
            onClick={() => setMobileOpen(false)}
          >
            <IconX size={17} />
          </button>
        </div>

        <nav className="sidebar-nav" aria-label="Primary sections">
          <div className="sidebar-section-label">Workspace</div>
          {navItems.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`sidebar-link ${activeTab === item.id ? "active" : ""}`}
              aria-current={activeTab === item.id ? "page" : undefined}
              onClick={() => handleNavClick(item.id)}
            >
              <span className="sidebar-link-main">
                {item.icon}
                <span>{item.label}</span>
              </span>
              {item.badge ? (
                <span className={`sidebar-badge sidebar-badge-${item.badgeTone ?? "info"} num`}>
                  {item.badge}
                </span>
              ) : null}
            </button>
          ))}
        </nav>

        <div className="sidebar-footer">
          <div className="sidebar-system-card">
            <div className="system-row">
              <span className={`system-indicator system-${healthStatus}`}>
                <span className="status-dot" aria-hidden="true" />
                <span>
                  {health
                    ? health.status === "ok"
                      ? "API Healthy"
                      : "API Degraded"
                    : healthError
                      ? "API Unreachable"
                      : "Checking API…"}
                </span>
              </span>
              <button
                type="button"
                className="icon-btn-sm"
                title="Refresh API health"
                aria-label="Refresh API health"
                onClick={onRefreshHealth}
              >
                <IconRefresh size={13} />
              </button>
            </div>
            {health && (
              <div className="system-meta num">
                <span>pgvector {health.pgvector ? "on" : "off"}</span>
                <span>·</span>
                <span>
                  {health.workers} worker{health.workers === 1 ? "" : "s"}
                </span>
              </div>
            )}
          </div>

          <button
            type="button"
            className={`sidebar-key-btn ${authRejected || !apiKey.trim() ? "needs-attention" : ""}`}
            onClick={() => {
              setMobileOpen(false);
              onSetKeyDialogOpen(true);
            }}
          >
            <IconKey size={15} />
            <span className="sidebar-key-text">
              <strong>Local API Key</strong>
              <small>
                {authRejected
                  ? "Key rejected (401)"
                  : !apiKey.trim()
                    ? "Not configured"
                    : keySourceLabel}
              </small>
            </span>
          </button>
        </div>
      </aside>

      {/* API Key Modal Dialog */}
      {keyDialogOpen && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="api-key-dialog-title"
          onClick={(e) => {
            if (e.target === e.currentTarget) onSetKeyDialogOpen(false);
          }}
        >
          <div className="modal-panel">
            <div className="modal-header">
              <div>
                <h2 id="api-key-dialog-title">Local API Key</h2>
                <p className="modal-subtitle">
                  Sent as the <code>X-API-Key</code> request header ({keySourceLabel}).
                </p>
              </div>
              <button
                type="button"
                className="icon-btn"
                aria-label="Close API key dialog"
                onClick={() => onSetKeyDialogOpen(false)}
              >
                <IconX size={17} />
              </button>
            </div>

            <form className="modal-body" onSubmit={handleApplyKey}>
              <label className="field-label" htmlFor="local-api-key-input">
                API Key
              </label>
              <div className="key-input-row">
                <input
                  ref={inputRef}
                  id="local-api-key-input"
                  type={reveal ? "text" : "password"}
                  className="input mono"
                  value={draftKey}
                  onChange={(e) => setDraftKey(e.target.value)}
                  placeholder="Enter API_KEY from .env"
                  autoComplete="off"
                />
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => setReveal((r) => !r)}
                >
                  {reveal ? "Hide" : "Show"}
                </button>
              </div>

              <p className="security-note">
                <strong>Local development auth only:</strong> Static browser keys are for local
                evaluation. Production deployments must replace static API keys with real user
                authentication (OIDC/OAuth2 session cookies or short-lived JWTs with RBAC).
              </p>

              <div className="modal-footer">
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => onSetKeyDialogOpen(false)}
                >
                  Cancel
                </button>
                <button type="submit" className="btn btn-primary">
                  Save &amp; Connect
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </>
  );
}
