export type Role = 'admin' | 'customer';

export type Permission = 'add_bill' | 'pay_bill' | 'unpaid_bills' | 'all_suppliers' | 'pending' | 'reports' | 'receive_payment' | 'customers' | 'add_invoice' | 'bank_reconcile' | 'journal';

export interface User {
  id?: number;
  username: string;
  role: Role;
  full_name: string;
  email?: string | null;
  assigned_companies: string[];
  permissions: string[];
  is_active: boolean;
  must_change_password: boolean;
  created_at?: string | null;
  created_by?: string | null;
}

export interface AuthResponse {
  access_token: string;
  token_type: string;
  role: Role;
  permissions: string[];
  assigned_companies: string[];
  full_name: string;
  username: string;
  must_change_password: boolean;
}

export interface HealthStatus {
  status: string;
  tally_online: boolean;
  tally_host: string;
  tally_port: number;
  environment: string;
}

/** A Tally Prime instance found running on this PC. */
export interface TallyInstance {
  port: number;
  pid: number | null;
  exe: string;
  companies: string[];
}

/** GET/PUT /api/tally/connection */
export interface TallyConnectionStatus {
  host: string;
  port: number;
  online: boolean;
  user_chosen: boolean;
  /** 2+ Tally instances running and none chosen yet: ask the user. */
  needs_choice: boolean;
  instances: TallyInstance[];
  /** Tally running but without a usable XML port (e.g. two Tallys set to the same port). */
  blocked: { pid: number; exe: string }[];
}

export interface DebitLedgerItem {
  name: string;
  group: string;
  balance?: number;
}

export interface MastersData {
  company: string;
  vendors: string[];
  /** GST number of each ledger that has one */
  gstin?: Record<string, string>;
  items: string[];
  banks: string[];
  /** Bank ledgers that really exist in Tally (Bank Accounts, Bank OD, Bank OCC): use these for "pay from" lists. */
  bank_ledgers?: string[];
  /** Money in each bank / cash ledger as per Tally (negative = overdrawn) */
  bank_balances?: Record<string, number>;
  cash_balances?: Record<string, number>;
  cash_ledgers: string[];
  /** Every ledger in the company (for an entry with no invoice / bill) */
  all_ledgers?: string[];
  /** The Tally group each ledger is under */
  ledger_groups?: Record<string, string>;
  /** Groups an entry with no invoice / bill may go under (includes the company's own) */
  entry_groups?: string[];
  customers?: string[];
  groups?: string[];
  fixed_assets?: string[];
  direct_expenses?: string[];
  indirect_expenses?: string[];
  duties_and_taxes?: string[];
  debit_ledgers?: DebitLedgerItem[];
  /** Set when Tally is offline: these are the ledgers last seen at this time. */
  as_of?: string | null;
}

export interface BillItem {
  company: string;
  vendor: string;
  ref: string;
  date: string;
  amount: number;
  original_amount: number;
  item: string;
  group?: string;
  partially_paid: boolean;
  created_at?: string;
  time?: string;
  /** Saved while Tally was offline; not in Tally yet. */
  pending?: boolean;
  /** Tally Vch No. of the bill (Journal). */
  voucher_no?: string | null;
  due_date?: string | null;
  overdue_days?: number | null;
  days_to_due?: number | null;
  is_opening?: boolean;
  billwise_off?: boolean;
  /** Bills with TDS: the invoice total (`amount` is what is payable after TDS). */
  gross_amount?: number | null;
  tds_amount?: number | null;
  tds_section?: string | null;
  tds_outcome?: string | null;
  gst_amount?: number | null;
  /** a bill of several lines (items / GST rates); amount before GST per line */
  lines?: { item: string; group: string; amount: number; gst_rate: number; gst_amount?: number | null }[] | null;
}

export interface PagedBillsResponse {
  items: BillItem[];
  total: number;
  page: number;
  pages: number;
  page_size: number;
  total_amount: number;
  as_of?: string | null;
}

export interface SmartSplitInfo {
  bill_amount_cleared: number;
  advance_amount: number;
  advance_ref?: string | null;
}

