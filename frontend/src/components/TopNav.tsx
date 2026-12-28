import { useState } from "react";
import { getApiKeySource } from "../config";
import type { HealthResponse } from "../types";

export type NavTab = "upload" | "documents" | "records" | "search";

interface TopNavProps {
  activeTab: NavTab;
  onSelectTab: (tab: NavTab) => void;
  apiKey: string;
  onSaveApiKey: (key: string) => void;
  health: HealthResponse | null;
  healthError: string | null;
  onRefreshHealth: () => void;
  activeJobCount: number;
}

export function TopNav({
  activeTab,
  onSelectTab,
  apiKey,
  onSaveApiKey,
  health,
  healthError,
  onRefreshHealth,
  activeJobCount,
}: TopNavProps) {
  const [showKeyPanel, setShowKeyPanel] = useState(false);
  const [draftKey, setDraftKey] = useState(apiKey);
  const [reveal, setReveal] = useState(false);

  const keySource = getApiKeySource();
  const keySourceLabel =
    keySource === "local_storage"
      ? "Browser local config"
      : keySource === "vite_env"
        ? "VITE_API_KEY env"
        : "Default local dev key";

  const handleApplyKey = (e: React.FormEvent) => {
    e.preventDefault();
    onSaveApiKey(draftKey.trim());
    setShowKeyPanel(false);
  };

  return (
    <header className="topbar">
      <div className="topbar-inner">
        <div className="brand-group">
          <button
            type="button"
            className="brand-button"
            onClick={() => onSelectTab("records")}
          >
            <span className="brand-mark" aria-hidden="true">
              IP
            </span>
            <span className="brand-text">
              <strong>invoiceproof</strong>
              <small>Document Intelligence</small>
            </span>
          </button>

          <nav className="nav-tabs" aria-label="Primary navigation">
            <button
              type="button"
              className={`nav-tab ${activeTab === "upload" ? "active" : ""}`}
              onClick={() => onSelectTab("upload")}
            >
              Upload
              {activeJobCount > 0 && (
                <span className="nav-counter" title="Active processing jobs">
                  {activeJobCount}
                </span>
              )}
            </button>
            <button
              type="button"
              className={`nav-tab ${activeTab === "documents" ? "active" : ""}`}
              onClick={() => onSelectTab("documents")}
            >
              Documents
            </button>
            <button
              type="button"
              className={`nav-tab ${activeTab === "records" ? "active" : ""}`}
              onClick={() => onSelectTab("records")}
            >
              Records
            </button>
            <button
              type="button"
              className={`nav-tab ${activeTab === "search" ? "active" : ""}`}
              onClick={() => onSelectTab("search")}
            >
              Search
            </button>
          </nav>
        </div>

        <div className="topbar-right">
          <button
            type="button"
            className={`health-pill ${health?.status === "ok" ? "ok" : healthError ? "err" : "pending"}`}
            onClick={onRefreshHealth}
            title="Click to re-check API health"
          >
            <span className="status-dot" />
            {health
              ? `API ${health.status} · pgvector ${health.pgvector ? "on" : "off"} · ${health.workers} worker${health.workers === 1 ? "" : "s"}`
              : healthError
                ? "API unreachable"
                : "Checking API…"}
          </button>

          <button
            type="button"
            className={`btn btn-secondary btn-sm ${showKeyPanel ? "active" : ""}`}
            onClick={() => {
              setDraftKey(apiKey);
              setShowKeyPanel((v) => !v);
            }}
          >
            Local API Key
          </button>
        </div>
      </div>

      {showKeyPanel && (
        <div className="key-drawer">
          <div className="key-drawer-inner">
            <form className="key-form" onSubmit={handleApplyKey}>
              <label className="field-label" htmlFor="local-api-key-input">
                X-API-Key header ({keySourceLabel})
              </label>
              <div className="key-input-row">
                <input
                  id="local-api-key-input"
                  type={reveal ? "text" : "password"}
                  className="input"
                  value={draftKey}
                  onChange={(e) => setDraftKey(e.target.value)}
                  placeholder="Enter local API_KEY from .env"
                  autoComplete="off"
                />
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() => setReveal((r) => !r)}
                >
                  {reveal ? "Hide" : "Show"}
                </button>
                <button type="submit" className="btn btn-primary btn-sm">
                  Apply
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() => setShowKeyPanel(false)}
                >
                  Close
                </button>
              </div>
            </form>
            <p className="security-note">
              <strong>Local development auth only:</strong> This UI sends <code>X-API-Key</code>{" "}
              from local browser/Vite config. Production deployments must replace static API keys
              with real user login (e.g., OIDC/OAuth2 session cookies or short-lived JWTs with RBAC).
            </p>
          </div>
        </div>
      )}
    </header>
  );
}
