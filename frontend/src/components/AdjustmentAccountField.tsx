import { useRef, useState } from "react";

import { type Account, type AccountType, createAccount } from "../api/accounts";
import { useCan } from "../auth/permissions";

/** The select's value for "New account…". */
export const NEW_ACCOUNT = "new";

const TYPES: { value: AccountType; label: string }[] = [
  { value: "asset", label: "Asset" },
  { value: "liability", label: "Liability" },
  { value: "equity", label: "Equity" },
  { value: "revenue", label: "Revenue" },
  { value: "expense", label: "Expense" },
];

/**
 * The state behind an adjustment account choice: an existing account, nothing (the form's default),
 * or a new account to be created when the form is submitted.
 * `onAccountCreated` hands the created account to the app's shared accounts list. `resolve()` creates the new account
 * (once, even if the Loan request that follows fails and is retried) and gives the id to send.
 */
export function useAdjustmentAccount(defaultType: AccountType, onAccountCreated?: (account: Account) => void) {
  const [choice, setChoice] = useState("");
  const [newName, setNewName] = useState("");
  const [newType, setNewType] = useState<AccountType>(defaultType);
  const created = useRef<{ key: string; id: number } | null>(null);

  const isNew = choice === NEW_ACCOUNT;
  /** Something is chosen, and a new account has a name. */
  const complete = choice !== "" && (!isNew || newName.trim() !== "");

  async function resolve(): Promise<number | undefined> {
    if (!isNew) return choice ? Number(choice) : undefined;
    const key = `${newType}:${newName.trim()}`;
    if (created.current?.key !== key) {
      let account: Account;
      try {
        account = await createAccount({ name: newName.trim(), type: newType, is_active: true });
      } catch (err) {
        const reason = err instanceof Error ? err.message : "unknown error";
        throw new Error(`Could not create the account "${newName.trim()}": ${reason}`);
      }
      created.current = { key, id: account.id };
      // Tell the app, so its accounts list (and every other account picker) has the new account.
      onAccountCreated?.(account);
    }
    return created.current.id;
  }

  function reset() {
    setChoice("");
    setNewName("");
    setNewType(defaultType);
    created.current = null;
  }

  return { choice, setChoice, newName, setNewName, newType, setNewType, isNew, complete, resolve, reset };
}

interface Props {
  label: string;
  state: ReturnType<typeof useAdjustmentAccount>;
  accounts: Account[];
  /** The text of the option that means "no choice" (the form's default, or "Select…"). */
  emptyLabel: string;
}

/**
 * A select of accounts to absorb a difference, with a "New account…" option (for Users who can
 * create accounts) that reveals a name and type for the account to create.
 */
export function AdjustmentAccountField({ label, state, accounts, emptyLabel }: Props) {
  const canCreate = useCan()("accounts:create");
  return (
    <>
      <label>
        {label}
        <select value={state.choice} onChange={(e) => state.setChoice(e.target.value)}>
          <option value="">{emptyLabel}</option>
          {accounts.map((a) => (
            <option key={a.id} value={a.id}>
              {a.name}
            </option>
          ))}
          {canCreate && <option value={NEW_ACCOUNT}>New account…</option>}
        </select>
      </label>
      {canCreate && state.isNew && (
        <>
          <label>
            New adjustment account name
            <input required value={state.newName} onChange={(e) => state.setNewName(e.target.value)} />
          </label>
          <label>
            New adjustment account type
            <select value={state.newType} onChange={(e) => state.setNewType(e.target.value as AccountType)}>
              {TYPES.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </select>
          </label>
        </>
      )}
    </>
  );
}