export interface PaymentResponse {
  success: boolean;
  message: string;
  voucher_no?: string | null;
  smart_split: SmartSplitInfo;
  /** Saved while Tally was offline (or its bill is still waiting); posted later. */
  queued?: boolean;
  pending_id?: string | null;
  vch_type?: string | null;
  folder?: string | null;
  tally_id?: string | null;
}

export interface PaymentDisbursementDetail {
  voucher_no: string;
  date: string;
  amount: number;
  instrument: string;
  bank_account?: string | null;
  reference?: string | null;
  narration?: string | null;
  /** Payment / Receipt, or Debit Note / Credit Note (a return: settles the bill but is not money) */
  voucher_type?: string;
  is_note?: boolean;
  /** Tally's id of the voucher; TallyFlow only ever changes or deletes a voucher by it */
  master_id?: string;
  can_delete?: boolean;
  /** a plain payment against one bill: date, amount, mode, bank and UTR can be changed */
  can_edit?: boolean;
  edit?: { account: string; mode: string; instrument_ref: string; instrument_date: string; against: string } | null;
}

export interface BillJourneyItem {
  bill_id: string;
  voucher_no: string;
  voucher_type: string;
  bill_date: string;
  bill_ref?: string | null;
  item_description: string;
  bill_amount: number;
  paid_amount: number;
  balance_amount: number;
  status: 'SETTLED' | 'PARTIALLY_PAID' | 'UNPAID';
  settled_date?: string | null;
  settlement_days?: number | null;
  payments: PaymentDisbursementDetail[];
  /** opening-balance bill, entered in the ledger in Tally */
  is_opening?: boolean;
}

export interface VendorStatementItem {
  date: string;
  voucher_type: string;
  voucher_no: string;
  reference: string;
  amount: number;
  instrument: string;
}

export interface VendorStatementResponse {
  company: string;
  vendor: string;
  total_paid: number;
  total_notes?: number;
  billwise_off?: boolean;
  total_bills?: number;
  closing_balance?: number;
  invoices?: BillJourneyItem[];
  unlinked_payments?: PaymentDisbursementDetail[];
  vouchers: VendorStatementItem[];
}

export interface AuditLogItem {
  log_id: string;
  timestamp: string;
  username: string;
  role: string;
  action: string;
  company: string;
  target_ref?: string | null;
  diff_summary?: string | null;
  status: string;
}

export interface PagedAuditLogsResponse {
  items: AuditLogItem[];
  total: number;
  page: number;
  pages: number;
  page_size: number;
}

// ---- Saved while Tally was offline (Pending screen) ----
export type PendingStatus = 'waiting' | 'posting' | 'posted' | 'failed' | 'cancelled';

export interface PendingEntry {
  id: string;
  tag: string;
  kind: 'bill' | 'payment' | 'invoice' | 'receipt';
  company: string;
  status: PendingStatus;
  error?: string | null;
  attempts: number;
  vendor: string;
  ref: string;
  date: string;
  amount: number;
  item?: string | null;
  payment_mode?: string | null;
  payload: Record<string, any>;
  tally: string;
  created_by: string;
  created_at?: string | null;
  posted_at?: string | null;
  posted_by?: string | null;
  result_message?: string | null;
}

export interface PendingSummary {
  waiting: number;
  failed: number;
  total_open: number;
  tally_online: boolean;
}

export interface PendingPostResult {
  posted: number;
  failed: number;
  remaining: number;
  stopped_offline: boolean;
  results: PendingEntry[];
}

// ---------------------------------------------------------------- TDS (Income-tax Act 2025, section 393)
export type TdsThresholdType = 'PER_PAYMENT' | 'ANNUAL' | 'PER_PAYMENT_OR_ANNUAL' | 'PER_MONTH' | 'EXCESS_ONLY' | 'NIL';
export type TdsSchedule = '393(1)' | '393(2)' | '393(3)' | 'EXEMPT';

