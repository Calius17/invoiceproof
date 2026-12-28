export interface ApiErrorEnvelope {
  error?: {
    code?: string;
    message?: string;
  };
}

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

export interface ProcessingEvent {
  id: number;
  source_file_id: string | null;
  job_id: string | null;
  record_id: string | null;
  event_type: string;
  level: string;
  stage: string | null;
  message: string;
  details: Record<string, unknown>;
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
  needs_review_count: number;
  error_code: string | null;
  error_message: string | null;
  jobs: JobSummary[];
  events: ProcessingEvent[];
  created_at: string;
  updated_at: string;
}

export interface DocumentListResponse {
  total: number;
  limit: number;
  offset: number;
  items: DocumentStatus[];
}

export interface DocumentUploadItem {
  id: string | null;
  original_filename: string;
  source_kind: string | null;
  status: string;
  job_id: string | null;
  deduplicated: boolean;
  error_code: string | null;
  error_message: string | null;
}

export interface DocumentUploadResponse {
  id: string | null;
  original_filename: string;
  source_kind: string | null;
  status: string;
  job_id: string | null;
  deduplicated: boolean;
  error_code: string | null;
  error_message: string | null;
  documents: DocumentUploadItem[];
}

export interface ReprocessResponse {
  document_id: string;
  job_id: string;
  attempt: number;
  status: string;
  mode: "failed_only" | "full";
  overwrite_manual: boolean;
}

export interface LineItem {
  line_index: number;
  description: string | null;
  quantity: string | null;
  unit_price: string | null;
  amount: string | null;
}

export interface LineItemPatchInput {
  description: string | null;
  quantity: string | null;
  unit_price: string | null;
  amount: string | null;
}

export interface ValidationIssue {
  code: string;
  severity: string;
  field: string | null;
  message: string;
  expected_value: string | null;
  actual_value: string | null;
  related_record_id: string | null;
}

export interface CrossCheckDiffEntry {
  source?: string | null;
  target?: string | null;
  delta?: string | null;
  [key: string]: unknown;
}

export interface CrossCheck {
  id: string;
  check_kind: string;
  match_tier: string;
  match_confidence: string;
  outcome: string;
  counterpart_record_id: string;
  counterpart_label: string | null;
  diff: Record<string, CrossCheckDiffEntry>;
}

export interface RecordRevision {
  id: number;
  changed_fields: Record<string, { old?: unknown; new?: unknown }>;
  note: string | null;
  created_at: string;
}

export interface ExtractedRecord {
  id: string;
  source_file_id: string;
  original_filename: string;
  segment_index: number;
  source_kind: string;
  page_start: number | null;
  page_end: number | null;
  sheet_name: string | null;
  row_number: number | null;
  document_type: string;
  extraction_mode: string;
  extraction_status: string;
  validation_status: string;
  needs_review: boolean;
  is_manually_corrected: boolean;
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
  validation_issues: ValidationIssue[];
  cross_checks: CrossCheck[];
  revisions: RecordRevision[];
  events: ProcessingEvent[];
  raw_text: string;
  created_at: string;
  updated_at: string;
}

export interface RecordListResponse {
  total: number;
  limit: number;
  offset: number;
  items: ExtractedRecord[];
}

export interface RecordPatchPayload {
  document_type?: "invoice" | "receipt";
  invoice_number?: string | null;
  invoice_date?: string | null;
  invoice_date_raw?: string | null;
  supplier_name?: string | null;
  customer_name?: string | null;
  currency?: string | null;
  subtotal?: string | null;
  tax?: string | null;
  discount?: string | null;
  shipping?: string | null;
  total?: string | null;
  line_items?: LineItemPatchInput[];
  note?: string | null;
}

export interface SearchHit {
  record_id: string;
  source_file_id: string;
  original_filename: string;
  score: number;
  keyword_score: number | null;
  semantic_score: number | null;
  document_type: string;
  source_kind: string;
  extraction_status: string;
  validation_status: string;
  needs_review: boolean;
  is_manually_corrected: boolean;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  currency: string | null;
  total: string | null;
  snippet: string;
}

export interface SearchResponse {
  query: string;
  mode: "hybrid" | "keyword" | "semantic";
  effective_mode: "hybrid" | "keyword" | "semantic";
  total: number;
  limit: number;
  offset: number;
  items: SearchHit[];
}

export interface RecordFilterQuery {
  file_id?: string;
  document_type?: string;
  source_kind?: string;
  status?: string;
  needs_review?: boolean;
  issue_code?: string;
  crosscheck_outcome?: string;
  supplier?: string;
  invoice_number?: string;
  currency?: string;
  date_from?: string;
  date_to?: string;
  min_total?: string;
  max_total?: string;
  limit?: number;
  offset?: number;
}

export interface SearchFilterQuery extends RecordFilterQuery {
  q: string;
  mode: "hybrid" | "keyword" | "semantic";
}
