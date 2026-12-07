import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Loan, LoanChange } from "../api/loans";
import { BOOKKEEPER, VIEWER, renderSignedInAs } from "../test/signedInAs";
import { LoansSection } from "./LoansSection";

// Rate and payment changes, and correcting a Loan's terms, in the Loan detail view (#385).

const audit = { created_at: "2026-04-01T00:00:00Z", updated_at: "2026-04-01T00:00:00Z" };

function change(id: number, effective_date: string, annual_rate: string | null, payment: string | null): LoanChange {
  return { id, effective_date, annual_rate, payment, ...audit };
}

function loan(over: Partial<Loan> = {}): Loan {
  return {
    id: 1, name: "Elm St mortgage", status: "active", lender_party_id: 10, lender_name: "First Bank",
    liability_account_id: 2, liability_account_name: "Mortgage - 12 Elm St", interest_account_id: 3,
    interest_account_name: "Mortgage interest", start_date: "2026-01-15", advance_date: "2026-01-15",
    original_principal: "100000.00", interest_adjustment_date: null, interest_adjustment_mode: null,
    maturity_date: "2031-01-15", amortization_months: 300, compounding: "semi_annual",
    odd_days_method: "simple", payment_frequency: "monthly", first_payment_date: "2026-02-15", second_payment_day: null,
    rate_change_policy: "held", grace_days: 5, predecessor_loan_id: null, predecessor_loan_name: null,
    renewal_loan_id: null, renewal_loan_name: null, payout_date: null,
    renewal_defaults: {
      maturity_date: "2036-01-15", first_payment_date: "2031-02-15", amortization_months: 240,
      new_account_name: "Mortgage - 12 Elm St from 2031-01-15",
    },
    current_rate: "7.000000", current_payment: "639.81", current_balance: "98765.43",
    changes: [change(1, "2026-01-15", "6.000000", "639.81"), change(2, "2026-03-15", "7.000000", null)],
    reconciliations: [{
      id: 1, reconciled_on: "2026-01-15", lender_balance: "100000.00", adjustment_amount: "0.00",
      adjustment_account_id: null, adjustment_account_name: null, adjustment_entry_id: null, ...audit,
    }],
    warnings: [], warning_count: 0,
    ...audit,
    ...over,
  };
}

interface Call { method: string; path: string; body: unknown }

function mockApi(respond: (call: Call) => Response | undefined = () => undefined) {
  const calls: Call[] = [];
  let current = loan();
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = new URL(String(input), "http://test");
    const call = {
      method: init?.method ?? "GET",
      path: url.pathname,
      body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined,
    };
    calls.push(call);
    const custom = respond(call);
    if (custom) return custom;
    if (call.path.endsWith("/loans/1/changes") && call.method === "POST") {
      const body = call.body as { effective_date: string; annual_rate?: string; payment?: string };
      current = loan({
        changes: [...current.changes, change(3, body.effective_date, body.annual_rate ?? null, body.payment ?? null)],
      });
      return Response.json(current, { status: 201 });
    }
    const removed = call.path.match(/\/loans\/1\/changes\/(\d+)$/);
    if (removed && call.method === "DELETE") {
      current = loan({ changes: current.changes.filter((c) => c.id !== Number(removed[1])) });
      return new Response(null, { status: 204 });
    }
    if (call.path.endsWith("/loans/1") && call.method === "PATCH") {
      current = loan({ ...(call.body as Partial<Loan>) });
      return Response.json(current);
    }
    if (call.path.endsWith("/loans/1/schedule")) {
      return Response.json({
        loan_id: 1, as_of: "2026-04-01", actual_rows: [], unposted_interest: "0.00", projected_rows: [],
        interest_by_year: [], balance_at_maturity: "89836.47",
      });
    }
    if (call.path.endsWith("/loans/1")) return Response.json(current);
    if (call.path.endsWith("/loans")) return Response.json({ loans: [current] });
    return Response.json({ detail: "not found" }, { status: 404 });
  });
  return calls;
}

