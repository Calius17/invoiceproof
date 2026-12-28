import { getApiBaseUrl } from "./config";
import type {
  ApiErrorEnvelope,
  DocumentListResponse,
  DocumentStatus,
  DocumentUploadResponse,
  ExtractedRecord,
  HealthResponse,
  RecordFilterQuery,
  RecordListResponse,
  RecordPatchPayload,
  ReprocessResponse,
  SearchFilterQuery,
  SearchResponse,
} from "./types";

export class ApiError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

function apiUrl(path: string, params?: Record<string, string | number | boolean | undefined>): string {
  const base = getApiBaseUrl();
  const normalized = path.startsWith("/") ? path : `/${path}`;
  const fullPath = `${base}/api/v1${normalized}`;
  if (!params) return fullPath;

  const qs = new URLSearchParams();
  for (const [key, val] of Object.entries(params)) {
    if (val === undefined || val === null || val === "") continue;
    qs.set(key, String(val));
  }
  const query = qs.toString();
  return query ? `${fullPath}?${query}` : fullPath;
}

async function parseErrorResponse(res: Response): Promise<ApiError> {
  try {
    const body = (await res.json()) as ApiErrorEnvelope;
    if (body?.error?.message) {
      return new ApiError(res.status, body.error.code || `HTTP_${res.status}`, body.error.message);
    }
  } catch {
    // Non-JSON response
  }
  return new ApiError(res.status, `HTTP_${res.status}`, `${res.status} ${res.statusText || "Request failed"}`);
}

function authHeaders(apiKey: string, extra?: Record<string, string>): HeadersInit {
  return {
    "X-API-Key": apiKey,
    ...(extra ?? {}),
  };
}

export async function fetchHealth(): Promise<HealthResponse> {
  const res = await fetch(apiUrl("/health"));
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  return (await res.json()) as HealthResponse;
}

export function uploadDocuments(
  files: File[],
  apiKey: string,
  options?: {
    force?: boolean;
    onProgress?: (percent: number, loadedBytes: number, totalBytes: number) => void;
  },
): Promise<DocumentUploadResponse> {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    for (const file of files) {
      form.append("files", file);
    }

    const xhr = new XMLHttpRequest();
    xhr.open("POST", apiUrl("/documents", options?.force ? { force: true } : undefined));
    xhr.setRequestHeader("X-API-Key", apiKey);

    xhr.upload.onprogress = (evt) => {
      if (evt.lengthComputable && options?.onProgress) {
        const pct = Math.min(100, Math.round((evt.loaded / evt.total) * 100));
        options.onProgress(pct, evt.loaded, evt.total);
      }
    };

    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText) as DocumentUploadResponse);
        } catch {
          reject(new ApiError(xhr.status, "INVALID_JSON", "Server returned malformed JSON."));
        }
        return;
      }

      try {
        const body = JSON.parse(xhr.responseText) as ApiErrorEnvelope;
        if (body?.error?.message) {
          reject(new ApiError(xhr.status, body.error.code || `HTTP_${xhr.status}`, body.error.message));
          return;
        }
      } catch {
        // Ignore parse failure
      }
      reject(new ApiError(xhr.status, `HTTP_${xhr.status}`, `Upload failed (${xhr.status})`));
    };

    xhr.onerror = () => {
      reject(new ApiError(0, "NETWORK_ERROR", "Network error while uploading files."));
    };

    xhr.send(form);
  });
}

export async function listDocuments(
  apiKey: string,
  params?: { status?: string; limit?: number; offset?: number },
): Promise<DocumentListResponse> {
  const res = await fetch(
    apiUrl("/documents", {
      status: params?.status,
      limit: params?.limit ?? 50,
      offset: params?.offset ?? 0,
    }),
    { headers: authHeaders(apiKey) },
  );
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  return (await res.json()) as DocumentListResponse;
}

export async function getDocumentStatus(documentId: string, apiKey: string): Promise<DocumentStatus> {
  const res = await fetch(apiUrl(`/documents/${documentId}`), {
    headers: authHeaders(apiKey),
  });
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  return (await res.json()) as DocumentStatus;
}

