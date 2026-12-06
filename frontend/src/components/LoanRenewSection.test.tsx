import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Account } from "../api/accounts";
import type { Loan } from "../api/loans";
import type { Party } from "../api/parties";
import { BOOKKEEPER, VIEWER, renderSignedInAs } from "../test/signedInAs";
import { LoanRenewSection } from "./LoanRenewSection";

const audit = { created_at: "2026-04-01T00:00:00Z", updated_at: "2026-04-01T00:00:00Z" };

const accounts: Account[] = [
  { id: 2, name: "Mortgage - 12 Elm St", type: "liability", is_active: true, ...audit } as Account,
  { id: 3, name: "Mortgage interest", type: "expense", is_active: true, ...audit } as Account,
];

const parties: Party[] = [
  { id: 7, name: "First Bank", role: "vendor", is_active: true, match_patterns: [], ...audit } as Party,
  { id: 8, name: "Second Bank", role: "vendor", is_active: true, match_patterns: [], ...audit } as Party,
];

function loan(over: Partial<Loan> = {}): Loan {
  return {
    id: 1, name: "Elm St mortgage", status: "matured", lender_party_id: 7, lender_name: "First Bank",
    liability_account_id: 2, liability_account_name: "Mortgage - 12 Elm St", interest_account_id: 3,
    interest_account_name: "Mortgage interest", start_date: "2021-04-15", maturity_date: "2026-04-15",
    payment_frequency: "monthly", first_payment_date: "2021-05-15", current_rate: "6.000000",
    current_payment: "639.81", current_balance: "99000.00", payout_date: null, renewal_loan_id: null,
    renewal_loan_name: null,
    renewal_defaults: {
      maturity_date: "2031-04-15", first_payment_date: "2026-05-15", amortization_months: 240,
      new_account_name: "Mortgage - 12 Elm St from 2026-04-15",
    },
    ...over,
  } as Loan;
}

function show(permissions: string[], l: Loan, onRenewed = vi.fn(), onAccountCreated?: (a: Account) => void) {
  renderSignedInAs(
    permissions,
    <LoanRenewSection
      loan={l} accounts={accounts} parties={parties} onRenewed={onRenewed} onAccountCreated={onAccountCreated}
    />,
  );
  return onRenewed;
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Loan Renew dialog", () => {
  it("is prefilled from the maturing Loan, reusing the account for the same lender", async () => {
    const user = userEvent.setup();
    show(BOOKKEEPER, loan());
    await user.click(screen.getByRole("button", { name: "Renew…" }));
    const form = screen.getByRole("form", { name: "Renew Loan" });
    expect(form).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toHaveValue("Elm St mortgage");
    expect(screen.getByLabelText("Lender")).toHaveValue("7");
    expect(screen.getByLabelText("Lender balance at maturity")).toHaveValue("99000.00");
    expect(screen.getByLabelText("Annual rate (%)")).toHaveValue("6");
    expect(screen.getByLabelText("Payment")).toHaveValue("639.81");
    // The server's defaults: the same term again, and the first payment one period after maturity.
    expect(screen.getByLabelText("New maturity date")).toHaveValue("2031-04-15");
    expect(screen.getByLabelText("First payment date")).toHaveValue("2026-05-15");
    expect(screen.getByLabelText("Reuse Mortgage - 12 Elm St")).toBeChecked();
    expect(screen.queryByLabelText("New account name")).not.toBeInTheDocument();
  });

  it("defaults to a new account for a different lender, overridable either way", async () => {
    const user = userEvent.setup();
    show(BOOKKEEPER, loan());
    await user.click(screen.getByRole("button", { name: "Renew…" }));
    await user.selectOptions(screen.getByLabelText("Lender"), "8");
    expect(screen.getByLabelText("New liability account")).toBeChecked();
    expect(screen.getByLabelText("New account name")).toHaveValue("Mortgage - 12 Elm St from 2026-04-15");
    await user.click(screen.getByLabelText("Reuse Mortgage - 12 Elm St"));
    expect(screen.getByLabelText("Reuse Mortgage - 12 Elm St")).toBeChecked();
  });

  it("sends the renewal and hands back the Renewal", async () => {
    const user = userEvent.setup();
    const renewal = loan({ id: 9, name: "Elm St mortgage 2026", status: "active" });
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify(renewal), { status: 201 }),
    );
    const onRenewed = show(BOOKKEEPER, loan());
    await user.click(screen.getByRole("button", { name: "Renew…" }));
    await user.selectOptions(screen.getByLabelText("Lender"), "8");
    await user.clear(screen.getByLabelText("Annual rate (%)"));
    await user.type(screen.getByLabelText("Annual rate (%)"), "4.5");
    await user.click(screen.getByRole("button", { name: "Renew" }));
    await waitFor(() => expect(onRenewed).toHaveBeenCalledWith(renewal));
    const [url, init] = fetch.mock.calls[0];
    expect(String(url)).toMatch(/\/loans\/1\/renew$/);
    expect(JSON.parse(String(init?.body))).toEqual({
      name: "Elm St mortgage", lender_party_id: 8, lender_balance: "99000.00", annual_rate: "4.5",
      payment: "639.81", maturity_date: "2031-04-15", first_payment_date: "2026-05-15", account: "new",
      new_account_name: "Mortgage - 12 Elm St from 2026-04-15",
    });
  });

  it("renews with Ctrl+S", async () => {
    const user = userEvent.setup();
    const renewal = loan({ id: 9, status: "active" });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify(renewal), { status: 201 }));
    const onRenewed = show(BOOKKEEPER, loan());
    await user.click(screen.getByRole("button", { name: "Renew…" }));
    await user.click(screen.getByLabelText("Annual rate (%)"));
    await user.keyboard("{Control>}s{/Control}");
    await waitFor(() => expect(onRenewed).toHaveBeenCalledWith(renewal));
  });

  it("is hidden without loans:manage", () => {
    show(VIEWER, loan());
    expect(screen.queryByRole("button", { name: "Renew…" })).not.toBeInTheDocument();
  });

  it("is hidden before maturity and once the Loan is renewed or paid out", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2026, 3, 14, 12));
    const { unmount } = renderSignedInAs(
      BOOKKEEPER, <LoanRenewSection loan={loan()} accounts={accounts} parties={parties} onRenewed={vi.fn()} />,
    );
    expect(screen.queryByRole("button", { name: "Renew…" })).not.toBeInTheDocument();
    unmount();
    vi.setSystemTime(new Date(2026, 3, 15, 12));
    show(BOOKKEEPER, loan({ renewal_loan_id: 9, renewal_loan_name: "Elm St mortgage 2026" }));
    expect(screen.queryByRole("button", { name: "Renew…" })).not.toBeInTheDocument();
    vi.useRealTimers();
  });
});

