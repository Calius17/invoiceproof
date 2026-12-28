/**
 * Local frontend configuration.
 *
 * SECURITY NOTE:
 * Sending a static X-API-Key from browser config or localStorage is strictly
 * for local development and evaluation. Production deployments MUST replace
 * this with real user authentication (e.g., OIDC / OAuth2 / HTTP-only session
 * cookies or short-lived JWTs with role-based access control) and never embed
 * shared backend secrets in a public client bundle.
 */

const STORAGE_KEY = "invoiceproof_local_api_key";
const FALLBACK_LOCAL_KEY = "dev-local-api-key";

export function getApiBaseUrl(): string {
  const raw = import.meta.env.VITE_API_BASE_URL?.trim() ?? "";
  return raw.replace(/\/+$/, "");
}

export function getEnvApiKey(): string {
  return import.meta.env.VITE_API_KEY?.trim() ?? "";
}

export function getStoredApiKey(): string {
  try {
    const saved = window.localStorage.getItem(STORAGE_KEY);
    if (saved !== null && saved.trim().length > 0) {
      return saved.trim();
    }
  } catch {
    // Ignore storage errors in restricted contexts
  }
  const fromEnv = getEnvApiKey();
  if (fromEnv) {
    return fromEnv;
  }
  return FALLBACK_LOCAL_KEY;
}

export function persistApiKey(key: string): void {
  try {
    const trimmed = key.trim();
    if (trimmed) {
      window.localStorage.setItem(STORAGE_KEY, trimmed);
    } else {
      window.localStorage.removeItem(STORAGE_KEY);
    }
  } catch {
    // Ignore storage errors
  }
}

export function getApiKeySource(): "local_storage" | "vite_env" | "default_dev" {
  try {
    const saved = window.localStorage.getItem(STORAGE_KEY);
    if (saved && saved.trim().length > 0) {
      return "local_storage";
    }
  } catch {
    // Ignore
  }
  if (getEnvApiKey()) {
    return "vite_env";
  }
  return "default_dev";
}
