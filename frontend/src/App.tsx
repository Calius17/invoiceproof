import { useCallback, useEffect, useState } from "react";
import { fetchHealth } from "./api";
import { DocumentsScreen } from "./components/DocumentsScreen";
import { RecordDetailScreen } from "./components/RecordDetailScreen";
import { RecordsScreen } from "./components/RecordsScreen";
import { SearchScreen } from "./components/SearchScreen";
import { TopNav, type NavTab } from "./components/TopNav";
import { UploadScreen } from "./components/UploadScreen";
import { getStoredApiKey, persistApiKey } from "./config";
import type { HealthResponse } from "./types";

export default function App() {
  const [apiKey, setApiKey] = useState<string>(() => getStoredApiKey());
  const [activeTab, setActiveTab] = useState<NavTab>("records");
  const [selectedRecordId, setSelectedRecordId] = useState<string | null>(null);
  const [fileFilter, setFileFilter] = useState<{ id: string; filename: string } | null>(null);
  const [activeJobCount, setActiveJobCount] = useState(0);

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

  const handleSaveApiKey = (nextKey: string) => {
    setApiKey(nextKey);
    persistApiKey(nextKey);
  };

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
      <TopNav
        activeTab={activeTab}
        onSelectTab={handleSelectTab}
        apiKey={apiKey}
        onSaveApiKey={handleSaveApiKey}
        health={health}
        healthError={healthError}
        onRefreshHealth={() => void refreshHealth()}
        activeJobCount={activeJobCount}
      />

      <main className="main-content">
        {!apiKey.trim() ? (
          <section className="card">
            <div className="alert alert-danger" role="alert">
              No local API key configured. Click <strong>Local API Key</strong> in the top bar to
              enter your <code>API_KEY</code>.
            </div>
          </section>
        ) : selectedRecordId ? (
          <RecordDetailScreen
            recordId={selectedRecordId}
            apiKey={apiKey}
            onBack={() => setSelectedRecordId(null)}
            onOpenRecord={(id) => setSelectedRecordId(id)}
          />
        ) : activeTab === "upload" ? (
          <UploadScreen
            apiKey={apiKey}
            onOpenDocumentRecords={handleOpenDocumentRecords}
            onActiveCountChange={setActiveJobCount}
          />
        ) : activeTab === "documents" ? (
          <DocumentsScreen
            apiKey={apiKey}
            onOpenDocumentRecords={handleOpenDocumentRecords}
            onGoToUpload={() => handleSelectTab("upload")}
            onActiveCountChange={setActiveJobCount}
          />
        ) : activeTab === "search" ? (
          <SearchScreen
            apiKey={apiKey}
            onSelectRecord={(id) => setSelectedRecordId(id)}
          />
        ) : (
          <RecordsScreen
            apiKey={apiKey}
            fileFilter={fileFilter}
            onClearFileFilter={() => setFileFilter(null)}
            onSelectRecord={(id) => setSelectedRecordId(id)}
          />
        )}
      </main>
    </div>
  );
}
