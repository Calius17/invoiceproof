import type {
  DocumentListResponse,
  DocumentResultResponse,
  DocumentStatus,
  DocumentUploadResponse,
  HealthResponse,
} from "./types";

async function parseError(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (body?.error?.message) {
      return `${body.error.code}: ${body.error.message}`;
    }
    return JSON.stringify(body);
  } catch {
    return `${res.status} ${res.statusText}`;
  }
}

export async function fetchHealth(): Promise<HealthResponse> {
  const res = await fetch("/health");
  if (!res.ok) {
    throw new Error(await parseError(res));
  }
  return res.json();
}

export async function uploadPdf(
  file: File,
  apiKey: string,
  force = false,
): Promise<DocumentUploadResponse> {
  const form = new FormData();
  form.append("file", file);
  const url = force ? "/documents?force=true" : "/documents";
  const res = await fetch(url, {
    method: "POST",
    headers: { "X-API-Key": apiKey },
    body: form,
  });
  if (!res.ok) {
    throw new Error(await parseError(res));
  }
  return res.json();
}

export async function listDocuments(apiKey: string): Promise<DocumentListResponse> {
  const res = await fetch("/documents?limit=50", {
    headers: { "X-API-Key": apiKey },
  });
  if (!res.ok) {
    throw new Error(await parseError(res));
  }
  return res.json();
}

export async function getDocumentStatus(id: string, apiKey: string): Promise<DocumentStatus> {
  const res = await fetch(`/documents/${id}`, {
    headers: { "X-API-Key": apiKey },
  });
  if (!res.ok) {
    throw new Error(await parseError(res));
  }
  return res.json();
}

export async function getDocumentResult(
  id: string,
  apiKey: string,
): Promise<DocumentResultResponse> {
  const res = await fetch(`/documents/${id}/result`, {
    headers: { "X-API-Key": apiKey },
  });
  if (!res.ok) {
    throw new Error(await parseError(res));
  }
  return res.json();
}
