import type { AuditFields } from "./audit";
import { apiFetch } from "./http";
import { getApiBase } from "./baseUrl";
import { readApiErrorMessage } from "./errors";

export type CaptureStatus = "pending_review" | "posted" | "discarded";
export type CapturePaymentKind = "unpaid" | "card_or_transfer" | "cash";

export interface DuplicateMatch {
  journal_entry_id: number;
  obligation_id: number | null;
  entry_date: string;
  amount: string;
  summary: string;
}

export interface ReviewReason {
  code: string;
  message: string;
  matches?: DuplicateMatch[];
}

export interface CaptureOut extends AuditFields {
  id: number;
  client_id: string;
  status: CaptureStatus;
  review_reasons: ReviewReason[];
  party_id: number | null;
  party_name: string | null;
  expense_account_id: number;
  amount: string;
  bill_date: string;
  due_date: string | null;
  summary: string;
  external_reference: string | null;
  payment_kind: CapturePaymentKind;
  cash_account_id: number | null;
  captured_at: string;
  mime_type: string;
  page_count: number | null;
  has_document: boolean;
  accrual_plan_id: number | null;
  journal_entry_id: number | null;
  settlement_entry_id: number | null;
  merged_entry_id: number | null;
  uploaded_by: string;
  uploaded_via: string | null;
  discard_reason: string | null;
  reviewed_by: string | null;
  reviewed_via: string | null;
}

export interface CaptureDetailOut extends CaptureOut {
  duplicate_matches: DuplicateMatch[];
}

export interface CaptureList {
  captures: CaptureOut[];
  pending_count: number;
}

/** The details a reviewer corrects (`PATCH /captures/{id}`); omitted fields stay as they are. */
export interface CaptureUpdateInput {
  party_id?: number | null;
  party_name?: string | null;
  expense_account_id?: number;
  amount?: string;
  bill_date?: string;
  due_date?: string | null;
  summary?: string;
  external_reference?: string | null;
  payment_kind?: CapturePaymentKind;
  cash_account_id?: number | null;
}

async function json<T>(response: Response): Promise<T> {
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  return (await response.json()) as T;
}

function send(path: string, method: string, body?: unknown): Promise<Response> {
  return apiFetch(`${getApiBase()}/captures${path}`, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

export async function listCaptures(status?: CaptureStatus, limit?: number): Promise<CaptureList> {
  const search = new URLSearchParams();
  if (status) search.set("status", status);
  if (limit) search.set("limit", String(limit));
  const query = search.toString();
  const data = await json<Partial<CaptureList>>(
    await apiFetch(`${getApiBase()}/captures${query ? `?${query}` : ""}`),
  );
  return { captures: data.captures ?? [], pending_count: data.pending_count ?? 0 };
}

export async function getCapture(id: number): Promise<CaptureDetailOut> {
  return json(await apiFetch(`${getApiBase()}/captures/${id}`));
}

export async function fetchCaptureDocument(id: number): Promise<Blob> {
  const response = await apiFetch(`${getApiBase()}/captures/${id}/document`);
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  return response.blob();
}

export async function updateCapture(id: number, changes: CaptureUpdateInput): Promise<CaptureOut> {
  return json(await send(`/${id}`, "PATCH", changes));
}

export async function postCapture(id: number, duplicatesSeen: boolean): Promise<CaptureOut> {
  return json(await send(`/${id}/post`, "POST", { duplicates_seen: duplicatesSeen }));
}

export async function mergeCapture(id: number, journalEntryId: number): Promise<CaptureOut> {
  return json(await send(`/${id}/merge`, "POST", { journal_entry_id: journalEntryId }));
}

export async function discardCapture(id: number, reason?: string): Promise<CaptureOut> {
  return json(await send(`/${id}/discard`, "POST", reason?.trim() ? { reason: reason.trim() } : {}));
}
