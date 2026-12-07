import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Account } from "../api/accounts";
import type { Loan, LoanPreview } from "../api/loans";
import type { Party } from "../api/parties";
import { BOOKKEEPER, VIEWER, renderSignedInAs } from "../test/signedInAs";
import { LoansSection } from "./LoansSection";

const audit = { created_at: "2026-04-01T00:00:00Z", updated_at: "2026-04-01T00:00:00Z" };

const accounts: Account[] = [
  { id: 1, name: "Chequing", type: "asset", is_active: true, ...audit } as Account,
  { id: 2, name: "Mortgage - 12 Elm St", type: "liability", is_active: true, ...audit } as Account,
  { id: 3, name: "Mortgage interest", type: "expense", is_active: true, ...audit } as Account,
  { id: 4, name: "Opening balance equity", type: "equity", is_active: true, ...audit } as Account,
];

const parties: Party[] = [
  { id: 10, name: "First Bank", role: "vendor", is_active: true, match_patterns: [], ...audit } as Party,
];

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
    current_rate: "6.000000", current_payment: "639.81", current_balance: "98765.43",
    changes: [{ id: 1, effective_date: "2026-01-15", annual_rate: "6.000000", payment: "639.81", ...audit }],
    reconciliations: [{
      id: 1, reconciled_on: "2026-01-15", lender_balance: "100000.00", adjustment_amount: "0.00",
      adjustment_account_id: null, adjustment_account_name: null, adjustment_entry_id: null, ...audit,
    }],
    warnings: [], warning_count: 0,
    ...audit,
    ...over,
  };
}

const matured = loan({
  id: 2, name: "Oak Ave mortgage", status: "matured", lender_name: "Credit Union", maturity_date: "2024-03-01",
  liability_account_name: "Mortgage - 9 Oak Ave", current_rate: "4.250000", current_payment: "410.00",
  current_balance: "0.00",
});

function preview(payment: string, standard = "639.81"): LoanPreview {
  return {
    standard_payment: standard,
    payment,
    rows: [
      { date: "2026-02-15", kind: "payment", payment, interest: "493.86", principal: "145.95", balance: "99854.05" },
      { date: "2026-03-15", kind: "payment", payment, interest: "493.14", principal: "146.67", balance: "99707.38" },
    ],
    balance_at_maturity: "89836.47",
  };
}

interface Call { method: string; path: string; query: string; body: unknown }

function mockApi(
  opts: {
    loans?: Loan[];
    create?: (body: Record<string, unknown>) => Response;
    preview?: (body: Record<string, unknown>) => Record<string, unknown>;
  } = {},
) {
  const calls: Call[] = [];
  const loans = opts.loans ?? [loan(), matured];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = new URL(String(input), "http://test");
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    calls.push({ method, path: url.pathname, query: url.search, body });
    if (url.pathname.endsWith("/loans/standard-payment")) {
      return Response.json({ standard_payment: body.annual_rate === "7" ? "700.00" : "639.81" });
    }
    if (url.pathname.endsWith("/loans/preview")) {
      return Response.json({ ...preview(body.payment ?? "639.81"), ...(opts.preview?.(body) ?? {}) });
    }
    if (url.pathname.endsWith("/loans") && method === "POST") {
      return opts.create ? opts.create(body) : Response.json(loan({ id: 9, name: body.name }), { status: 201 });
    }
    if (url.pathname.endsWith("/loans")) {
      const wanted = url.searchParams.get("status");
      return Response.json({
        loans: loans.filter((l) => !wanted || l.status === wanted),
        loans_with_warnings: loans.filter((l) => l.warning_count > 0).length,
      });
    }
    const schedule = url.pathname.match(/\/loans\/(\d+)\/schedule$/);
    if (schedule) {
      return Response.json({
        loan_id: Number(schedule[1]), as_of: "2026-04-01", actual_rows: [], unposted_interest: "274.91",
        projected_rows: [], interest_by_year: [], balance_at_maturity: "89836.47",
      });
    }
    const renewed = url.pathname.match(/\/loans\/(\d+)\/renew$/);
    if (renewed && method === "POST") {
      return Response.json(
        loan({ id: 9, name: body.name, predecessor_loan_id: Number(renewed[1]), predecessor_loan_name: "Oak Ave mortgage" }),
        { status: 201 },
      );
    }
    const posted = url.pathname.match(/\/loans\/(\d+)\/interest-charges$/);
    if (posted && method === "POST") {
      const found = loans.find((l) => l.id === Number(posted[1]))!;
      return Response.json({ ...found, current_balance: "98975.90" });
    }
    const acknowledged = decodeURIComponent(url.pathname).match(/\/loans\/(\d+)\/warnings\/([^/]+)\/acknowledge$/);
    if (acknowledged && method === "POST") {
      const found = loans.find((l) => l.id === Number(acknowledged[1]))!;
      const warnings = found.warnings.map((w) => (w.key === acknowledged[2] ? { ...w, acknowledged: true } : w));
      return Response.json({ ...found, warnings, warning_count: warnings.filter((w) => !w.acknowledged).length });
    }
    const m = url.pathname.match(/\/loans\/(\d+)$/);
    if (m) {
      return Response.json(loans.find((l) => l.id === Number(m[1])));
    }
    return Response.json({ detail: "not found" }, { status: 404 });
  });
  return calls;
}

