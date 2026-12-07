import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";

import type { LoanSchedule } from "../api/loans";
import { LoanScheduleView } from "./LoanScheduleView";

const view: LoanSchedule = {
  loan_id: 1,
  as_of: "2026-04-01",
  actual_rows: [
    {
      date: "2026-01-15", kind: "reconciliation_adjustment", entry_id: 1,
      description: "Opening balance adjustment: Elm St mortgage", amount: "100000.00", balance: "100000.00",
    },
    {
      date: "2026-02-15", kind: "interest_charge", entry_id: 3,
      description: "Interest charge: Elm St mortgage", amount: "493.86", balance: "100493.86",
    },
    { date: "2026-02-15", kind: "payment", entry_id: 2, description: "Mortgage payment", amount: "-639.81", balance: "99854.05" },
  ],
  unposted_interest: "274.91",
  projected_rows: [
    { date: "2026-04-15", kind: "payment", payment: "639.81", interest: "217.51", principal: "422.30", balance: "99559.99" },
    { date: "2027-01-15", kind: "payment", payment: "639.81", interest: "489.00", principal: "150.81", balance: "97000.00" },
  ],
  interest_by_year: [
    { year: 2026, posted_interest: "493.86", projected_interest: "4935.10" },
    { year: 2027, posted_interest: "0.00", projected_interest: "5801.22" },
  ],
  balance_at_maturity: "89836.47",
};

function mockSchedule(body: unknown = view, status = 200) {
  return vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json(body, { status }));
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Loan schedule view", () => {
  it("styles posted rows differently from projected rows", async () => {
    const fetch = mockSchedule();
    render(<LoanScheduleView loanId={1} />);
    const table = await screen.findByRole("table", { name: "Loan schedule" });
    expect(String(fetch.mock.calls[0][0])).toMatch(/\/loans\/1\/schedule$/);

    const posted = within(table).getByRole("row", { name: /Mortgage payment/ });
    const projected = within(table).getByRole("row", { name: /2026-04-15/ });
    expect(posted).toHaveClass("loan-schedule-posted");
    expect(projected).toHaveClass("loan-schedule-projected");
    expect(posted.className).not.toContain("loan-schedule-projected");
    expect(within(projected).getByText("Projected")).toBeInTheDocument();
    expect(within(posted).getByText("Payment")).toBeInTheDocument();
    expect(within(table).getByRole("row", { name: /Interest charge: Elm St mortgage/ })).toHaveTextContent("493.86");
  });

  it("shows a balance only on the last row of each date", async () => {
    const same: LoanSchedule = {
      ...view,
      projected_rows: [
        { date: "2026-02-15", kind: "interest_adjustment", payment: "0.00", interest: "10.00", principal: "0.00", balance: "99864.05" },
        ...view.projected_rows,
      ],
    };
    mockSchedule(same);
    render(<LoanScheduleView loanId={1} />);
    const table = await screen.findByRole("table", { name: "Loan schedule" });
    const balanceOf = (name: RegExp) => {
      const cells = within(within(table).getByRole("row", { name })).getAllByRole("cell");
      return cells[cells.length - 1].textContent;
    };
    expect(balanceOf(/Interest charge: Elm St mortgage/)).toBe("");
    expect(balanceOf(/Mortgage payment/)).toBe("");
    expect(balanceOf(/Projected interest adjustment/)).toBe("99,864.05");
    expect(balanceOf(/Opening balance adjustment/)).toBe("100,000.00");
    expect(balanceOf(/2026-04-15/)).toBe("99,559.99");
    expect(table).not.toHaveTextContent("100,493.86");
    expect(table).not.toHaveTextContent("99,854.05");
  });

  it("has no Principal column", async () => {
    mockSchedule();
    render(<LoanScheduleView loanId={1} />);
    const table = await screen.findByRole("table", { name: "Loan schedule" });
    expect(within(table).queryByRole("columnheader", { name: "Principal" })).not.toBeInTheDocument();
    expect(within(table).getAllByRole("columnheader")).toHaveLength(7);
    expect(table).not.toHaveTextContent("422.30");
  });

  it("shows the unposted interest, the year subtotals and the balance at maturity", async () => {
    mockSchedule();
    render(<LoanScheduleView loanId={1} />);
    expect(await screen.findByText(/Interest not yet posted/)).toHaveTextContent("274.91");
    expect(screen.getByText(/Balance at maturity/)).toHaveTextContent("89,836.47");

    const years = screen.getByRole("table", { name: "Interest by calendar year" });
    const y2026 = within(years).getByRole("row", { name: /2026/ });
    expect(within(y2026).getAllByRole("cell").map((c) => c.textContent)).toEqual(["2026", "493.86", "4,935.10", "5,428.96"]);
    const y2027 = within(years).getByRole("row", { name: /2027/ });
    expect(within(y2027).getAllByRole("cell").map((c) => c.textContent)).toEqual(["2027", "0.00", "5,801.22", "5,801.22"]);
    expect(screen.getByRole("heading", { name: "Interest by calendar year" })).toBeInTheDocument();
    expect(within(years).getByRole("columnheader", { name: "Unposted" })).toBeInTheDocument();
    expect(within(years).getByRole("columnheader", { name: "Posted" })).toBeInTheDocument();
    expect(within(years).getByRole("columnheader", { name: "Projected" })).toBeInTheDocument();
  });

  it("links to the CSV export", async () => {
    mockSchedule();
    render(<LoanScheduleView loanId={1} />);
    const link = await screen.findByRole("link", { name: "Export CSV" });
    expect(link.getAttribute("href")).toMatch(/\/loans\/1\/schedule\?format=csv$/);
  });

  it("reports a failure to load", async () => {
    mockSchedule({ detail: "loan 1 not found" }, 404);
    render(<LoanScheduleView loanId={1} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("loan 1 not found");
  });
});
