import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Account } from "../api/accounts";
import type { Loan, LoanReconciliation } from "../api/loans";
import { BOOKKEEPER, VIEWER, renderSignedInAs } from "../test/signedInAs";
import { LoanReconciliationsSection } from "./LoanReconciliationsSection";

const audit = { created_at: "2026-04-01T00:00:00Z", updated_at: "2026-04-01T00:00:00Z" };

const accounts: Account[] = [
  { id: 2, name: "Mortgage - 12 Elm St", type: "liability", is_active: true, ...audit } as Account,
  { id: 3, name: "Mortgage interest", type: "expense", is_active: true, ...audit } as Account,
  { id: 5, name: "Bank fees", type: "expense", is_active: true, ...audit } as Account,
  { id: 6, name: "Old fees", type: "expense", is_active: false, ...audit } as Account,
];

function reconciliation(over: Partial<LoanReconciliation>): LoanReconciliation {
  return {
    id: 1, reconciled_on: "2026-01-15", lender_balance: "100000.00", adjustment_amount: "0.00",
    adjustment_account_id: null, adjustment_account_name: null, adjustment_entry_id: null, ...audit, ...over,
  };
}

const opening = reconciliation({});
const march = reconciliation({
  id: 2, reconciled_on: "2026-03-15", lender_balance: "100372.19", adjustment_amount: "25.00",
  adjustment_account_id: 3, adjustment_account_name: "Mortgage interest", adjustment_entry_id: 40,
});

function loan(reconciliations: LoanReconciliation[]): Loan {
  return {
    id: 1, name: "Elm St mortgage", liability_account_id: 2, interest_account_id: 3,
    interest_account_name: "Mortgage interest", reconciliations,
  } as Loan;
}

interface Call { method: string; path: string; body: unknown }

function mockApi(respond: (call: Call) => Response) {
  const calls: Call[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = new URL(String(input), "http://test");
    const call = {
      method: init?.method ?? "GET",
      path: url.pathname.replace(/^.*?\/loans/, "/loans"),
      body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined,
    };
    calls.push(call);
    return respond(call);
  });
  return calls;
}

