import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Account } from "../api/accounts";
import { ConfigurationSection } from "./ConfigurationSection";

afterEach(() => {
  vi.restoreAllMocks();
});

const accounts: Account[] = [
  { id: 1, name: "Cash", type: "asset", is_active: true, created_at: "", updated_at: "" },
  { id: 2, name: "A/R", type: "asset", is_active: true, created_at: "", updated_at: "" },
  { id: 12, name: "Legacy A/R", type: "asset", is_active: false, created_at: "", updated_at: "" },
  { id: 3, name: "A/P", type: "liability", is_active: true, created_at: "", updated_at: "" },
  { id: 13, name: "Old Payable", type: "liability", is_active: false, created_at: "", updated_at: "" },
  { id: 4, name: "Unearned", type: "liability", is_active: true, created_at: "", updated_at: "" },
  { id: 5, name: "Prepaid", type: "asset", is_active: true, created_at: "", updated_at: "" },
  { id: 15, name: "Legacy Prepaid", type: "asset", is_active: false, created_at: "", updated_at: "" },
  { id: 10, name: "Unallocated Debits", type: "suspense", is_active: true, created_at: "", updated_at: "" },
  { id: 11, name: "Unallocated Credits", type: "suspense", is_active: true, created_at: "", updated_at: "" },
  { id: 20, name: "Stale suspense", type: "suspense", is_active: false, created_at: "", updated_at: "" },
];

