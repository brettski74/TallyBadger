import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Loan, LoanWarning } from "../api/loans";
import { BOOKKEEPER, VIEWER, renderSignedInAs } from "../test/signedInAs";
import { LoanWarningsSection } from "./LoanWarningsSection";

function warning(over: Partial<LoanWarning>): LoanWarning {
  return {
    key: "missed_payment:2026-04-15", kind: "missed_payment", date: "2026-04-15",
    message: "No payment within 5 days of the payment of 639.81 scheduled for 2026-04-15",
    information: false, acknowledged: false, acknowledged_by: null, acknowledged_at: null, ...over,
  };
}

const missed = warning({});
const prepaid = warning({
  key: "prepayment:2026-04-30", kind: "prepayment", date: "2026-04-30", information: true,
  message: "The payment of 5000.00 on 2026-04-30 has no scheduled payment within 5 days",
});
const shortDone = warning({
  key: "short_payment:2026-03-15", kind: "short_payment", date: "2026-03-15", acknowledged: true,
  acknowledged_by: "brett", acknowledged_at: "2026-04-02T10:00:00Z",
  message: "The payment of 500.00 on 2026-03-15 is 139.81 short of the 639.81 scheduled for 2026-03-15",
});

function loan(warnings: LoanWarning[]): Loan {
  return {
    id: 1, name: "Elm St mortgage", warnings, warning_count: warnings.filter((w) => !w.acknowledged).length,
  } as Loan;
}

function show(permissions: string[], l: Loan, onChanged = vi.fn()) {
  renderSignedInAs(permissions, <LoanWarningsSection loan={l} onChanged={onChanged} />);
  return onChanged;
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Loan warnings", () => {
  it("lists each warning with its kind, date and message, information and acknowledged ones marked", () => {
    show(BOOKKEEPER, loan([shortDone, missed, prepaid]));
    const table = screen.getByRole("table", { name: "Loan warnings" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((r) => within(r).getAllByRole("cell")[0].textContent)).toEqual([
      "2026-03-15", "2026-04-15", "2026-04-30",
    ]);
    expect(within(rows[0]).getByText(/Short payment/)).toBeInTheDocument();
    expect(within(rows[0]).getByText(/Acknowledged by brett/)).toBeInTheDocument();
    expect(within(rows[1]).getByText(/Missed payment/)).toBeInTheDocument();
    expect(within(rows[1]).getByText(missed.message)).toBeInTheDocument();
    expect(within(rows[2]).getByText(/Prepayment/)).toBeInTheDocument();
    expect(within(rows[2]).getByText(/Information/)).toBeInTheDocument();
  });

  it("says so when the Loan has no warnings", () => {
    show(BOOKKEEPER, loan([]));
    expect(screen.getByText("No warnings.")).toBeInTheDocument();
  });

  it("acknowledges a warning and hands back the updated Loan", async () => {
    const updated = loan([{ ...missed, acknowledged: true, acknowledged_by: "brett" }]);
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json(updated));
    const onChanged = show(BOOKKEEPER, loan([missed]));

    await userEvent.click(screen.getByRole("button", { name: "Acknowledge missed_payment:2026-04-15" }));

    await waitFor(() => expect(onChanged).toHaveBeenCalledWith(updated));
    const [url, init] = fetch.mock.calls[0];
    expect(String(url)).toMatch(/\/loans\/1\/warnings\/missed_payment%3A2026-04-15\/acknowledge$/);
    expect(init?.method).toBe("POST");
  });

  it("offers Acknowledge only on unacknowledged warnings", () => {
    show(BOOKKEEPER, loan([shortDone, missed]));
    expect(screen.getAllByRole("button", { name: /^Acknowledge / })).toHaveLength(1);
  });

  it("shows the warnings but hides Acknowledge without loans:manage", () => {
    show(VIEWER, loan([missed]));
    expect(screen.getByText(missed.message)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Acknowledge/ })).not.toBeInTheDocument();
  });

  it("shows why an acknowledgement failed", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      Response.json({ detail: 'Loan "Elm St mortgage" has no warning missed_payment:2026-04-15' }, { status: 404 }),
    );
    const onChanged = show(BOOKKEEPER, loan([missed]));

    await userEvent.click(screen.getByRole("button", { name: /Acknowledge/ }));

    expect(await screen.findByText(/has no warning/)).toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });
});