function show(
  permissions: string[],
  onWarningCountChange?: (count: number) => void,
  onAccountCreated?: (account: Account) => void,
) {
  renderSignedInAs(
    permissions,
    <LoansSection
      accounts={accounts} parties={parties} onWarningCountChange={onWarningCountChange}
      onAccountCreated={onAccountCreated}
    />,
  );
}

const missedApril = {
  key: "missed_payment:2026-04-15", kind: "missed_payment" as const, date: "2026-04-15",
  message: "No payment within 5 days of the payment of 639.81 scheduled for 2026-04-15", information: false,
  acknowledged: false, acknowledged_by: null, acknowledged_at: null,
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Loans register", () => {
  it("lists each Loan's lender, account, rate, payment, balance, maturity and status", async () => {
    mockApi();
    show(BOOKKEEPER);
    const table = await screen.findByRole("table", { name: "Loans register" });
    const row = (await within(table).findByText("First Bank")).closest("tr")!;
    expect(within(row).getByText("Mortgage - 12 Elm St")).toBeInTheDocument();
    expect(within(row).getByText("6%")).toBeInTheDocument();
    expect(within(row).getByText("639.81")).toBeInTheDocument();
    expect(within(row).getByText("98,765.43")).toBeInTheDocument();
    expect(within(row).getByText("2031-01-15")).toBeInTheDocument();
    expect(within(row).getByText("Active")).toBeInTheDocument();
    const other = within(table).getByText("Credit Union").closest("tr")!;
    expect(within(other).getByText("4.25%")).toBeInTheDocument();
    expect(within(other).getByText("Matured")).toBeInTheDocument();
  });

  it("filters by status", async () => {
    const calls = mockApi();
    show(VIEWER);
    const table = await screen.findByRole("table", { name: "Loans register" });
    await within(table).findByText("Credit Union");
    await userEvent.selectOptions(screen.getByLabelText("Filter loans by status"), "matured");
    await waitFor(() => expect(within(table).queryByText("First Bank")).not.toBeInTheDocument());
    expect(within(table).getByText("Credit Union")).toBeInTheDocument();
    expect(calls.some((c) => c.path.endsWith("/loans") && c.query === "?status=matured")).toBe(true);

    await userEvent.selectOptions(screen.getByLabelText("Filter loans by status"), "paid_out");
    expect(await within(table).findByText("No Loans for this filter.")).toBeInTheDocument();
  });

  it("shows a Loan's terms and its schedule in its detail view", async () => {
    mockApi();
    show(VIEWER);
    await userEvent.click(await screen.findByRole("button", { name: "View loan Elm St mortgage" }));
    const dialog = await screen.findByRole("region", { name: "Elm St mortgage" });
    expect(within(dialog).getByText("First Bank")).toBeInTheDocument();
    expect(within(dialog).getByText("Semi-annual")).toBeInTheDocument();
    const oddDays = within(dialog).getByText("Odd-days interest").closest("div")!;
    expect(within(oddDays).getByText("Simple")).toBeInTheDocument();
    expect(within(dialog).getByText("Monthly")).toBeInTheDocument();
    expect(within(dialog).getByText("300 months")).toBeInTheDocument();
    expect(within(dialog).getByText("2026-02-15")).toBeInTheDocument();
    const principal = within(dialog).getByText("Original principal").closest("div")!;
    expect(within(principal).getByText("100,000.00")).toBeInTheDocument();
    expect(await within(dialog).findByRole("table", { name: "Loan schedule" })).toBeInTheDocument();
    expect(within(dialog).getByText(/Balance at maturity/)).toHaveTextContent("89,836.47");
  });

  it("shows a Loan on its own page and Back to Loans returns to the list", async () => {
    mockApi();
    show(VIEWER);
    await userEvent.click(await screen.findByRole("button", { name: "View loan Elm St mortgage" }));
    const page = await screen.findByRole("region", { name: "Elm St mortgage" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "Loans register" })).not.toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(page).toBeInTheDocument();
    await userEvent.click(within(page).getByRole("button", { name: "Back to Loans" }));
    expect(await screen.findByRole("table", { name: "Loans register" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Elm St mortgage" })).not.toBeInTheDocument();
  });

  it("links a Renewal and its predecessor both ways", async () => {
    const renewal = loan({ id: 3, name: "Oak Ave mortgage 2024", predecessor_loan_id: 2, predecessor_loan_name: "Oak Ave mortgage" });
    const oak = { ...matured, renewal_loan_id: 3, renewal_loan_name: "Oak Ave mortgage 2024" };
    mockApi({ loans: [renewal, oak] });
    show(VIEWER);
    await userEvent.click(await screen.findByRole("button", { name: "View loan Oak Ave mortgage 2024" }));
    let dialog = await screen.findByRole("region", { name: "Oak Ave mortgage 2024" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Oak Ave mortgage" }));
    dialog = await screen.findByRole("region", { name: "Oak Ave mortgage" });
    expect(within(dialog).getByText("Renewed by")).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Oak Ave mortgage 2024" }));
    expect(await screen.findByRole("region", { name: "Oak Ave mortgage 2024" })).toBeInTheDocument();
  });

  it("renews a matured Loan from its detail view and shows the Renewal", async () => {
    const calls = mockApi();
    show(BOOKKEEPER);
    await userEvent.click(await screen.findByRole("button", { name: "View loan Oak Ave mortgage" }));
    const dialog = await screen.findByRole("region", { name: "Oak Ave mortgage" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Renew…" }));
    await userEvent.clear(within(dialog).getByLabelText("Name"));
    await userEvent.type(within(dialog).getByLabelText("Name"), "Oak Ave mortgage 2024");
    await userEvent.click(within(dialog).getByRole("button", { name: "Renew" }));
    expect(await screen.findByRole("region", { name: "Oak Ave mortgage 2024" })).toBeInTheDocument();
    expect(calls.some((c) => c.method === "POST" && c.path.endsWith("/loans/2/renew"))).toBe(true);
  });

  it("records a Loan reconciliation from the detail view and refreshes the register", async () => {
    const calls = mockApi();
    const listed = vi.mocked(globalThis.fetch).getMockImplementation()!;
    const reconciled = loan({
      current_balance: "100372.19",
      reconciliations: [
        ...loan().reconciliations,
        {
          id: 2, reconciled_on: "2026-03-15", lender_balance: "100372.19", adjustment_amount: "25.00",
          adjustment_account_id: 3, adjustment_account_name: "Mortgage interest", adjustment_entry_id: 40, ...audit,
        },
      ],
    });
    vi.mocked(globalThis.fetch).mockImplementation(async (input, init) =>
      String(input).endsWith("/loans/1/reconciliations")
        ? Response.json(reconciled, { status: 201 })
        : listed(input, init),
    );
    show(BOOKKEEPER);
    await userEvent.click(await screen.findByRole("button", { name: "View loan Elm St mortgage" }));
    const dialog = await screen.findByRole("region", { name: "Elm St mortgage" });
    await userEvent.type(within(dialog).getByLabelText("Statement date"), "2026-03-15");
    await userEvent.type(within(dialog).getByLabelText("Lender balance"), "100372.19");
    const listsBefore = calls.filter((c) => c.path.endsWith("/loans")).length;
    await userEvent.click(within(dialog).getByRole("button", { name: "Reconcile" }));
    const table = await within(dialog).findByRole("table", { name: "Loan reconciliations" });
    expect(await within(table).findByText("2026-03-15")).toBeInTheDocument();
    await waitFor(() => expect(calls.filter((c) => c.path.endsWith("/loans")).length).toBe(listsBefore + 1));
  });

  it("hides New without loans:manage", async () => {
    mockApi();
    show(VIEWER);
    await screen.findByRole("table", { name: "Loans register" });
    expect(screen.queryByRole("button", { name: /New loan/ })).not.toBeInTheDocument();
  });
});

async function fillTerms(
  user: ReturnType<typeof userEvent.setup>, dialog: HTMLElement, { firstPaymentDate = true } = {},
) {
  const d = within(dialog);
  await user.type(d.getByLabelText("Name"), "Elm St mortgage");
  await user.selectOptions(d.getByLabelText("Lender"), "10");
  await user.selectOptions(d.getByLabelText("Liability account"), "2");
  await user.selectOptions(d.getByLabelText("Interest expense account"), "3");
  await user.type(d.getByLabelText("Start date"), "2026-01-15");
  await user.type(d.getByLabelText("Opening balance"), "100000.00");
  await user.type(d.getByLabelText("Maturity date"), "2031-01-15");
  await user.type(d.getByLabelText("Amortization (months)"), "300");
  if (firstPaymentDate) await user.type(d.getByLabelText("First payment date"), "2026-02-15");
  await user.type(d.getByLabelText("Annual rate (%)"), "6");
  await user.tab(); // The preview runs as each field is left.
}

describe("New Loan form", () => {
  async function openNewLoan(user: ReturnType<typeof userEvent.setup>) {
    show(BOOKKEEPER);
    await user.click(await screen.findByRole("button", { name: /New loan/ }));
    return screen.findByRole("dialog", { name: "New Loan" });
  }

  it("keeps the optional terms in a collapsed Advanced section", async () => {
    mockApi();
    const user = userEvent.setup();
    const dialog = await openNewLoan(user);
    const d = within(dialog);
    for (const label of ["Start date", "Opening balance", "First payment date", "Annual rate (%)", "Payment"]) {
      expect(d.getByLabelText(label)).toBeVisible();
    }
    const advanced = [
      "Advance date", "Original principal", "Interest adjustment", "Compounding", "Odd-days interest",
      "Rate change", "Grace period (days)",
    ];
    for (const label of advanced) expect(d.getByLabelText(label)).not.toBeVisible();
    await user.click(d.getByText("Advanced"));
    for (const label of advanced) expect(d.getByLabelText(label)).toBeVisible();
  });

  it("explains each field and whether it is required, optional or for information only", async () => {
    mockApi();
    const dialog = await openNewLoan(userEvent.setup());
    const d = within(dialog);
    expect(d.getByLabelText("Start date")).toHaveAccessibleDescription(/^Required\..*the day before/);
    expect(d.getByLabelText("Opening balance")).toHaveAccessibleDescription(/^Required\./);
    expect(d.getByLabelText("Payment")).toHaveAccessibleDescription(/^Optional; changes the calculation\./);
    expect(d.getByLabelText("Advance date")).toHaveAccessibleDescription(/^Optional; for your information only\./);
    expect(d.getByLabelText("Original principal")).toHaveAccessibleDescription(/for your information only/);
    expect(d.getByLabelText("Odd-days interest")).toHaveAccessibleDescription(/changes the calculation/);
    expect(d.getByLabelText("Grace period (days)")).toHaveAccessibleDescription(/warnings only/);
    expect(d.getByLabelText("Balance after first payment")).toHaveAccessibleDescription(/not saved/);
    // The explanation also shows on hover and focus, from a help icon beside the label.
    expect(d.getByRole("button", { name: "About Start date" })).toBeInTheDocument();
  });

  it("sends the interest adjustment as one choice, none by default", async () => {
    const calls = mockApi();
    const user = userEvent.setup();
    const dialog = await openNewLoan(user);
    await fillTerms(user, dialog);
    const lastPreview = () => calls.filter((c) => c.path.endsWith("/loans/preview")).slice(-1)[0];
    await waitFor(() => expect(lastPreview().body).toMatchObject({ interest_adjustment_mode: null }));
    await user.click(within(dialog).getByText("Advanced"));
    expect(within(dialog).queryByLabelText("Interest adjustment date")).not.toBeInTheDocument();
    await user.selectOptions(within(dialog).getByLabelText("Interest adjustment"), "separate");
    await waitFor(() => expect(lastPreview().body).toMatchObject({ interest_adjustment_mode: "separate" }));
    expect(lastPreview().body).not.toHaveProperty("interest_adjustment_date");
  });

  it("cross-checks the lender's balance after the first payment and applies a suggested start date", async () => {
    const calls = mockApi({
      preview: (body) =>
        body.first_payment_balance
          ? {
              first_payment_check: body.start_date === "2026-01-14"
                ? {
                    first_payment_date: "2026-02-15", lender_balance: "99853.27", calculated_balance: "99853.27",
                    difference: "0.00", matches: true, suggestions: [],
                  }
                : {
                    first_payment_date: "2026-02-15", lender_balance: "99853.27", calculated_balance: "99854.05",
                    difference: "0.78", matches: false,
                    suggestions: [{ start_date: "2026-01-14", odd_days_method: "compound", calculated_balance: "99853.27" }],
                  },
            }
          : {},
    });
    const user = userEvent.setup();
    const dialog = await openNewLoan(user);
    await fillTerms(user, dialog);
    await user.type(within(dialog).getByLabelText("Balance after first payment"), "99853.27");
    await user.tab();

    const check = await within(dialog).findByRole("status", { name: "First payment check" });
    await waitFor(() => expect(check).toHaveTextContent(/99,854\.05.*99,853\.27.*0\.78/));
    expect(check).toHaveTextContent(/day before/);
    await user.click(within(check).getByRole("button", { name: "Use start date 2026-01-14 with compound odd-days interest" }));

    expect(within(dialog).getByLabelText("Start date")).toHaveValue("2026-01-14");
    expect(within(dialog).getByLabelText("Odd-days interest")).toHaveValue("compound");
    await waitFor(() => expect(within(check).queryByRole("button")).not.toBeInTheDocument());
    expect(check).toHaveTextContent("The balance after the first payment on 2026-02-15, 99,853.27, matches the lender's.");
    const lastPreview = calls.filter((c) => c.path.endsWith("/loans/preview")).slice(-1)[0];
    expect(lastPreview.body).toMatchObject({ start_date: "2026-01-14", first_payment_balance: "99853.27" });
  });

  it("sends the odd-days method chosen with the preview and the new Loan", async () => {
    const calls = mockApi();
    const user = userEvent.setup();
    show(BOOKKEEPER);
    await user.click(await screen.findByRole("button", { name: /New loan/ }));
    const dialog = await screen.findByRole("dialog", { name: "New Loan" });
    await fillTerms(user, dialog);
    expect(within(dialog).getByLabelText("Odd-days interest")).toHaveValue("simple");
    await user.selectOptions(within(dialog).getByLabelText("Odd-days interest"), "compound");
    const lastPreview = () => calls.filter((c) => c.path.endsWith("/loans/preview")).slice(-1)[0];
    await waitFor(() => expect(lastPreview().body).toMatchObject({ odd_days_method: "compound" }));
    await user.click(within(dialog).getByRole("button", { name: /Create loan/ }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "New Loan" })).not.toBeInTheDocument());
    const created = calls.find((c) => c.path.endsWith("/loans") && c.method === "POST")!;
    expect(created.body).toMatchObject({ odd_days_method: "compound" });
  });

  // The standard payment the mocked preview works out for each annual rate.
  const STANDARD: Record<string, string> = { "6": "639.81", "7": "700.00", "8": "760.00" };
  const byRate = (body: Record<string, unknown>) => ({ standard_payment: STANDARD[String(body.annual_rate)] });
  const lastPreview = (calls: { path: string; body: unknown }[]) =>
    calls.filter((c) => c.path.endsWith("/loans/preview")).slice(-1)[0];

  it("lays the fields out in rows of three", async () => {
    mockApi();
    const user = userEvent.setup();
    const dialog = await openNewLoan(user);
    await user.click(within(dialog).getByText("Advanced"));
    const labels = [...dialog.querySelectorAll(".loan-form-grid label")].map((l) => l.textContent);
    expect(labels).toEqual([
      "Lender", "Liability account", "Interest expense account",
      "Start date", "Maturity date", "Amortization (months)",
      "Opening balance", "Annual rate (%)", "Payment frequency",
      "Payment", "First payment date", "Balance after first payment",
      "Advance date", "Original principal", "Interest adjustment",
      "Compounding", "Odd-days interest", "Rate change",
      "Grace period (days)",
    ]);
    expect(within(dialog).queryByRole("button", { name: "Calculate payment" })).not.toBeInTheDocument();
  });

  it("fills in the standard payment, recalculating it as each term is left", async () => {
    const calls = mockApi({ preview: byRate });
    const user = userEvent.setup();
    const dialog = await openNewLoan(user);
    const payment = within(dialog).getByLabelText("Payment");
    expect(payment).toHaveValue("");
    await fillTerms(user, dialog);

    await waitFor(() => expect(payment).toHaveValue("639.81"));
    const schedule = await within(dialog).findByRole("table", { name: "Projected amortization schedule" });
    expect(within(schedule).getByText("493.86")).toBeInTheDocument();
    expect(within(dialog).getByText(/Balance at maturity: 89,836\.47/)).toBeInTheDocument();
    expect(lastPreview(calls).body).toMatchObject({ opening_balance: "100000.00", annual_rate: "6", payment: null });

    const rate = within(dialog).getByLabelText("Annual rate (%)");
    await user.clear(rate);
    await user.type(rate, "7");
    await new Promise((r) => setTimeout(r, 400)); // longer than the preview's debounce
    expect(calls.some((c) => c.path.endsWith("/loans/preview") && (c.body as { annual_rate: string }).annual_rate === "7"))
      .toBe(false);
    expect(payment).toHaveValue("639.81");
    await user.tab();
    await waitFor(() => expect(payment).toHaveValue("700.00"));
    expect(lastPreview(calls).body).toMatchObject({ annual_rate: "7", payment: null });

    await user.click(within(dialog).getByRole("button", { name: /Create loan/ }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "New Loan" })).not.toBeInTheDocument());
    const created = calls.find((c) => c.path.endsWith("/loans") && c.method === "POST")!;
    expect(created.body).toMatchObject({
      name: "Elm St mortgage", lender_party_id: 10, liability_account_id: 2, interest_account_id: 3,
      start_date: "2026-01-15", opening_balance: "100000.00", annual_rate: "7", payment: null,
      payment_frequency: "monthly", compounding: "semi_annual", odd_days_method: "simple", amortization_months: 300,
    });
    expect(created.body).not.toHaveProperty("adjustment_account_id");
  });

  it("fills in the standard payment before the first payment date is in", async () => {
    const calls = mockApi();
    const user = userEvent.setup();
    const dialog = await openNewLoan(user);
    await fillTerms(user, dialog, { firstPaymentDate: false });
    const payment = within(dialog).getByLabelText("Payment");
    await waitFor(() => expect(payment).toHaveValue("639.81"));
    const asked = calls.filter((c) => c.path.endsWith("/loans/standard-payment")).slice(-1)[0];
    expect(asked.body).toEqual({
      opening_balance: "100000.00", annual_rate: "6", compounding: "semi_annual", payment_frequency: "monthly",
      amortization_months: 300,
    });
    expect(calls.some((c) => c.path.endsWith("/loans/preview"))).toBe(false);

    const rate = within(dialog).getByLabelText("Annual rate (%)");
    await user.clear(rate);
    await user.type(rate, "7");
    await user.tab();
    await waitFor(() => expect(payment).toHaveValue("700.00"));

    await user.clear(payment);
    await user.type(payment, "650.00");
    await user.tab();
    await user.clear(payment);
    await user.tab();
    expect(payment).toHaveValue("700.00");
  });

  it("keeps a payment typed in until it is cleared", async () => {
    const calls = mockApi({ preview: byRate });
    const user = userEvent.setup();
    const dialog = await openNewLoan(user);
    await fillTerms(user, dialog);
    const payment = within(dialog).getByLabelText("Payment");
    await waitFor(() => expect(payment).toHaveValue("639.81"));

    await user.clear(payment);
    await user.type(payment, "640.00");
    await user.tab();
    await waitFor(() => expect(lastPreview(calls).body).toMatchObject({ payment: "640.00" }));
    const schedule = await within(dialog).findByRole("table", { name: "Projected amortization schedule" });
    await waitFor(() => expect(within(schedule).getAllByText("640.00").length).toBeGreaterThan(0));

    const rate = within(dialog).getByLabelText("Annual rate (%)");
    await user.clear(rate);
    await user.type(rate, "8");
    await user.tab();
    await waitFor(() => expect(lastPreview(calls).body).toMatchObject({ annual_rate: "8", payment: "640.00" }));
    expect(payment).toHaveValue("640.00");

    await user.clear(payment);
    await user.tab();
    expect(payment).toHaveValue("760.00");
    await waitFor(() => expect(lastPreview(calls).body).toMatchObject({ annual_rate: "8", payment: null }));

    await user.clear(rate);
    await user.type(rate, "7");
    await user.tab();
    await waitFor(() => expect(payment).toHaveValue("700.00"));
  });

  it("tabs through the fields and buttons first, then the field help, then back to the top", async () => {
    mockApi();
    const user = userEvent.setup();
    const dialog = await openNewLoan(user);
    const d = within(dialog);
    d.getByLabelText("Annual rate (%)").focus();
    await user.tab();
    expect(d.getByLabelText("Payment frequency")).toHaveFocus();
    await user.tab();
    expect(d.getByLabelText("Payment")).toHaveFocus();

    d.getByLabelText("Balance after first payment").focus();
    await user.tab();
    expect(d.getByText("Advanced")).toHaveFocus();
    await user.tab(); // The renewal guide's summary follows Advanced in display order.
    expect(d.getByText("How to record a renewal")).toHaveFocus();
    await user.tab();
    expect(d.getByRole("button", { name: "Cancel" })).toHaveFocus();
    await user.tab(); // Create loan is disabled until the form is complete.
    expect(d.getByRole("button", { name: "About Name" })).toHaveFocus();
    await user.tab({ shift: true });
    expect(d.getByRole("button", { name: "Cancel" })).toHaveFocus();

    d.getByRole("button", { name: "About Balance after first payment" }).focus();
    await user.tab();
    expect(d.getByRole("button", { name: "Close" })).toHaveFocus();
  });

  it("asks which account absorbs an opening difference, then creates with it", async () => {
    let attempts = 0;
    const calls = mockApi({
      create: (body) => {
        attempts += 1;
        if (!body.adjustment_account_id) {
          return Response.json({
            detail: {
              code: "opening_difference",
              message: 'Loan "Elm St mortgage": liability account "Mortgage - 12 Elm St" owes 0.00 at 2026-01-15',
              account_balance: "0.00", opening_balance: "100000.00", difference: "100000.00",
            },
          }, { status: 422 });
        }
        return Response.json(loan({ id: 9 }), { status: 201 });
      },
    });
    const user = userEvent.setup();
    show(BOOKKEEPER);
    await user.click(await screen.findByRole("button", { name: /New loan/ }));
    const dialog = await screen.findByRole("dialog", { name: "New Loan" });
    await fillTerms(user, dialog);
    await within(dialog).findByRole("table", { name: "Projected amortization schedule" });

    await user.click(within(dialog).getByRole("button", { name: /Create loan/ }));
    const prompt = await within(dialog).findByRole("group", { name: "Opening difference" });
    expect(within(prompt).getByText(/account balance 0\.00/)).toBeInTheDocument();
    expect(within(prompt).getByText(/opening balance 100,000\.00/)).toBeInTheDocument();
    expect(within(prompt).getByText(/difference 100,000\.00/)).toBeInTheDocument();

    await user.selectOptions(within(prompt).getByLabelText("Account to absorb the difference"), "4");
    await user.click(within(prompt).getByRole("button", { name: "Create with adjustment" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "New Loan" })).not.toBeInTheDocument());
    expect(attempts).toBe(2);
    const last = calls.filter((c) => c.path.endsWith("/loans") && c.method === "POST").slice(-1)[0];
    expect(last.body).toMatchObject({ adjustment_account_id: 4 });
  });

  describe("opening difference with a new account", () => {
    const difference = Response.json({
      detail: {
        code: "opening_difference", message: "Opening difference",
        account_balance: "0.00", opening_balance: "100000.00", difference: "100000.00",
      },
    }, { status: 422 });

    async function reachPrompt(
      user: ReturnType<typeof userEvent.setup>,
      perms = BOOKKEEPER,
      onAccountCreated?: (account: Account) => void,
    ) {
      const calls: Call[] = mockApi({
        create: (body) => (body.adjustment_account_id ? Response.json(loan({ id: 9 }), { status: 201 }) : difference.clone()),
      });
      show(perms, undefined, onAccountCreated);
      await user.click(await screen.findByRole("button", { name: /New loan/ }));
      const dialog = await screen.findByRole("dialog", { name: "New Loan" });
      await fillTerms(user, dialog);
      await within(dialog).findByRole("table", { name: "Projected amortization schedule" });
      await user.click(within(dialog).getByRole("button", { name: /Create loan/ }));
      const prompt = await within(dialog).findByRole("group", { name: "Opening difference" });
      return { calls, prompt, dialog };
    }

    it("creates the account (equity by default), then creates the Loan with its id", async () => {
      const user = userEvent.setup();
      const { calls, prompt } = await reachPrompt(user);
      const fetchSpy = vi.mocked(globalThis.fetch);
      const base = fetchSpy.getMockImplementation()!;
      fetchSpy.mockImplementation(async (input, init) => {
        if (new URL(String(input), "http://test").pathname.endsWith("/accounts") && init?.method === "POST") {
          calls.push({ method: "POST", path: "/accounts", query: "", body: JSON.parse(String(init.body)) });
          return Response.json({ id: 77, name: "Opening equity", type: "equity", is_active: true }, { status: 201 });
        }
        return base(input, init);
      });
      await user.selectOptions(within(prompt).getByLabelText("Account to absorb the difference"), "New account…");
      expect(within(prompt).getByLabelText("New adjustment account type")).toHaveValue("equity");
      await user.type(within(prompt).getByLabelText("New adjustment account name"), "Opening equity");
      await user.click(within(prompt).getByRole("button", { name: "Create with adjustment" }));
      await waitFor(() => expect(screen.queryByRole("dialog", { name: "New Loan" })).not.toBeInTheDocument());
      const posts = calls.filter((c) => c.method === "POST" && (c.path.endsWith("/accounts") || c.path.endsWith("/loans")));
      const created = posts.findIndex((c) => c.path.endsWith("/accounts"));
      expect(posts[created].body).toEqual({ name: "Opening equity", type: "equity", is_active: true });
      expect(posts[posts.length - 1].body).toMatchObject({ adjustment_account_id: 77 });
    });

    it("tells the app about the account it created, so account lists refresh", async () => {
      const user = userEvent.setup();
      const onAccountCreated = vi.fn();
      const { calls, prompt } = await reachPrompt(user, BOOKKEEPER, onAccountCreated);
      const made = { id: 77, name: "Opening equity", type: "equity", is_active: true };
      const fetchSpy = vi.mocked(globalThis.fetch);
      const base = fetchSpy.getMockImplementation()!;
      fetchSpy.mockImplementation(async (input, init) =>
        new URL(String(input), "http://test").pathname.endsWith("/accounts") && init?.method === "POST"
          ? Response.json(made, { status: 201 })
          : base(input, init),
      );
      await user.selectOptions(within(prompt).getByLabelText("Account to absorb the difference"), "New account…");
      await user.type(within(prompt).getByLabelText("New adjustment account name"), "Opening equity");
      await user.click(within(prompt).getByRole("button", { name: "Create with adjustment" }));
      await waitFor(() => expect(screen.queryByRole("dialog", { name: "New Loan" })).not.toBeInTheDocument());
      expect(onAccountCreated).toHaveBeenCalledTimes(1);
      expect(onAccountCreated).toHaveBeenCalledWith(made);
      expect(calls.length).toBeGreaterThan(0);
    });

    it("shows the error and sends no Loan request when the account can't be created", async () => {
      const user = userEvent.setup();
      const { calls, prompt, dialog } = await reachPrompt(user);
      const fetchSpy = vi.mocked(globalThis.fetch);
      const base = fetchSpy.getMockImplementation()!;
      fetchSpy.mockImplementation(async (input, init) =>
        new URL(String(input), "http://test").pathname.endsWith("/accounts") && init?.method === "POST"
          ? Response.json({ detail: "Name already in use" }, { status: 409 })
          : base(input, init),
      );
      const loanPosts = () => calls.filter((c) => c.method === "POST" && c.path.endsWith("/loans")).length;
      const before = loanPosts();
      await user.selectOptions(within(prompt).getByLabelText("Account to absorb the difference"), "New account…");
      await user.type(within(prompt).getByLabelText("New adjustment account name"), "Opening equity");
      await user.click(within(prompt).getByRole("button", { name: "Create with adjustment" }));
      expect(await within(dialog).findByText(/Could not create the account "Opening equity"/)).toBeInTheDocument();
      expect(loanPosts()).toBe(before);
    });

    it("doesn't offer a new account without accounts:create", async () => {
      const user = userEvent.setup();
      const { prompt } = await reachPrompt(user, BOOKKEEPER.filter((p) => p !== "accounts:create"));
      expect(within(prompt).queryByRole("option", { name: "New account…" })).not.toBeInTheDocument();
    });
  });

  it("has a collapsed renewal guide that opens from its summary", async () => {
    mockApi();
    const user = userEvent.setup();
    const dialog = await openNewLoan(user);
    const summary = within(dialog).getByText("How to record a renewal");
    const guide = summary.closest("details")!;
    expect(guide).not.toHaveAttribute("open");
    await user.click(summary);
    expect(guide).toHaveAttribute("open");
    expect(guide).toHaveTextContent(/post the transfer on the start date before creating the Loan/i);
    expect(guide).toHaveTextContent(/It must come first/);
  });

  it("asks for the second payment day only for semi-monthly payments", async () => {
    mockApi();
    const user = userEvent.setup();
    show(BOOKKEEPER);
    await user.click(await screen.findByRole("button", { name: /New loan/ }));
    const dialog = await screen.findByRole("dialog", { name: "New Loan" });
    expect(within(dialog).queryByLabelText("Second payment day")).not.toBeInTheDocument();
    await user.selectOptions(within(dialog).getByLabelText("Payment frequency"), "semi_monthly");
    expect(within(dialog).getByLabelText("Second payment day")).toBeInTheDocument();
  });
});