describe("ConfigurationSection", () => {
  it("loads ledger settings and saves all six account roles", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            accounts_receivable_account_id: null,
            accounts_payable_account_id: null,
            unearned_revenue_account_id: null,
            prepaid_expenses_account_id: null,
            unallocated_debits_account_id: null,
            unallocated_credits_account_id: null,
            pdf_page_size: "us-letter",
            updated_at: "2026-01-01T00:00:00Z",
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            accounts_receivable_account_id: 2,
            accounts_payable_account_id: 3,
            unearned_revenue_account_id: 4,
            prepaid_expenses_account_id: 5,
            unallocated_debits_account_id: 10,
            unallocated_credits_account_id: 11,
            pdf_page_size: "us-letter",
            updated_at: "2026-01-02T00:00:00Z",
          }),
          { status: 200 },
        ),
      );

    render(<ConfigurationSection accounts={accounts} />);
    const user = userEvent.setup();

    await waitFor(() => {
      expect(screen.getByLabelText("Accounts receivable")).toBeInTheDocument();
    });

    await user.selectOptions(screen.getByLabelText("Accounts receivable"), "2");
    await user.selectOptions(screen.getByLabelText("Accounts payable"), "3");
    await user.selectOptions(screen.getByLabelText("Unearned revenue"), "4");
    await user.selectOptions(screen.getByLabelText("Prepaid expenses"), "5");
    await user.selectOptions(screen.getByLabelText("Unallocated debits (default debit side)"), "10");
    await user.selectOptions(screen.getByLabelText("Unallocated credits (default credit side)"), "11");
    await user.click(screen.getByRole("button", { name: /Save configuration/i }));

    const patchCall = (globalThis.fetch as ReturnType<typeof vi.spyOn>).mock.calls.find(
      (c) => (c[1] as RequestInit | undefined)?.method === "PATCH",
    );
    expect(patchCall).toBeTruthy();
    expect(JSON.parse(String(patchCall![1]!.body))).toEqual({
      accounts_receivable_account_id: 2,
      accounts_payable_account_id: 3,
      unearned_revenue_account_id: 4,
      prepaid_expenses_account_id: 5,
      default_cash_account_id: null,
      unallocated_debits_account_id: 10,
      unallocated_credits_account_id: 11,
      scanner_device_uri: null,
      max_scanned_pages: null,
      scan_dpi: null,
      pdf_page_size: "us-letter",
    });
  });

  it("saves PDF page size from the Reports section", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            accounts_receivable_account_id: null,
            accounts_payable_account_id: null,
            unearned_revenue_account_id: null,
            prepaid_expenses_account_id: null,
            unallocated_debits_account_id: null,
            unallocated_credits_account_id: null,
            pdf_page_size: "us-letter",
            updated_at: "2026-01-01T00:00:00Z",
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            accounts_receivable_account_id: null,
            accounts_payable_account_id: null,
            unearned_revenue_account_id: null,
            prepaid_expenses_account_id: null,
            unallocated_debits_account_id: null,
            unallocated_credits_account_id: null,
            pdf_page_size: "a4",
            updated_at: "2026-01-02T00:00:00Z",
          }),
          { status: 200 },
        ),
      );

    render(<ConfigurationSection accounts={accounts} />);
    const user = userEvent.setup();

    await waitFor(() => {
      expect(screen.getByLabelText("PDF page size")).toHaveValue("us-letter");
    });

    await user.selectOptions(screen.getByLabelText("PDF page size"), "a4");
    await user.click(screen.getByRole("button", { name: /Save configuration/i }));

    const patchCall = (globalThis.fetch as ReturnType<typeof vi.spyOn>).mock.calls.find(
      (c) => (c[1] as RequestInit | undefined)?.method === "PATCH",
    );
    expect(JSON.parse(String(patchCall![1]!.body))).toMatchObject({ pdf_page_size: "a4" });
  });

  it("loads and saves default cash account for accrual settlement", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            accounts_receivable_account_id: null,
            accounts_payable_account_id: null,
            unearned_revenue_account_id: null,
            prepaid_expenses_account_id: null,
            default_cash_account_id: null,
            unallocated_debits_account_id: null,
            unallocated_credits_account_id: null,
            pdf_page_size: "us-letter",
            updated_at: "2026-01-01T00:00:00Z",
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            accounts_receivable_account_id: null,
            accounts_payable_account_id: null,
            unearned_revenue_account_id: null,
            prepaid_expenses_account_id: null,
            default_cash_account_id: 1,
            unallocated_debits_account_id: null,
            unallocated_credits_account_id: null,
            pdf_page_size: "us-letter",
            updated_at: "2026-01-02T00:00:00Z",
          }),
          { status: 200 },
        ),
      );

    render(<ConfigurationSection accounts={accounts} />);
    const user = userEvent.setup();

    await waitFor(() => {
      expect(screen.getByLabelText("Default cash account (accrual settlement)")).toBeInTheDocument();
    });

    await user.selectOptions(screen.getByLabelText("Default cash account (accrual settlement)"), "1");
    await user.click(screen.getByRole("button", { name: /Save configuration/i }));

    const patchCall = (globalThis.fetch as ReturnType<typeof vi.spyOn>).mock.calls.find(
      (c) => (c[1] as RequestInit | undefined)?.method === "PATCH",
    );
    expect(patchCall).toBeTruthy();
    expect(JSON.parse(String(patchCall![1]!.body))).toMatchObject({
      default_cash_account_id: 1,
    });
  });

  it("excludes settlement role accounts from the default cash account picker", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          accounts_receivable_account_id: 2,
          accounts_payable_account_id: 3,
          unearned_revenue_account_id: 4,
          prepaid_expenses_account_id: 5,
          default_cash_account_id: null,
          unallocated_debits_account_id: null,
          unallocated_credits_account_id: null,
          pdf_page_size: "us-letter",
          updated_at: "2026-01-01T00:00:00Z",
        }),
        { status: 200 },
      ),
    );

    render(<ConfigurationSection accounts={accounts} />);

    await waitFor(() => {
      expect(screen.getByLabelText("Default cash account (accrual settlement)")).toBeInTheDocument();
    });

    const cashOptions = Array.from(
      screen.getByLabelText("Default cash account (accrual settlement)").querySelectorAll("option"),
    ).map((o) => o.textContent);
    expect(cashOptions).toContain("No default");
    expect(cashOptions).toContain("Cash");
    expect(cashOptions.some((t) => t?.includes("A/R"))).toBe(false);
    expect(cashOptions.some((t) => t?.includes("A/P"))).toBe(false);
    expect(cashOptions.some((t) => t?.includes("Unearned"))).toBe(false);
    expect(cashOptions.some((t) => t?.includes("Prepaid"))).toBe(false);
  });

  it("shows inactive account in a role dropdown only when that setting already points at it", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          accounts_receivable_account_id: 12,
          accounts_payable_account_id: 3,
          unearned_revenue_account_id: 4,
          prepaid_expenses_account_id: 15,
          unallocated_debits_account_id: 20,
          unallocated_credits_account_id: 11,
          updated_at: "2026-01-01T00:00:00Z",
        }),
        { status: 200 },
      ),
    );

    render(<ConfigurationSection accounts={accounts} />);

    await waitFor(() => {
      expect(screen.getByLabelText("Accounts receivable")).toHaveValue("12");
    });

    expect(screen.getByLabelText("Prepaid expenses")).toHaveValue("15");
    const prepaidOptions = Array.from(
      screen.getByLabelText("Prepaid expenses").querySelectorAll("option"),
    ).map((o) => o.textContent);
    expect(prepaidOptions.some((t) => t?.includes("Legacy Prepaid") && t?.includes("inactive"))).toBe(
      true,
    );

    const arOptions = Array.from(
      screen.getByLabelText("Accounts receivable").querySelectorAll("option"),
    ).map((o) => o.textContent);
    expect(arOptions.some((t) => t?.includes("Legacy A/R") && t?.includes("inactive"))).toBe(true);

    const apOptions = Array.from(screen.getByLabelText("Accounts payable").querySelectorAll("option")).map(
      (o) => o.textContent,
    );
    expect(apOptions.some((t) => t?.includes("Old Payable"))).toBe(false);

    const drOptions = Array.from(
      screen.getByLabelText("Unallocated debits (default debit side)").querySelectorAll("option"),
    ).map((o) => o.textContent);
    expect(drOptions.some((t) => t?.includes("Stale suspense") && t?.includes("inactive"))).toBe(true);

    const crOptions = Array.from(
      screen.getByLabelText("Unallocated credits (default credit side)").querySelectorAll("option"),
    ).map((o) => o.textContent);
    expect(crOptions.some((t) => t?.includes("Stale suspense"))).toBe(false);
  });

  function ledgerSettingsResponse() {
    return new Response(
      JSON.stringify({
        accounts_receivable_account_id: null,
        accounts_payable_account_id: null,
        unearned_revenue_account_id: null,
        prepaid_expenses_account_id: null,
        unallocated_debits_account_id: null,
        unallocated_credits_account_id: null,
        pdf_page_size: "us-letter",
        updated_at: "2026-01-01T00:00:00Z",
      }),
      { status: 200 },
    );
  }

  it("shows each ledger settings validation error in its own error-text box", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(ledgerSettingsResponse())
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            detail: {
              message: "Ledger settings validation failed",
              errors: [
                'Settlement role "Accounts payable" requires a liability account. "Cash" (1) is an asset account.',
                'Settlement role "Prepaid expenses" requires an asset account. "A/P" (3) is a liability account.',
              ],
            },
          }),
          { status: 422 },
        ),
      );

    render(<ConfigurationSection accounts={accounts} />);
    const user = userEvent.setup();

    await waitFor(() => {
      expect(screen.getByLabelText("Accounts receivable")).toBeInTheDocument();
    });

    await user.selectOptions(screen.getByLabelText("Accounts payable"), "3");
    await user.selectOptions(screen.getByLabelText("Prepaid expenses"), "5");
    await user.click(screen.getByRole("button", { name: /Save configuration/i }));

    await waitFor(() => {
      expect(screen.getAllByRole("alert")).toHaveLength(2);
    });
    const alerts = screen.getAllByRole("alert");
    expect(alerts[0]).toHaveClass("error-text");
    expect(alerts[0]).toHaveTextContent('Settlement role "Accounts payable"');
    expect(alerts[1]).toHaveClass("error-text");
    expect(alerts[1]).toHaveTextContent('Settlement role "Prepaid expenses"');
  });

  it("restore success without deprecation shows only generic success", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(ledgerSettingsResponse())
      .mockResolvedValueOnce(new Response(JSON.stringify({ status: "imported" }), { status: 200 }));

    render(<ConfigurationSection accounts={accounts} />);
    const user = userEvent.setup();

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Restore from backup/i })).toBeInTheDocument();
    });

    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(["zip"], "snap.zip", { type: "application/zip" });
    await user.upload(input, file);

    await waitFor(() => {
      expect(screen.getByText(/Restore finished successfully/i)).toBeInTheDocument();
    });
    expect(screen.queryByText(/deprecated/i)).not.toBeInTheDocument();
  });

  it("restore success shows deprecation warning after success line", async () => {
    const deprecation =
      "This backup uses snapshot format version 1.5.0. Support is deprecated.";
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(ledgerSettingsResponse())
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ status: "imported", format_deprecation_warning: deprecation }),
          { status: 200 },
        ),
      );

    render(<ConfigurationSection accounts={accounts} />);
    const user = userEvent.setup();

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Restore from backup/i })).toBeInTheDocument();
    });

    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    await user.upload(input, new File(["zip"], "snap.zip", { type: "application/zip" }));

    await waitFor(() => {
      expect(screen.getByText(deprecation)).toBeInTheDocument();
    });
    const success = screen.getByText(/Restore finished successfully/i);
    const warning = screen.getByText(deprecation);
    expect(warning).toHaveClass("error-text");
    expect(warning).toHaveAttribute("role", "alert");
    expect(
      success.compareDocumentPosition(warning) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("restore failure shows error only, not deprecation warning", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(ledgerSettingsResponse())
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "Unsupported format" }), { status: 400 }));

    render(<ConfigurationSection accounts={accounts} />);
    const user = userEvent.setup();

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Restore from backup/i })).toBeInTheDocument();
    });

    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    await user.upload(input, new File(["zip"], "bad.zip", { type: "application/zip" }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(/Unsupported format/i);
    });
    expect(screen.queryByText(/Restore finished successfully/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/deprecated/i)).not.toBeInTheDocument();
  });

  it("export scope offers complete, data, configuration and financial", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(ledgerSettingsResponse());

    render(<ConfigurationSection accounts={accounts} />);

    const scope = await screen.findByLabelText(/Export scope/i);
    const values = Array.from((scope as HTMLSelectElement).options).map((o) => o.value);
    expect(values).toEqual(["complete", "data", "configuration", "financial"]);
    expect(scope).toHaveValue("complete");
  });

  it("restoring a complete backup offers Skip user data and sends it", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(ledgerSettingsResponse())
      .mockResolvedValueOnce(new Response(JSON.stringify({ status: "imported" }), { status: 200 }));

    render(<ConfigurationSection accounts={accounts} />);
    const user = userEvent.setup();
    await screen.findByRole("button", { name: /Restore from backup/i });
    expect(screen.queryByLabelText(/Skip user data/i)).not.toBeInTheDocument();

    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    await user.upload(input, new File(["gz"], "tallybadger-complete-20260101-120000.tar.gz", { type: "application/gzip" }));

    const skip = await screen.findByLabelText(/Skip user data/i);
    expect(skip).not.toBeChecked();
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    await user.click(skip);
    await user.click(screen.getByRole("button", { name: /^Restore$/ }));

    await screen.findByText(/Restore finished successfully/i);
    const url = String(fetchSpy.mock.calls[1][0]);
    expect(url).toContain("restore_mode=abort");
    expect(url).toContain("skip_user_data=true");
    expect(screen.queryByLabelText(/Skip user data/i)).not.toBeInTheDocument();
  });

  it("restoring a complete backup without Skip user data restores users too", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(ledgerSettingsResponse())
      .mockResolvedValueOnce(new Response(JSON.stringify({ status: "imported" }), { status: 200 }));

    render(<ConfigurationSection accounts={accounts} />);
    const user = userEvent.setup();
    await screen.findByRole("button", { name: /Restore from backup/i });

    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    await user.upload(input, new File(["gz"], "tallybadger-complete-20260101-120000.tar.gz", { type: "application/gzip" }));
    await user.click(await screen.findByRole("button", { name: /^Restore$/ }));

    await screen.findByText(/Restore finished successfully/i);
    expect(String(fetchSpy.mock.calls[1][0])).not.toContain("skip_user_data");
  });

  it("cancelling a staged complete restore sends nothing", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(ledgerSettingsResponse());

    render(<ConfigurationSection accounts={accounts} />);
    const user = userEvent.setup();
    await screen.findByRole("button", { name: /Restore from backup/i });

    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    await user.upload(input, new File(["gz"], "tallybadger-complete-20260101-120000.tar.gz", { type: "application/gzip" }));
    await user.click(await screen.findByRole("button", { name: /Cancel/i }));

    expect(screen.queryByLabelText(/Skip user data/i)).not.toBeInTheDocument();
    expect(fetchSpy).toHaveBeenCalledTimes(1);
  });

  it("restoring a data backup imports at once without Skip user data", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(ledgerSettingsResponse())
      .mockResolvedValueOnce(new Response(JSON.stringify({ status: "imported" }), { status: 200 }));

    render(<ConfigurationSection accounts={accounts} />);
    const user = userEvent.setup();
    await screen.findByRole("button", { name: /Restore from backup/i });

    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    await user.upload(input, new File(["gz"], "tallybadger-data-20260101-120000.tar.gz", { type: "application/gzip" }));

    await screen.findByText(/Restore finished successfully/i);
    expect(screen.queryByLabelText(/Skip user data/i)).not.toBeInTheDocument();
    expect(String(fetchSpy.mock.calls[1][0])).not.toContain("skip_user_data");
  });

  it("restore shows the response's warnings", async () => {
    const warning = "Dropped unknown permission 'ghosts:haunt' from Role 'Clerk'.";
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(ledgerSettingsResponse())
      .mockResolvedValueOnce(new Response(JSON.stringify({ status: "imported", warnings: [warning] }), { status: 200 }));

    render(<ConfigurationSection accounts={accounts} />);
    const user = userEvent.setup();
    await screen.findByRole("button", { name: /Restore from backup/i });

    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    await user.upload(input, new File(["zip"], "snap.zip", { type: "application/zip" }));

    expect(await screen.findByText(warning)).toBeInTheDocument();
  });
});