describe("Renew: closing adjustment account", () => {
  const WITHOUT_CREATE = BOOKKEEPER.filter((p) => p !== "accounts:create");

  function mockFetch(createAccount: () => Response) {
    const renewal = loan({ id: 9, status: "active" });
    const calls: { path: string; body: Record<string, unknown> }[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const path = new URL(String(input), "http://test").pathname;
      calls.push({ path, body: JSON.parse(String(init?.body ?? "{}")) });
      return path.endsWith("/accounts") ? createAccount() : new Response(JSON.stringify(renewal), { status: 201 });
    });
    return { calls, renewal };
  }

  it("creates a new account first, then renews with its id", async () => {
    const user = userEvent.setup();
    const { calls, renewal } = mockFetch(() =>
      new Response(JSON.stringify({ id: 77, name: "Renewal fees", type: "expense", is_active: true }), { status: 201 }),
    );
    const onRenewed = show(BOOKKEEPER, loan());
    await user.click(screen.getByRole("button", { name: "Renew…" }));
    await user.selectOptions(screen.getByLabelText("Closing adjustment account"), "New account…");
    expect(screen.getByLabelText("New adjustment account type")).toHaveValue("expense");
    await user.type(screen.getByLabelText("New adjustment account name"), "Renewal fees");
    await user.click(screen.getByRole("button", { name: "Renew" }));
    await waitFor(() => expect(onRenewed).toHaveBeenCalledWith(renewal));
    expect(calls[0].path).toMatch(/\/accounts$/);
    expect(calls[0].body).toEqual({ name: "Renewal fees", type: "expense", is_active: true });
    expect(calls[1].path).toMatch(/\/loans\/1\/renew$/);
    expect(calls[1].body).toMatchObject({ adjustment_account_id: 77 });
  });

  it("tells the app about the account it created, so account lists refresh", async () => {
    const user = userEvent.setup();
    const made = { id: 77, name: "Renewal fees", type: "expense", is_active: true };
    mockFetch(() => new Response(JSON.stringify(made), { status: 201 }));
    const onAccountCreated = vi.fn();
    const onRenewed = show(BOOKKEEPER, loan(), vi.fn(), onAccountCreated);
    await user.click(screen.getByRole("button", { name: "Renew…" }));
    await user.selectOptions(screen.getByLabelText("Closing adjustment account"), "New account…");
    await user.type(screen.getByLabelText("New adjustment account name"), "Renewal fees");
    await user.click(screen.getByRole("button", { name: "Renew" }));
    await waitFor(() => expect(onRenewed).toHaveBeenCalled());
    expect(onAccountCreated).toHaveBeenCalledTimes(1);
    expect(onAccountCreated).toHaveBeenCalledWith(made);
  });

  it("shows the error and does not renew when the account can't be created", async () => {
    const user = userEvent.setup();
    const { calls } = mockFetch(() => new Response(JSON.stringify({ detail: "Name already in use" }), { status: 409 }));
    const onRenewed = show(BOOKKEEPER, loan());
    await user.click(screen.getByRole("button", { name: "Renew…" }));
    await user.selectOptions(screen.getByLabelText("Closing adjustment account"), "New account…");
    await user.type(screen.getByLabelText("New adjustment account name"), "Renewal fees");
    await user.click(screen.getByRole("button", { name: "Renew" }));
    expect(await screen.findByText(/Could not create the account "Renewal fees"/)).toBeInTheDocument();
    expect(calls.map((c) => c.path.replace(/^.*\/(accounts|loans)/, "/$1"))).toEqual(["/accounts"]);
    expect(onRenewed).not.toHaveBeenCalled();
  });

  it("doesn't offer a new account without accounts:create", async () => {
    const user = userEvent.setup();
    show(WITHOUT_CREATE, loan());
    await user.click(screen.getByRole("button", { name: "Renew…" }));
    expect(screen.queryByRole("option", { name: "New account…" })).not.toBeInTheDocument();
  });
});

describe("Renew: the renewal guide", () => {
  it("is collapsed until its summary is clicked, and says the transfer comes before renewing", async () => {
    const user = userEvent.setup();
    show(BOOKKEEPER, loan());
    await user.click(screen.getByRole("button", { name: "Renew…" }));
    const summary = screen.getByText("How to record a renewal");
    const guide = summary.closest("details")!;
    expect(guide).not.toHaveAttribute("open");
    await user.click(summary);
    expect(guide).toHaveAttribute("open");
    expect(guide).toHaveTextContent(/Before renewing, post a journal entry dated the renewal date/);
    expect(guide).toHaveTextContent(/It must come first/);
  });
});
