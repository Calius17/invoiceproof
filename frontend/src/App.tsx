import { useCallback, useEffect, useState } from "react";
import { fetchHealth } from "./api";
import { DocumentsScreen } from "./components/DocumentsScreen";
import { RecordDetailScreen } from "./components/RecordDetailScreen";
import { RecordsScreen } from "./components/RecordsScreen";
import { SearchScreen } from "./components/SearchScreen";
import { Sidebar, type NavTab } from "./components/Sidebar";
import { AuthRequiredPanel } from "./components/StatePanels";
import { UploadScreen } from "./components/UploadScreen";
import { getStoredApiKey, persistApiKey } from "./config";
import type { HealthResponse } from "./types";

export default function App() {
  const [apiKey, setApiKey] = useState<string>(() => getStoredApiKey());
  const [keyDialogOpen, setKeyDialogOpen] = useState(false);
  const [authRejected, setAuthRejected] = useState(false);

  const [activeTab, setActiveTab] = useState<NavTab>("records");
  const [selectedRecordId, setSelectedRecordId] = useState<string | null>(null);
  const [fileFilter, setFileFilter] = useState<{ id: string; filename: string } | null>(null);
  const [activeJobCount, setActiveJobCount] = useState(0);
  const [needsReviewCount, setNeedsReviewCount] = useState<number | null>(null);

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);

  const refreshHealth = useCallback(async () => {
    try {
      const h = await fetchHealth();
      setHealth(h);
      setHealthError(null);
    } catch (err) {
      setHealth(null);
      setHealthError(err instanceof Error ? err.message : "Health check failed");
    }
  }, []);

  useEffect(() => {
    void refreshHealth();
  }, [refreshHealth]);

  const handleSaveApiKey = useCallback((nextKey: string) => {
    setApiKey(nextKey);
    persistApiKey(nextKey);
    setAuthRejected(false);
  }, []);

  const handleUnauthorized = useCallback(() => {
    setAuthRejected(true);
  }, []);

  const handleOpenApiKey = useCallback(() => {
    setKeyDialogOpen(true);
  }, []);

  const handleSelectTab = (tab: NavTab) => {
    setSelectedRecordId(null);
    setActiveTab(tab);
  };

  const handleOpenDocumentRecords = (fileId: string, filename: string) => {
    setFileFilter({ id: fileId, filename });
    setSelectedRecordId(null);
    setActiveTab("records");
  };

  return (
    <div className="app-shell">
      <Sidebar
        activeTab={activeTab}
        onSelectTab={handleSelectTab}
        apiKey={apiKey}
        onSaveApiKey={handleSaveApiKey}
        keyDialogOpen={keyDialogOpen}
        onSetKeyDialogOpen={setKeyDialogOpen}
        authRejected={authRejected}
        health={health}
        healthError={healthError}
        onRefreshHealth={() => void refreshHealth()}
        activeJobCount={activeJobCount}
        needsReviewCount={needsReviewCount}
      />

      <main className="workspace-main">
        <div className="workspace-container">
          {!apiKey.trim() ? (
            <div className="page-stack">
              <header className="page-header">
                <div>
                  <h1>Connect to invoiceproof API</h1>
                  <p className="page-subtitle">
                    Configure your local API key to inspect invoices, run validation proofs, and
                    upload documents.
                  </p>
                </div>
              </header>
              <AuthRequiredPanel reason="missing" onOpenApiKey={handleOpenApiKey} />
            </div>
          ) : selectedRecordId ? (
            <RecordDetailScreen
              recordId={selectedRecordId}
              apiKey={apiKey}
              onBack={() => setSelectedRecordId(null)}
              onOpenRecord={(id) => setSelectedRecordId(id)}
              onUnauthorized={handleUnauthorized}
              onOpenApiKey={handleOpenApiKey}
            />
          ) : activeTab === "upload" ? (
            <UploadScreen
              apiKey={apiKey}
              onOpenDocumentRecords={handleOpenDocumentRecords}
              onActiveCountChange={setActiveJobCount}
              onUnauthorized={handleUnauthorized}
              onOpenApiKey={handleOpenApiKey}
            />
          ) : activeTab === "documents" ? (
            <DocumentsScreen
              apiKey={apiKey}
              onOpenDocumentRecords={handleOpenDocumentRecords}
              onGoToUpload={() => handleSelectTab("upload")}
              onActiveCountChange={setActiveJobCount}
              onUnauthorized={handleUnauthorized}
              onOpenApiKey={handleOpenApiKey}
            />
          ) : activeTab === "search" ? (
            <SearchScreen
              apiKey={apiKey}
              onSelectRecord={(id) => setSelectedRecordId(id)}
              onUnauthorized={handleUnauthorized}
              onOpenApiKey={handleOpenApiKey}
            />
          ) : (
            <RecordsScreen
              apiKey={apiKey}
              fileFilter={fileFilter}
              onClearFileFilter={() => setFileFilter(null)}
              onSelectRecord={(id) => setSelectedRecordId(id)}
              onGoToUpload={() => handleSelectTab("upload")}
              onUnauthorized={handleUnauthorized}
              onOpenApiKey={handleOpenApiKey}
              onNeedsReviewCountChange={setNeedsReviewCount}
            />
          )}
        </div>
      </main>
    </div>
  );
}
