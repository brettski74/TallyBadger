import { apiFetch } from "./http";
import { getApiBase } from "./baseUrl";
import { readApiErrorMessage } from "./errors";

export type AccrualDirection = "revenue" | "expense";
export type AccrualFrequency = "weekly" | "monthly_day" | "yearly";
export type AccrualPlanSettlementStatus =
  | "any"
  | "unsettled"
  | "open"
  | "partially_settled"
  | "settled";

export interface AccrualPlan {
  id: number;
  name: string;
  direction: AccrualDirection;
  party_id: number;
  target_account_id: number;
  frequency: AccrualFrequency;
  start_date: string;
  end_date: string;
  amount: string;
  summary_template: string;
  description_template: string | null;
  day_of_week: number | null;
  day_of_month: number | null;
  month_of_year: number | null;
  business_day_adjust: boolean;
  created_at: string;
  updated_at: string;
  has_settlement_allocations?: boolean;
}

export type ObligationStatus = "open" | "settled" | "reconciled";

export interface AccrualObligation {
  id: number;
  party_id: number;
  accrual_plan_id: number | null;
  source_entry_id: number | null;
  source_entry_date: string | null;
  source_entry_summary: string | null;
  source_line_id: number | null;
  obligation_type: string;
  status: ObligationStatus;
  original_amount: string;
  open_amount: string;
  due_date: string | null;
  created_at: string;
  updated_at: string;
}

export interface AccrualPlanScanWrite {
  party_id: number;
  target_account_id: number;
  amount: string;
  bill_date: string;
  due_date?: string | null;
  direction?: AccrualDirection;
  summary: string;
  external_reference?: string | null;
}

export interface AccrualPlanScanResult {
  plan: AccrualPlan;
  obligation: AccrualObligation;
  attachment: {
    id: number;
    summary: string;
    external_reference: string | null;
    mime_type: string;
    original_filename: string | null;
    created_at: string;
    updated_at: string;
  };
  source_entry_id: number;
}

export interface AccrualPlanSummaryRollups {
  total_original_accrued: string;
  total_settled_to_date: string;
  past_due: string;
  not_yet_due: string;
  unearned: string;
  prepaid: string;
}

export interface AccrualPlanDetailResponse {
  plan: AccrualPlan;
  obligations: AccrualObligation[];
  summary: AccrualPlanSummaryRollups;
}

export interface AccrualPlanWrite {
  name: string;
  direction: AccrualDirection;
  party_id: number;
  target_account_id: number;
  frequency: AccrualFrequency;
  start_date: string;
  end_date: string;
  amount: string;
  summary_template: string;
  description_template: string | null;
  day_of_week?: number;
  day_of_month?: number;
  month_of_year?: number;
  business_day_adjust: boolean;
}

export interface AccrualPreviewItem {
  entry_date: string;
  summary: string;
  description: string | null;
  lines: Array<{ account_id: number; party_id: number | null; amount: string }>;
}

export interface AccrualPlanListFilterOptions {
  party_ids: number[];
  target_account_ids: number[];
}

export interface AccrualPlanListResponse {
  plans: AccrualPlan[];
  filter_options?: AccrualPlanListFilterOptions;
}

export interface AccrualPlanListParams {
  party_ids?: number[];
  target_account_ids?: number[];
  from_date?: string;
  to_date?: string;
  name?: string;
  settlement_status?: AccrualPlanSettlementStatus;
  include_filter_options?: boolean;
}

function appendIdList(search: URLSearchParams, key: string, ids: number[] | undefined): void {
  if (!ids?.length) {
    return;
  }
  for (const id of ids) {
    search.append(key, String(id));
  }
}

export async function listAccrualPlans(
  params: AccrualPlanListParams = {},
): Promise<AccrualPlanListResponse> {
  const search = new URLSearchParams();
  appendIdList(search, "party_ids", params.party_ids);
  appendIdList(search, "target_account_ids", params.target_account_ids);
  if (params.from_date) {
    search.set("from_date", params.from_date);
  }
  if (params.to_date) {
    search.set("to_date", params.to_date);
  }
  if (params.name?.trim()) {
    search.set("name", params.name.trim());
  }
  if (params.settlement_status) {
    search.set("settlement_status", params.settlement_status);
  }
  if (params.include_filter_options) {
    search.set("include_filter_options", "true");
  }
  const query = search.toString();
  const url = query ? `${getApiBase()}/accrual-plans?${query}` : `${getApiBase()}/accrual-plans`;
  const response = await apiFetch(url);
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  return response.json() as Promise<AccrualPlanListResponse>;
}

export async function previewAccrualPlan(payload: AccrualPlanWrite): Promise<AccrualPreviewItem[]> {
  const response = await apiFetch(`${getApiBase()}/accrual-plans/preview`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  return response.json();
}

export async function scanAccrualPlan(payload: AccrualPlanScanWrite): Promise<AccrualPlanScanResult> {
  const response = await apiFetch(`${getApiBase()}/accrual-plans/scan`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  return response.json() as Promise<AccrualPlanScanResult>;
}

export async function createAccrualPlan(payload: AccrualPlanWrite): Promise<AccrualPlan> {
  const response = await apiFetch(`${getApiBase()}/accrual-plans`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  return response.json();
}

export async function getAccrualPlanDetail(planId: number): Promise<AccrualPlanDetailResponse> {
  const response = await apiFetch(`${getApiBase()}/accrual-plans/${planId}`);
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  return response.json() as Promise<AccrualPlanDetailResponse>;
}

export async function updateAccrualPlan(planId: number, payload: AccrualPlanWrite): Promise<AccrualPlan> {
  const response = await apiFetch(`${getApiBase()}/accrual-plans/${planId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  return response.json();
}

export async function cancelAccrualPlan(planId: number): Promise<void> {
  const response = await apiFetch(`${getApiBase()}/accrual-plans/${planId}`, {
    method: "DELETE",
  });
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
}
