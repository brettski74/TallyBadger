import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Account } from "../api/accounts";
import type { Loan } from "../api/loans";
import { BOOKKEEPER, VIEWER, renderSignedInAs } from "../test/signedInAs";
import { LoanPayOut } from "./LoanPayOut";

const audit = { created_at: "2026-04-01T00:00:00Z", updated_at: "2026-04-01T00:00:00Z" };

const accounts: Account[] = [
  { id: 2, name: "Mortgage - 12 Elm St", type: "liability", is_active: true, ...audit } as Account,
  { id: 3, name: "Mortgage interest", type: "expense", is_active: true, ...audit } as Account,
  { id: 5, name: "Prepayment penalties", type: "expense", is_active: true, ...audit } as Account,
  { id: 6, name: "Chequing", type: "asset", is_active: true, ...audit } as Account,
  { id: 7, name: "Old fees", type: "expense", is_active: false, ...audit } as Account,
];

function loan(over: Partial<Loan> = {}): Loan {
  return {
    id: 1, name: "Elm St mortgage", status: "active", liability_account_id: 2, interest_account_id: 3,
    interest_account_name: "Mortgage interest", maturity_date: "2031-01-15", payout_date: null, ...over,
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

function show(permissions: string[], l: Loan, onChanged = vi.fn()) {
  renderSignedInAs(permissions, <LoanPayOut loan={l} accounts={accounts} onChanged={onChanged} />);
  return onChanged;
}

async function openDialog() {
  await userEvent.click(screen.getByRole("button", { name: "Pay out…" }));
  return screen.getByRole("dialog", { name: "Pay out Elm St mortgage" });
}

const remaining = {
  detail: {
    code: "payout_remaining_balance",
    message: 'Loan "Elm St mortgage": liability account "Mortgage - 12 Elm St" still owes 101482.29 at 2026-04-01',
    remaining_balance: "101482.29",
  },
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Loan Pay out", () => {
  it("is hidden without loans:manage", () => {
    show(VIEWER, loan());
    expect(screen.queryByRole("button", { name: "Pay out…" })).not.toBeInTheDocument();
  });

  it("is hidden once the Loan is paid out", () => {
    show(BOOKKEEPER, loan({ status: "paid_out", payout_date: "2026-04-01" }));
    expect(screen.queryByRole("button", { name: "Pay out…" })).not.toBeInTheDocument();
  });

  it("is hidden once the Loan is renewed", () => {
    show(BOOKKEEPER, loan({ status: "matured", renewal_loan_id: 9, renewal_loan_name: "Elm St mortgage 2031" }));
    expect(screen.queryByRole("button", { name: "Pay out…" })).not.toBeInTheDocument();
  });

  it("pays out with a penalty charged to a chosen expense account and hands back the Loan", async () => {
    const paidOut = loan({ status: "paid_out", payout_date: "2026-04-01" });
    const calls = mockApi(() => Response.json(paidOut));
    const onChanged = show(BOOKKEEPER, loan());
    const dialog = await openDialog();
    await userEvent.type(within(dialog).getByLabelText("Payout date"), "2026-04-01");
    await userEvent.type(within(dialog).getByLabelText("Prepayment penalty"), "1500.00");
    const penaltyAccount = within(dialog).getByLabelText("Penalty expense account");
    expect(within(penaltyAccount).queryByRole("option", { name: "Chequing" })).not.toBeInTheDocument();
    expect(within(penaltyAccount).queryByRole("option", { name: "Old fees" })).not.toBeInTheDocument();
    await userEvent.selectOptions(penaltyAccount, "Prepayment penalties");
    await userEvent.click(within(dialog).getByRole("button", { name: "Pay out" }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledWith(paidOut));
    expect(calls).toEqual([{
      method: "POST", path: "/loans/1/payout",
      body: { payout_date: "2026-04-01", penalty_amount: "1500.00", penalty_account_id: 5 },
    }]);
  });

  it("pays out with Ctrl+S", async () => {
    const paidOut = loan({ status: "paid_out", payout_date: "2026-04-01" });
    const calls = mockApi(() => Response.json(paidOut));
    const onChanged = show(BOOKKEEPER, loan());
    const dialog = await openDialog();
    await userEvent.type(within(dialog).getByLabelText("Payout date"), "2026-04-01");
    await userEvent.keyboard("{Control>}s{/Control}");
    await waitFor(() => expect(onChanged).toHaveBeenCalledWith(paidOut));
    expect(calls).toEqual([{ method: "POST", path: "/loans/1/payout", body: { payout_date: "2026-04-01" } }]);
  });

  it("shows the remaining balance before anything is adjusted, then pays out against a chosen account", async () => {
    const paidOut = loan({ status: "paid_out", payout_date: "2026-04-01" });
    const calls = mockApi((c) => (
      (c.body as { adjustment_account_id?: number }).adjustment_account_id
        ? Response.json(paidOut)
        : Response.json(remaining, { status: 422 })
    ));
    const onChanged = show(BOOKKEEPER, loan());
    const dialog = await openDialog();
    await userEvent.type(within(dialog).getByLabelText("Payout date"), "2026-04-01");
    await userEvent.click(within(dialog).getByRole("button", { name: "Pay out" }));

    const prompt = await within(dialog).findByRole("group", { name: "Remaining balance" });
    expect(within(prompt).getByText(/101,482\.29 is still owed at 2026-04-01/)).toBeInTheDocument();
    expect(within(prompt).getByText(/payout payment isn't posted yet/)).toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();

    await userEvent.selectOptions(within(prompt).getByLabelText("Account to absorb the remaining balance"), "Chequing");
    await userEvent.click(within(dialog).getByRole("button", { name: "Pay out" }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledWith(paidOut));
    expect(calls.map((c) => c.body)).toEqual([
      { payout_date: "2026-04-01" },
      { payout_date: "2026-04-01", adjustment_account_id: 6 },
    ]);
  });

  it("shows why a payout was refused", async () => {
    mockApi(() => Response.json(
      { detail: 'Loan "Elm St mortgage" is reconciled to 2026-03-15: it can only be paid out after then' },
      { status: 422 },
    ));
    const onChanged = show(BOOKKEEPER, loan());
    const dialog = await openDialog();
    await userEvent.type(within(dialog).getByLabelText("Payout date"), "2026-03-01");
    await userEvent.click(within(dialog).getByRole("button", { name: "Pay out" }));
    expect(await within(dialog).findByText(/only be paid out after then/)).toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });
});