describe("Post interest to date", () => {
  it("posts the Loan's Interest charges up to the chosen date with loans:manage", async () => {
    const user = userEvent.setup();
    const calls = mockApi();
    show(BOOKKEEPER);
    await user.click(await screen.findByRole("button", { name: "View loan Elm St mortgage" }));
    const dialog = await screen.findByRole("region", { name: "Elm St mortgage" });
    const asOf = within(dialog).getByLabelText("Post interest to");
    await user.clear(asOf);
    await user.type(asOf, "2026-02-28");
    await user.click(within(dialog).getByRole("button", { name: "Post interest to date" }));
    expect(await within(dialog).findByText("Interest posted to 2026-02-28.")).toBeInTheDocument();
    expect(within(dialog).getByText("98,975.90")).toBeInTheDocument();
    const post = calls.find((c) => c.path.endsWith("/loans/1/interest-charges"));
    expect(post).toMatchObject({ method: "POST", body: { as_of: "2026-02-28" } });
    // The schedule reloads to show the new charges.
    await waitFor(() => expect(calls.filter((c) => c.path.endsWith("/loans/1/schedule"))).toHaveLength(2));
  });

  it("is hidden without loans:manage", async () => {
    mockApi();
    show(VIEWER);
    await userEvent.click(await screen.findByRole("button", { name: "View loan Elm St mortgage" }));
    const dialog = await screen.findByRole("region", { name: "Elm St mortgage" });
    expect(within(dialog).queryByRole("button", { name: "Post interest to date" })).not.toBeInTheDocument();
    expect(within(dialog).queryByLabelText("Post interest to")).not.toBeInTheDocument();
  });
});