export async function reprocessDocument(
  documentId: string,
  apiKey: string,
  payload: { mode: "failed_only" | "full"; overwrite_manual?: boolean } = { mode: "failed_only" },
): Promise<ReprocessResponse> {
  const res = await fetch(apiUrl(`/documents/${documentId}/reprocess`), {
    method: "POST",
    headers: authHeaders(apiKey, { "Content-Type": "application/json" }),
    body: JSON.stringify({
      mode: payload.mode,
      overwrite_manual: payload.overwrite_manual ?? false,
    }),
  });
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  return (await res.json()) as ReprocessResponse;
}

export async function fetchDocumentPreview(
  documentId: string,
  page: number,
  apiKey: string,
  signal?: AbortSignal,
): Promise<{ blobUrl: string; totalPages: number }> {
  const res = await fetch(apiUrl(`/documents/${documentId}/preview`, { page }), {
    headers: authHeaders(apiKey),
    signal,
  });
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  const totalHeader = res.headers.get("X-Total-Pages");
  const totalPages = totalHeader ? Math.max(1, Number.parseInt(totalHeader, 10) || 1) : 1;
  const blob = await res.blob();
  const blobUrl = URL.createObjectURL(blob);
  return { blobUrl, totalPages };
}

export async function downloadDocumentFile(
  documentId: string,
  filename: string,
  apiKey: string,
): Promise<void> {
  const res = await fetch(apiUrl(`/documents/${documentId}/download`), {
    headers: authHeaders(apiKey),
  });
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  const blob = await res.blob();
  const blobUrl = URL.createObjectURL(blob);
  try {
    const link = document.createElement("a");
    link.href = blobUrl;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
  }
}

export async function listRecords(
  apiKey: string,
  filters?: RecordFilterQuery,
): Promise<RecordListResponse> {
  const res = await fetch(
    apiUrl("/records", {
      file_id: filters?.file_id,
      document_type: filters?.document_type,
      source_kind: filters?.source_kind,
      status: filters?.status,
      needs_review: filters?.needs_review,
      issue_code: filters?.issue_code,
      crosscheck_outcome: filters?.crosscheck_outcome,
      supplier: filters?.supplier,
      invoice_number: filters?.invoice_number,
      currency: filters?.currency,
      date_from: filters?.date_from,
      date_to: filters?.date_to,
      min_total: filters?.min_total,
      max_total: filters?.max_total,
      limit: filters?.limit ?? 25,
      offset: filters?.offset ?? 0,
    }),
    { headers: authHeaders(apiKey) },
  );
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  return (await res.json()) as RecordListResponse;
}

export async function getRecord(recordId: string, apiKey: string): Promise<ExtractedRecord> {
  const res = await fetch(apiUrl(`/records/${recordId}`), {
    headers: authHeaders(apiKey),
  });
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  return (await res.json()) as ExtractedRecord;
}

export async function patchRecord(
  recordId: string,
  payload: RecordPatchPayload,
  apiKey: string,
): Promise<ExtractedRecord> {
  const res = await fetch(apiUrl(`/records/${recordId}`), {
    method: "PATCH",
    headers: authHeaders(apiKey, { "Content-Type": "application/json" }),
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  return (await res.json()) as ExtractedRecord;
}

export async function searchRecords(
  apiKey: string,
  filters: SearchFilterQuery,
): Promise<SearchResponse> {
  const res = await fetch(
    apiUrl("/search", {
      q: filters.q,
      mode: filters.mode,
      file_id: filters.file_id,
      document_type: filters.document_type,
      source_kind: filters.source_kind,
      status: filters.status,
      needs_review: filters.needs_review,
      issue_code: filters.issue_code,
      crosscheck_outcome: filters.crosscheck_outcome,
      supplier: filters.supplier,
      invoice_number: filters.invoice_number,
      currency: filters.currency,
      date_from: filters.date_from,
      date_to: filters.date_to,
      min_total: filters.min_total,
      max_total: filters.max_total,
      limit: filters.limit ?? 20,
      offset: filters.offset ?? 0,
    }),
    { headers: authHeaders(apiKey) },
  );
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  return (await res.json()) as SearchResponse;
}
