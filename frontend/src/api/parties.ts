import type { AuditFields } from "./audit";
import { apiFetch } from "./http";
import { getApiBase } from "./baseUrl";
import { readApiErrorMessage } from "./errors";

export type PartyRole = "customer" | "vendor" | "both" | "other";

export interface Party extends AuditFields {
  id: number;
  name: string;
  role: PartyRole;
  is_active: boolean;
  subtype?: string | null;
  match_patterns: string[];
  default_revenue_account_id?: number | null;
  default_expense_account_id?: number | null;
  default_revenue_account_name?: string | null;
  default_expense_account_name?: string | null;
  created_at: string;
  updated_at: string;
}

export interface PartyCreateInput {
  name: string;
  role: PartyRole;
  is_active: boolean;
  subtype?: string | null;
  match_patterns?: string[];
  default_revenue_account_id?: number | null;
  default_expense_account_id?: number | null;
}

export interface PartyUpdateInput {
  name?: string;
  role?: PartyRole;
  is_active?: boolean;
  subtype?: string | null;
  match_patterns?: string[];
  default_revenue_account_id?: number | null;
  default_expense_account_id?: number | null;
}

export type PartyActiveFilter = "active" | "inactive" | "all";

export interface PartyListParams {
  name?: string;
  is_active?: boolean;
  roles?: PartyRole[];
  subtypes?: string[];
  sort?: string[];
}

export async function listParties(): Promise<Party[]> {
  return listPartiesRegister();
}

export async function listPartiesRegister(params: PartyListParams = {}): Promise<Party[]> {
  const search = new URLSearchParams();
  if (params.name != null && params.name.trim()) {
    search.set("name", params.name.trim());
  }
  if (params.is_active !== undefined) {
    search.set("is_active", String(params.is_active));
  }
  if (params.roles) {
    for (const role of params.roles) {
      search.append("roles", role);
    }
  }
  if (params.subtypes) {
    for (const subtype of params.subtypes) {
      search.append("subtypes", subtype);
    }
  }
  if (params.sort) {
    for (const token of params.sort) {
      search.append("sort", token);
    }
  }
  const query = search.toString();
  const url = query ? `${getApiBase()}/parties?${query}` : `${getApiBase()}/parties`;
  const response = await apiFetch(url);
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  const data: unknown = await response.json();
  if (!Array.isArray(data)) {
    return [];
  }
  return data.map((row) => normalizeParty(row as Record<string, unknown>));
}

function normalizeParty(row: Record<string, unknown>): Party {
  const mp = row.match_patterns;
  const patterns = Array.isArray(mp) ? mp.map((x) => String(x)) : [];
  return {
    id: Number(row.id),
    name: String(row.name),
    role: row.role as PartyRole,
    is_active: Boolean(row.is_active),
    subtype: row.subtype == null ? null : String(row.subtype),
    match_patterns: patterns,
    default_revenue_account_id:
      row.default_revenue_account_id == null ? null : Number(row.default_revenue_account_id),
    default_expense_account_id:
      row.default_expense_account_id == null ? null : Number(row.default_expense_account_id),
    default_revenue_account_name:
      row.default_revenue_account_name == null ? null : String(row.default_revenue_account_name),
    default_expense_account_name:
      row.default_expense_account_name == null ? null : String(row.default_expense_account_name),
    created_at: String(row.created_at),
    updated_at: String(row.updated_at),
    created_by: row.created_by == null ? undefined : String(row.created_by),
    created_via: row.created_via == null ? null : String(row.created_via),
    updated_by: row.updated_by == null ? undefined : String(row.updated_by),
    updated_via: row.updated_via == null ? null : String(row.updated_via),
  };
}

export async function listPartySubtypeSuggestions(): Promise<string[]> {
  const response = await apiFetch(`${getApiBase()}/parties/subtype-suggestions`);
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  const data: unknown = await response.json();
  if (!Array.isArray(data)) {
    return [];
  }
  return data.map((x) => String(x));
}

export async function createParty(payload: PartyCreateInput): Promise<Party> {
  const response = await apiFetch(`${getApiBase()}/parties`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      ...payload,
      match_patterns: payload.match_patterns ?? [],
    }),
  });
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  return normalizeParty((await response.json()) as Record<string, unknown>);
}

export async function updateParty(partyId: number, payload: PartyUpdateInput): Promise<Party> {
  const response = await apiFetch(`${getApiBase()}/parties/${partyId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  return normalizeParty((await response.json()) as Record<string, unknown>);
}