describe("Loan warnings in the register and the detail view (#386)", () => {
  const warned = loan({
    warnings: [missedApril, {
      ...missedApril, key: "missed_payment:2026-05-15", date: "2026-05-15",
      message: "No payment within 5 days of the payment of 639.81 scheduled for 2026-05-15",
    }],
    warning_count: 2,
  });

  it("shows each row's unacknowledged warning count", async () => {
    mockApi({ loans: [warned, matured] });
    show(BOOKKEEPER);
    const table = await screen.findByRole("table", { name: "Loans register" });
    const elm = (await within(table).findByText("First Bank")).closest("tr")!;
    const oak = within(table).getByText("Credit Union").closest("tr")!;
    expect(within(elm).getByLabelText("2 unacknowledged warnings")).toHaveTextContent("2");
    expect(within(oak).queryByLabelText(/unacknowledged warning/)).not.toBeInTheDocument();
  });

  it("reports the badge total to the tab", async () => {
    mockApi({ loans: [warned, matured] });
    const onWarningCountChange = vi.fn();
    show(BOOKKEEPER, onWarningCountChange);
    await waitFor(() => expect(onWarningCountChange).toHaveBeenCalledWith(1));
  });

  it("lists the Loan's warnings with Acknowledge in the detail view", async () => {
    const calls = mockApi({ loans: [warned] });
    show(BOOKKEEPER);
    await userEvent.click(await screen.findByRole("button", { name: "View loan Elm St mortgage" }));
    const list = await screen.findByRole("table", { name: "Loan warnings" });
    expect(within(list).getByText(missedApril.message)).toBeInTheDocument();

    await userEvent.click(within(list).getByRole("button", { name: "Acknowledge missed_payment:2026-04-15" }));

    await waitFor(() =>
      expect(calls.some((c) => c.method === "POST" && decodeURIComponent(c.path).endsWith(
        "/warnings/missed_payment:2026-04-15/acknowledge",
      ))).toBe(true),
    );
    expect(await within(list).findByText("Acknowledged")).toBeInTheDocument();
  });

  it("shows a matured Loan's warnings with Pay out and Renew, and drops both once it is renewed", async () => {
    const maturedWithBalance = {
      key: "matured_with_balance:2024-03-01", kind: "matured_with_balance" as const, date: "2024-03-01",
      message: "Matured on 2024-03-01 with 1,234.56 owing and no Renewal or payout", information: false,
      acknowledged: false, acknowledged_by: null, acknowledged_at: null,
    };
    const owing = { ...matured, current_balance: "1234.56", warnings: [maturedWithBalance], warning_count: 1 };
    const renewed = { ...owing, id: 4, name: "Pine Rd mortgage", renewal_loan_id: 3, renewal_loan_name: "Pine Rd 2024",
      warnings: [], warning_count: 0 };
    mockApi({ loans: [owing, renewed] });
    show(BOOKKEEPER);

    await userEvent.click(await screen.findByRole("button", { name: "View loan Oak Ave mortgage" }));
    let dialog = await screen.findByRole("region", { name: "Oak Ave mortgage" });
    const list = within(dialog).getByRole("table", { name: "Loan warnings" });
    expect(within(list).getByText(maturedWithBalance.message)).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Pay out…" })).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Renew…" })).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Back to Loans" }));

    await userEvent.click(await screen.findByRole("button", { name: "View loan Pine Rd mortgage" }));
    dialog = await screen.findByRole("region", { name: "Pine Rd mortgage" });
    expect(within(dialog).getByText("No warnings.")).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "Pay out…" })).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "Renew…" })).not.toBeInTheDocument();
  });

  it("hides Acknowledge without loans:manage", async () => {
    mockApi({ loans: [warned] });
    show(VIEWER);
    await userEvent.click(await screen.findByRole("button", { name: "View loan Elm St mortgage" }));
    const list = await screen.findByRole("table", { name: "Loan warnings" });
    expect(within(list).getAllByText(/No payment within 5 days/)).toHaveLength(2);
    expect(within(list).queryByRole("button", { name: /Acknowledge/ })).not.toBeInTheDocument();
  });
});
