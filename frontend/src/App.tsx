import { useEffect, useState } from "react";
import {
  fetchHealth,
  getDocumentResult,
  listDocuments,
  uploadPdf,
} from "./api";
import type {
  DocumentResultResponse,
  DocumentStatus,
  HealthResponse,
} from "./types";

const ACTIVE_STATES = new Set(["queued", "parsing", "extracting"]);
const STORAGE_KEY = "invoiceproof_api_key";

export default function App() {
  const [apiKey, setApiKey] = useState<string>(
    () => sessionStorage.getItem(STORAGE_KEY) || "dev-local-api-key",
  );
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [documents, setDocuments] = useState<DocumentStatus[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedResult, setSelectedResult] = useState<DocumentResultResponse | null>(null);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const saveKey = (val: string) => {
    setApiKey(val);
    sessionStorage.setItem(STORAGE_KEY, val);
  };

  const refreshHealth = async () => {
    try {
      const h = await fetchHealth();
      setHealth(h);
      setHealthError(null);
    } catch (err) {
      setHealthError(err instanceof Error ? err.message : "Health check failed");
    }
  };

  const refreshDocuments = async (key = apiKey) => {
    if (!key.trim()) return;
    try {
      const data = await listDocuments(key);
      setDocuments(data.items);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load documents");
    }
  };

  const loadResult = async (docId: string, key = apiKey) => {
    setSelectedId(docId);
    try {
      const res = await getDocumentResult(docId, key);
      setSelectedResult(res);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load result");
    }
  };

  useEffect(() => {
    refreshHealth();
    refreshDocuments();
  }, []);

  useEffect(() => {
    const hasActive = documents.some((d) => ACTIVE_STATES.has(d.status));
    if (!hasActive) return;
    const timer = window.setInterval(async () => {
      await refreshDocuments(apiKey);
      if (selectedId) {
        await loadResult(selectedId, apiKey);
      }
    }, 2000);
    return () => window.clearInterval(timer);
  }, [documents, apiKey, selectedId]);

  const handleFileChange = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    setUploading(true);
    setError(null);
    try {
      const uploaded = await uploadPdf(file, apiKey);
      await refreshDocuments(apiKey);
      await loadResult(uploaded.id, apiKey);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setUploading(false);
      event.target.value = "";
    }
  };

  return (
    <div className="container">
      <header className="header">
        <div>
          <h1>invoiceproof</h1>
          <p className="subtitle">Digital PDF invoice &amp; receipt extraction pipeline</p>
        </div>
        <div className="controls">
          <span className={`badge ${health?.status === "ok" ? "ok" : "err"}`}>
            {health
              ? `API ${health.status} · pgvector:${health.pgvector ? "on" : "off"} · workers:${health.workers}`
              : healthError || "checking..."}
          </span>
          <label className="key-input">
            <span>X-API-Key</span>
            <input
              type="password"
              value={apiKey}
              onChange={(e) => saveKey(e.target.value)}
              placeholder="API key"
            />
          </label>
          <button type="button" onClick={() => refreshDocuments(apiKey)}>
            Refresh
          </button>
        </div>
      </header>

      {error && <div className="alert">{error}</div>}

      <section className="card">
        <h2>Upload Digital PDF</h2>
        <input
          type="file"
          accept=".pdf,application/pdf"
          disabled={uploading}
          onChange={handleFileChange}
        />
        {uploading && <span className="muted"> Uploading &amp; queueing...</span>}
      </section>

      <div className="grid">
        <section className="card">
          <h2>Documents ({documents.length})</h2>
          {documents.length === 0 ? (
            <p className="muted">No documents uploaded yet.</p>
          ) : (
            <table className="table">
              <thead>
                <tr>
                  <th>File</th>
                  <th>Status</th>
                  <th>Pages</th>
                </tr>
              </thead>
              <tbody>
                {documents.map((doc) => (
                  <tr
                    key={doc.id}
                    className={doc.id === selectedId ? "selected" : ""}
                    onClick={() => loadResult(doc.id, apiKey)}
                  >
                    <td>{doc.original_filename}</td>
                    <td>
                      <span className={`status-pill ${doc.status}`}>{doc.status}</span>
                    </td>
                    <td>
                      {doc.processed_units}/{doc.total_units ?? "-"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>

        <section className="card">
          <h2>Extraction Result</h2>
          {!selectedResult ? (
            <p className="muted">Select a document to view its extracted JSON.</p>
          ) : (
            <div>
              <p>
                <strong>{selectedResult.original_filename}</strong> —{" "}
                <span className={`status-pill ${selectedResult.status}`}>
                  {selectedResult.status}
                </span>
              </p>
              {selectedResult.error_message && (
                <div className="alert">
                  {selectedResult.error_code}: {selectedResult.error_message}
                </div>
              )}
              {selectedResult.result ? (
                <>
                  <dl className="kv">
                    <dt>Type</dt>
                    <dd>{selectedResult.result.document_type}</dd>
                    <dt>Supplier</dt>
                    <dd>{selectedResult.result.supplier_name ?? "null"}</dd>
                    <dt>Customer</dt>
                    <dd>{selectedResult.result.customer_name ?? "null"}</dd>
                    <dt>Invoice #</dt>
                    <dd>{selectedResult.result.invoice_number ?? "null"}</dd>
                    <dt>Date</dt>
                    <dd>{selectedResult.result.invoice_date ?? "null"}</dd>
                    <dt>Total</dt>
                    <dd>
                      {selectedResult.result.total ?? "null"}{" "}
                      {selectedResult.result.currency ?? ""}
                    </dd>
                  </dl>
                  <pre className="json-view">
                    {JSON.stringify(selectedResult.result, null, 2)}
                  </pre>
                </>
              ) : (
                <p className="muted">Waiting for worker extraction...</p>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