async function openLoan(permissions: string[]) {
  renderSignedInAs(permissions, <LoansSection accounts={[]} parties={[]} />);
  await userEvent.click(await screen.findByRole("button", { name: "View loan Elm St mortgage" }));
  return screen.findByRole("region", { name: "Elm St mortgage" });
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Loan changes", () => {
  it("lists the changes, the held payment shown as carried on", async () => {
    mockApi();
    const dialog = await openLoan(VIEWER);
    const table = within(dialog).getByRole("table", { name: "Rate and payment changes" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("2026-01-15")).toBeInTheDocument();
    expect(within(rows[0]).getByText("6%")).toBeInTheDocument();
    expect(within(rows[0]).getByText("639.81")).toBeInTheDocument();
    expect(within(rows[1]).getByText("7%")).toBeInTheDocument();
    expect(within(rows[1]).getByText("Unchanged")).toBeInTheDocument();
  });

  it("adds a change", async () => {
    const calls = mockApi();
    const user = userEvent.setup();
    const dialog = await openLoan(BOOKKEEPER);
    const form = within(dialog).getByRole("group", { name: "Add a change" });
    await user.type(within(form).getByLabelText("Effective date"), "2026-06-15");
    await user.type(within(form).getByLabelText("New rate (%)"), "7.5");
    await user.click(within(form).getByRole("button", { name: "Add change" }));
    const table = within(dialog).getByRole("table", { name: "Rate and payment changes" });
    expect(await within(table).findByText("2026-06-15")).toBeInTheDocument();
    const posted = calls.find((c) => c.method === "POST" && c.path.endsWith("/loans/1/changes"))!;
    expect(posted.body).toEqual({ effective_date: "2026-06-15", annual_rate: "7.5" });
  });

  it("shows why a change was refused", async () => {
    mockApi((call) =>
      call.method === "POST"
        ? Response.json({ detail: 'Loan "Elm St mortgage" is reconciled to 2026-03-20: nothing dated on or before then can change' }, { status: 422 })
        : undefined,
    );
    const user = userEvent.setup();
    const dialog = await openLoan(BOOKKEEPER);
    const form = within(dialog).getByRole("group", { name: "Add a change" });
    await user.type(within(form).getByLabelText("Effective date"), "2026-03-01");
    await user.type(within(form).getByLabelText("New payment"), "650.00");
    await user.click(within(form).getByRole("button", { name: "Add change" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("is reconciled to 2026-03-20");
  });

  it("deletes a change but never the opening one", async () => {
    const calls = mockApi();
    const user = userEvent.setup();
    const dialog = await openLoan(BOOKKEEPER);
    expect(within(dialog).queryByRole("button", { name: "Delete change dated 2026-01-15" })).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Delete change dated 2026-03-15" }));
    const table = within(dialog).getByRole("table", { name: "Rate and payment changes" });
    await waitFor(() => expect(within(table).queryByText("2026-03-15")).not.toBeInTheDocument());
    expect(calls.some((c) => c.method === "DELETE" && c.path.endsWith("/loans/1/changes/2"))).toBe(true);
  });

  it("hides adding and deleting without loans:manage", async () => {
    mockApi();
    const dialog = await openLoan(VIEWER);
    expect(within(dialog).queryByRole("group", { name: "Add a change" })).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: /Delete change/ })).not.toBeInTheDocument();
  });
});