function show(permissions: string[], l: Loan, onChanged = vi.fn(), onAccountCreated?: (a: Account) => void) {
  renderSignedInAs(
    permissions,
    <LoanReconciliationsSection loan={l} accounts={accounts} onChanged={onChanged} onAccountCreated={onAccountCreated} />,
  );
  return onChanged;
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Loan reconciliations section", () => {
  it("lists each reconciliation's date, lender balance and adjustment", () => {
    show(VIEWER, loan([opening, march]));
    const table = screen.getByRole("table", { name: "Loan reconciliations" });
    const row = within(table).getByText("2026-03-15").closest("tr")!;
    expect(within(row).getByText("100,372.19")).toBeInTheDocument();
    expect(within(row).getByText("25.00")).toBeInTheDocument();
    expect(within(row).getByText("Mortgage interest")).toBeInTheDocument();
    const first = within(table).getByText("2026-01-15").closest("tr")!;
    expect(within(first).getByText("Opening")).toBeInTheDocument();
  });

  it("hides the add form and remove buttons without loans:manage", () => {
    show(VIEWER, loan([opening, march]));
    expect(screen.queryByRole("button", { name: "Reconcile" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Lender balance")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Remove reconciliation/ })).not.toBeInTheDocument();
  });

  it("offers to remove only the latest reconciliation, never the opening one", () => {
    show(BOOKKEEPER, loan([opening, march]));
    expect(screen.getByRole("button", { name: "Remove reconciliation 2026-03-15" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove reconciliation 2026-01-15" })).not.toBeInTheDocument();
  });

  it("offers no removal of a paid-out Loan's closing reconciliation", () => {
    const closing = reconciliation({ id: 3, reconciled_on: "2026-04-01", lender_balance: "0.00" });
    show(BOOKKEEPER, { ...loan([opening, closing]), payout_date: "2026-04-01" });
    expect(screen.queryByRole("button", { name: /Remove reconciliation/ })).not.toBeInTheDocument();
  });

  it("offers no removal when only the opening reconciliation exists", () => {
    show(BOOKKEEPER, loan([opening]));
    expect(screen.queryByRole("button", { name: /Remove reconciliation/ })).not.toBeInTheDocument();
  });

  it("records a reconciliation against interest expense by default and hands back the updated Loan", async () => {
    const updated = loan([opening, march]);
    const calls = mockApi(() => Response.json(updated, { status: 201 }));
    const onChanged = show(BOOKKEEPER, loan([opening]));
    await userEvent.type(screen.getByLabelText("Statement date"), "2026-03-15");
    await userEvent.type(screen.getByLabelText("Lender balance"), "100372.19");
    expect(screen.getByLabelText("Adjustment account")).toHaveDisplayValue("Mortgage interest (interest expense)");
    expect(screen.queryByRole("option", { name: "Mortgage - 12 Elm St" })).not.toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Old fees" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Reconcile" }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledWith(updated));
    expect(calls).toEqual([{
      method: "POST", path: "/loans/1/reconciliations",
      body: { reconciled_on: "2026-03-15", lender_balance: "100372.19" },
    }]);
  });

  it("records a reconciliation with Ctrl+S", async () => {
    const calls = mockApi(() => Response.json(loan([opening, march]), { status: 201 }));
    show(BOOKKEEPER, loan([opening]));
    await userEvent.type(screen.getByLabelText("Statement date"), "2026-03-15");
    await userEvent.type(screen.getByLabelText("Lender balance"), "100372.19");
    await userEvent.keyboard("{Control>}s{/Control}");
    await waitFor(() => expect(calls).toHaveLength(1));
  });

  it("records a reconciliation against a chosen adjustment account", async () => {
    const calls = mockApi(() => Response.json(loan([opening, march]), { status: 201 }));
    show(BOOKKEEPER, loan([opening]));
    await userEvent.type(screen.getByLabelText("Statement date"), "2026-03-15");
    await userEvent.type(screen.getByLabelText("Lender balance"), "100372.19");
    await userEvent.selectOptions(screen.getByLabelText("Adjustment account"), "Bank fees");
    await userEvent.click(screen.getByRole("button", { name: "Reconcile" }));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0].body).toEqual({ reconciled_on: "2026-03-15", lender_balance: "100372.19", adjustment_account_id: 5 });
  });

  it("shows why a reconciliation was refused", async () => {
    mockApi(() => Response.json(
      { detail: 'Loan "Elm St mortgage" is already reconciled to 2026-03-15' }, { status: 422 },
    ));
    const onChanged = show(BOOKKEEPER, loan([opening, march]));
    await userEvent.type(screen.getByLabelText("Statement date"), "2026-03-01");
    await userEvent.type(screen.getByLabelText("Lender balance"), "1.00");
    await userEvent.click(screen.getByRole("button", { name: "Reconcile" }));
    expect(await screen.findByText(/already reconciled to 2026-03-15/)).toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("removes the latest reconciliation after confirming and hands back the reloaded Loan", async () => {
    const reloaded = loan([opening]);
    const calls = mockApi((c) => (c.method === "DELETE" ? new Response(null, { status: 204 }) : Response.json(reloaded)));
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const onChanged = show(BOOKKEEPER, loan([opening, march]));
    await userEvent.click(screen.getByRole("button", { name: "Remove reconciliation 2026-03-15" }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledWith(reloaded));
    expect(calls.map((c) => `${c.method} ${c.path}`)).toEqual([
      "DELETE /loans/1/reconciliations/2",
      "GET /loans/1",
    ]);
  });
});

describe("Reconcile: new adjustment account", () => {
  it("creates the account first, then reconciles with its id", async () => {
    const user = userEvent.setup();
    const calls = mockApi((call) =>
      call.path.includes("/loans")
        ? Response.json(loan([opening]))
        : Response.json({ id: 77, name: "Lender fees", type: "expense", is_active: true }, { status: 201 }),
    );
    const onChanged = show(BOOKKEEPER, loan([opening]));
    await user.type(screen.getByLabelText("Statement date"), "2026-03-15");
    await user.type(screen.getByLabelText("Lender balance"), "100000.00");
    await user.selectOptions(screen.getByLabelText("Adjustment account"), "New account…");
    await user.type(screen.getByLabelText("New adjustment account name"), "Lender fees");
    await user.click(screen.getByRole("button", { name: "Reconcile" }));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(calls[0].body).toEqual({ name: "Lender fees", type: "expense", is_active: true });
    expect(calls[1].body).toMatchObject({ adjustment_account_id: 77 });
  });

  it("tells the app about the account it created, so account lists refresh", async () => {
    const user = userEvent.setup();
    const made = { id: 77, name: "Lender fees", type: "expense", is_active: true };
    mockApi((call) => (call.path.includes("/loans") ? Response.json(loan([opening])) : Response.json(made, { status: 201 })));
    const onAccountCreated = vi.fn();
    const onChanged = show(BOOKKEEPER, loan([opening]), vi.fn(), onAccountCreated);
    await user.type(screen.getByLabelText("Statement date"), "2026-03-15");
    await user.type(screen.getByLabelText("Lender balance"), "100000.00");
    await user.selectOptions(screen.getByLabelText("Adjustment account"), "New account…");
    await user.type(screen.getByLabelText("New adjustment account name"), "Lender fees");
    await user.click(screen.getByRole("button", { name: "Reconcile" }));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(onAccountCreated).toHaveBeenCalledTimes(1);
    expect(onAccountCreated).toHaveBeenCalledWith(made);
  });

  it("doesn't offer a new account without accounts:create", () => {
    show(BOOKKEEPER.filter((p) => p !== "accounts:create"), loan([opening]));
    expect(screen.queryByRole("option", { name: "New account…" })).not.toBeInTheDocument();
  });
});