export interface TdsSectionRow {
  id: number;
  schedule: TdsSchedule;
  schedule_label: string;
  serial: string;
  category: string;
  label: string;
  nature: string;
  payer_payee: string;
  rate_type: 'FIXED' | 'IN_FORCE' | 'CUSTOM';
  rate: number | null;
  no_pan_rate: number | null;
  threshold_type: TdsThresholdType;
  threshold_single: number | null;
  threshold_annual: number | null;
  threshold_text: string;
  notes: string;
  review_note: string;
  tally_ledger: string;
  company_switch: string | null;
  show_common: boolean;
  hidden: boolean;
  is_custom: boolean;
  active: boolean;
  ca_verified: boolean;
  sort_order: number;
  updated_at: string | null;
  updated_by: string | null;
}

export interface TdsSectionsResponse {
  schedules: { key: TdsSchedule; label: string }[];
  threshold_types: TdsThresholdType[];
  sections: TdsSectionRow[];
}

export interface TdsSettings {
  company: string;
  enabled: boolean;
  rounding: 'rupee' | 'paise';
  goods_buyer: boolean;
  catch_up: boolean;
  default_choice: 'ask' | 'yes' | 'no';
}

export interface SupplierTaxRow {
  supplier: string;
  pan: string;
  pan_status: 'missing' | 'invalid' | 'valid';
  pan_message: string;
  pan_holder: string;
  deductee_type: 'INDIVIDUAL_HUF' | 'COMPANY_FIRM_OTHER' | null;
  deductee_label: string;
  default_section_id: number | null;
  tds_default: '' | 'yes' | 'no';
  cert_no: string | null;
  cert_rate: number | null;
  cert_from: string | null;
  cert_to: string | null;
  declaration_type: string | null;
  declaration_valid_to: string | null;
  same_pan_as: string[];
  updated_at: string | null;
  updated_by: string | null;
  has_profile: boolean;
  in_tally: boolean;
  tally_saved?: boolean;
  tally_note?: string;
}

export interface SupplierTaxResponse {
  company: string;
  enabled: boolean;
  as_of: string | null;
  tally_known: boolean;
  suppliers: SupplierTaxRow[];
  missing_pan: number;
}

// ---------------------------------------------------------------- TDS reports
export interface TdsReportRow {
  id: string; date: string; vch_type: string; vch_no: string; supplier: string; pan: string; group_key: string; invoice_no: string;
  gross: number; gst: number; base: number; section: string; nature: string; rate: number; rate_source: string;
  outcome: 'DEDUCTED' | 'BELOW_THRESHOLD' | 'EXEMPT' | 'NOT_APPLICABLE'; outcome_label: string; reason: string; tds: number; net: number;
  ytd_before: number; ytd_after: number; created_by: string; posted_at: string; status: string; is_override: boolean; override_reason: string;
  incomplete: boolean; pending: boolean;
}
export interface TdsReportPan {
  key: string; pan: string; pan_status: 'valid' | 'missing'; suppliers: string[]; deductee: string; bills: number; with_tds: number; without_tds: number;
  gross: number; base_paid: number; tds: number; status: string; cert: 'valid' | 'expired' | 'none'; cert_to: string; overrides: number;
}
export interface TdsReport {
  company: string; tax_year: string; years: string[]; filters: Record<string, string | number>; truncated: boolean; unverified_sections: number;
  summary: { bills: number; tds_total: number; base_deducted: number; with_tds: number; without_tds: number; exceptions: number; by_outcome: Record<string, number> };
  rows: TdsReportRow[]; pans: TdsReportPan[];
  sections: { section: string; month: string; bills: number; base: number; tds: number }[];
  exceptions: { issue: string; date: string; vch: string; supplier: string; pan: string; invoice_no: string; section: string; tds: number; detail: string }[];
  rules: { section: string; category: string; rate_type: string; rate: number | null; no_pan_rate: number | null; threshold_type: string;
           threshold_single: number | null; threshold_annual: number | null; ca_verified: boolean; ledger: string; bills: number; first: string; last: string; changed_since: boolean }[];
}