describe("Correcting a Loan's terms", () => {
  it("sends only the corrected terms and shows the result", async () => {
    const calls = mockApi();
    const user = userEvent.setup();
    const dialog = await openLoan(BOOKKEEPER);
    await user.click(within(dialog).getByRole("button", { name: "Edit terms" }));
    const form = within(dialog).getByRole("form", { name: "Edit loan terms" });
    expect(within(form).getByLabelText("Opening rate (%)")).toHaveValue("6");
    await user.selectOptions(within(form).getByLabelText("Compounding"), "monthly");
    await user.clear(within(form).getByLabelText("Grace period (days)"));
    await user.type(within(form).getByLabelText("Grace period (days)"), "7");
    await user.click(within(form).getByRole("button", { name: "Save terms" }));
    await waitFor(() => expect(within(dialog).queryByRole("form", { name: "Edit loan terms" })).not.toBeInTheDocument());
    const patched = calls.find((c) => c.method === "PATCH")!;
    expect(patched.body).toEqual({ compounding: "monthly", grace_days: 7 });
    expect(within(dialog).getByText("7 days")).toBeInTheDocument();
  });

  it("keeps the optional terms in Advanced, explains each, and corrects the interest adjustment", async () => {
    const calls = mockApi();
    const user = userEvent.setup();
    const dialog = await openLoan(BOOKKEEPER);
    await user.click(within(dialog).getByRole("button", { name: "Edit terms" }));
    const form = within(within(dialog).getByRole("form", { name: "Edit loan terms" }));
    expect(form.getByLabelText("Maturity date")).toBeVisible();
    expect(form.getByLabelText("Maturity date")).toHaveAccessibleDescription(/^Required\./);
    for (const label of ["Interest adjustment", "Compounding", "Odd-days interest", "Rate change", "Grace period (days)"]) {
      expect(form.getByLabelText(label)).not.toBeVisible();
    }
    expect(form.getByLabelText("Grace period (days)")).toHaveAccessibleDescription(/warnings only/);
    await user.click(form.getByText("Advanced"));
    expect(form.getByLabelText("Interest adjustment")).toHaveValue("");
    await user.selectOptions(form.getByLabelText("Interest adjustment"), "separate");
    await user.click(form.getByRole("button", { name: "Save terms" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PATCH")).toBe(true));
    expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ interest_adjustment_mode: "separate" });
  });

  it("tabs through the terms first, then the field help", async () => {
    mockApi();
    const user = userEvent.setup();
    const dialog = await openLoan(BOOKKEEPER);
    await user.click(within(dialog).getByRole("button", { name: "Edit terms" }));
    const form = within(within(dialog).getByRole("form", { name: "Edit loan terms" }));
    form.getByLabelText("Name").focus();
    await user.tab();
    expect(form.getByLabelText("Maturity date")).toHaveFocus();
    form.getByLabelText("Opening payment").focus();
    await user.tab();
    expect(form.getByText("Advanced")).toHaveFocus();
    await user.tab();
    expect(form.getByRole("button", { name: "Cancel" })).toHaveFocus();
    await user.tab(); // Save terms is disabled until something changes.
    expect(form.getByRole("button", { name: "About Name" })).toHaveFocus();
  });

  it("corrects the odd-days method", async () => {
    const calls = mockApi();
    const user = userEvent.setup();
    const dialog = await openLoan(BOOKKEEPER);
    await user.click(within(dialog).getByRole("button", { name: "Edit terms" }));
    const form = within(dialog).getByRole("form", { name: "Edit loan terms" });
    expect(within(form).getByLabelText("Odd-days interest")).toHaveValue("simple");
    await user.selectOptions(within(form).getByLabelText("Odd-days interest"), "compound");
    await user.click(within(form).getByRole("button", { name: "Save terms" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PATCH")).toBe(true));
    expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ odd_days_method: "compound" });
  });

  it("keeps the form open with the reason when the correction is refused", async () => {
    mockApi((call) =>
      call.method === "PATCH"
        ? Response.json({ detail: 'Loan "Elm St mortgage" is reconciled to 2026-03-20' }, { status: 422 })
        : undefined,
    );
    const user = userEvent.setup();
    const dialog = await openLoan(BOOKKEEPER);
    await user.click(within(dialog).getByRole("button", { name: "Edit terms" }));
    const form = within(dialog).getByRole("form", { name: "Edit loan terms" });
    await user.selectOptions(within(form).getByLabelText("Compounding"), "monthly");
    await user.click(within(form).getByRole("button", { name: "Save terms" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("is reconciled to 2026-03-20");
  });

  it("saves with Ctrl+S and discards the corrections with Ctrl+Shift+D", async () => {
    const calls = mockApi();
    const user = userEvent.setup();
    const dialog = await openLoan(BOOKKEEPER);
    await user.click(within(dialog).getByRole("button", { name: "Edit terms" }));
    const form = within(dialog).getByRole("form", { name: "Edit loan terms" });
    const grace = within(form).getByLabelText("Grace period (days)");
    await user.clear(grace);
    await user.type(grace, "9");
    await user.keyboard("{Control>}{Shift>}d{/Shift}{/Control}");
    expect(grace).toHaveValue("5");
    expect(within(form).getByRole("button", { name: "Save terms" })).toBeDisabled();

    await user.clear(grace);
    await user.type(grace, "7");
    await user.keyboard("{Control>}s{/Control}");
    await waitFor(() => expect(within(dialog).queryByRole("form", { name: "Edit loan terms" })).not.toBeInTheDocument());
    expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ grace_days: 7 });
  });

  it("hides Edit terms without loans:manage", async () => {
    mockApi();
    const dialog = await openLoan(VIEWER);
    expect(within(dialog).queryByRole("button", { name: "Edit terms" })).not.toBeInTheDocument();
  });
});
