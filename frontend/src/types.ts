export interface HealthResponse {
  status: "ok" | "degraded";
  database: string;
  pgvector: boolean;
  redis: string;
  workers: number;
}

export interface JobSummary {
  id: string;
  rq_job_id: string | null;
  attempt: number;
  trigger: string;
  state: string;
  stage: string | null;
  metrics: Record<string, unknown>;
  error_message: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
}

export interface DocumentStatus {
  id: string;
  original_filename: string;
  source_kind: string;
  file_ext: string;
  size_bytes: number;
  status: string;
  total_units: number | null;
  processed_units: number;
  record_count: number;
  error_code: string | null;
  error_message: string | null;
  jobs: JobSummary[];
  created_at: string;
  updated_at: string;
}

export interface DocumentListResponse {
  total: number;
  items: DocumentStatus[];
}

export interface DocumentUploadResponse {
  id: string;
  original_filename: string;
  source_kind: string;
  status: string;
  job_id: string | null;
  deduplicated: boolean;
}

export interface LineItem {
  line_index: number;
  description: string | null;
  quantity: string | null;
  unit_price: string | null;
  amount: string | null;
}

export interface ExtractedRecord {
  id: string;
  source_file_id: string;
  original_filename: string;
  segment_index: number;
  source_kind: string;
  page_start: number | null;
  page_end: number | null;
  document_type: string;
  extraction_mode: string;
  extraction_status: string;
  validation_status: string;
  needs_review: boolean;
  invoice_number: string | null;
  invoice_date: string | null;
  invoice_date_raw: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  currency: string | null;
  subtotal: string | null;
  tax: string | null;
  discount: string | null;
  shipping: string | null;
  total: string | null;
  line_items: LineItem[];
  uncertain_fields: string[];
  evidence: Record<string, string>;
  raw_text: string;
  created_at: string;
  updated_at: string;
}

export interface DocumentResultResponse {
  document_id: string;
  original_filename: string;
  status: string;
  error_code: string | null;
  error_message: string | null;
  record_count: number;
  result: ExtractedRecord | null;
  records: ExtractedRecord[];
}
