import type { AuditFields } from "./audit";
import { apiFetch } from "./http";
import { getApiBase } from "./baseUrl";
import { readApiErrorMessage } from "./errors";

export type AccountType = "asset" | "liability" | "equity" | "revenue" | "expense" | "suspense";

export interface Account extends AuditFields {
  id: number;
  name: string;
  type: AccountType;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface CreateAccountInput {
  name: string;
  type: AccountType;
  is_active: boolean;
}

export interface UpdateAccountInput {
  name?: string;
  is_active?: boolean;
  type?: AccountType;
}

export async function listAccounts(): Promise<Account[]> {
  const response = await apiFetch(`${getApiBase()}/accounts`);
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  return response.json();
}

export async function createAccount(payload: CreateAccountInput): Promise<Account> {
  const response = await apiFetch(`${getApiBase()}/accounts`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });

  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }

  return response.json();
}

export async function updateAccount(id: number, payload: UpdateAccountInput): Promise<Account> {
  const response = await apiFetch(`${getApiBase()}/accounts/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });

  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }

  return response.json();
}
