import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Account } from "../api/accounts";
import { JournalEntriesPanel } from "./JournalEntriesPanel";

afterEach(() => {
  vi.restoreAllMocks();
});

function maybeLedgerSettingsResponse(url: string): Response | undefined {
  if (!url.includes("/ledger-settings")) {
    return undefined;
  }
  return new Response(
    JSON.stringify({
      accounts_receivable_account_id: 3,
      accounts_payable_account_id: 4,
      unearned_revenue_account_id: 5,
      prepaid_expenses_account_id: 6,
      unallocated_debits_account_id: null,
      unallocated_credits_account_id: null,
      default_cheque_credit_account_id: null,
      default_cheque_debit_account_id: null,
      default_cash_account_id: null,
      max_attachment_upload_bytes: 5_242_880,
      max_cheque_series_count: 12,
      scanner_device_uri: null,
      max_scanned_pages: 1,
      scan_dpi: 300,
      scan_color_mode: "greyscale",
      pdf_page_size: "us-letter",
      updated_at: "2026-04-01T00:00:00Z",
    }),
    { status: 200 },
  );
}

function maybeDateRangeResolveResponse(url: string): Response | undefined {
  if (!url.includes("/date-range/resolve")) {
    return undefined;
  }
  const parsed = new URL(url, "http://localhost");
  const expr = parsed.searchParams.get("expr");
  if (expr) {
    const trimmed = expr.trim();
    const iso = /^\d{4}-\d{2}-\d{2}$/.test(trimmed) ? trimmed : "2026-05-06";
    return new Response(JSON.stringify({ date: iso }), { status: 200 });
  }
  return new Response(
    JSON.stringify({ from_date: "2026-01-01", to_date: "2026-05-06" }),
    { status: 200 },
  );
}

const accounts: Account[] = [
  {
    id: 1,
    name: "Cash",
    type: "asset",
    is_active: true,
    created_at: "2026-04-01T00:00:00Z",
    updated_at: "2026-04-01T00:00:00Z",
  },
  {
    id: 2,
    name: "Income",
    type: "revenue",
    is_active: true,
    created_at: "2026-04-01T00:00:00Z",
    updated_at: "2026-04-01T00:00:00Z",
  },
];

const parties = [
  {
    id: 1,
    name: "Acme Yard Maintenance",
    role: "customer",
    is_active: true,
    match_patterns: [],
    created_at: "2026-04-01T00:00:00Z",
    updated_at: "2026-04-01T00:00:00Z",
  },
];

describe("JournalEntriesPanel", () => {
  it("renders header columns in the order that matches body cells", async () => {
    const listPayload = [
      {
        id: 7,
        entry_date: "2026-04-10",
        summary: "Rent accrual",
        description: "Test",
        requires_review: true,
        cheque_id: null,
        created_at: "2026-04-01T00:00:00Z",
        updated_at: "2026-04-01T00:00:00Z",
        debit_side_label: "Cash",
        credit_side_label: "Income",
        party_labels: "Acme Yard Maintenance",
        amount: "25.00",
      },
    ];

    vi.spyOn(global, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/cheques")) {
        return new Response(JSON.stringify({ cheques: [] }), { status: 200 });
      }
      if (url.includes("/accrual-plans")) {
        return new Response(JSON.stringify({ plans: [] }), { status: 200 });
      }
      if (url.includes("/journal-entry-filter-presets")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/journal-entries")) {
        return new Response(JSON.stringify(listPayload), { status: 200 });
      }
      const dateRange = maybeDateRangeResolveResponse(url);
      if (dateRange) {
        return dateRange;
      }
      return new Response("not mocked", { status: 500 });
    });

    render(
      <JournalEntriesPanel
        accounts={accounts}
        parties={parties}
        accountsLoading={false}
        accountsError={null}
        onRefresh={vi.fn()}
      />,
    );

    await screen.findByText("Rent accrual");

    const table = screen.getByRole("table");
    const headerRow = within(table).getAllByRole("row")[0];
    const headerLabels = within(headerRow)
      .getAllByRole("columnheader")
      .map((th) => th.textContent?.trim() ?? "");
    expect(headerLabels).toEqual([
      "Date",
      "Summary",
      "Needs review",
      "Parties",
      "Debit account",
      "Credit account",
      "Amount",
      "",
    ]);

    const bodyRows = within(table).getAllByRole("row").slice(1);
    const bodyCells = within(bodyRows[0]).getAllByRole("cell").map((td) => td.textContent?.trim() ?? "");
    expect(bodyCells.slice(0, 7)).toEqual([
      "2026-04-10",
      "Rent accrual",
      "Yes",
      "Acme Yard Maintenance",
      "Cash",
      "Income",
      "25.00",
    ]);
  });

  it("loads list and completes edit save path", async () => {
    const listPayload = [
      {
        id: 7,
        entry_date: "2026-04-10",
        summary: "Rent accrual",
        description: "Test",
        requires_review: false,
        cheque_id: null,
        created_at: "2026-04-01T00:00:00Z",
        updated_at: "2026-04-01T00:00:00Z",
        debit_side_label: "Cash",
        credit_side_label: "Income",
        party_labels: "Acme Yard Maintenance",
        amount: "25.00",
      },
    ];
    const entryPayload = {
      id: 7,
      entry_date: "2026-04-10",
      summary: "Rent accrual",
      description: "Test",
      requires_review: false,
      cheque_id: null,
      created_at: "2026-04-01T00:00:00Z",
      updated_at: "2026-04-01T00:00:00Z",
      review_messages: [],
      lines: [
        { id: 10, account_id: 1, party_id: 1, amount: "25.00", account_name: "Cash", party_name: "Acme Yard Maintenance" },
        { id: 11, account_id: 2, party_id: 1, amount: "-25.00", account_name: "Income", party_name: "Acme Yard Maintenance" },
      ],
    };

    vi.spyOn(global, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.includes("/cheques")) {
        return new Response(JSON.stringify({ cheques: [] }), { status: 200 });
      }
      if (url.includes("/accrual-plans")) {
        return new Response(JSON.stringify({ plans: [] }), { status: 200 });
      }
      if (url.includes("/journal-entry-filter-presets")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/journal-entries/7/attachments")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (/\/journal-entries\/7\/?$/.test(url)) {
        if (method === "PUT") {
          return new Response(
            JSON.stringify({ ...entryPayload, summary: "Updated summary", description: "Updated" }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify(entryPayload), { status: 200 });
      }
      if (url.includes("/journal-entries")) {
        return new Response(JSON.stringify(listPayload), { status: 200 });
      }
      const ledgerSettings = maybeLedgerSettingsResponse(url);
      if (ledgerSettings) {
        return ledgerSettings;
      }
      const dateRange = maybeDateRangeResolveResponse(url);
      if (dateRange) {
        return dateRange;
      }
      return new Response("not mocked", { status: 500 });
    });

    render(
      <JournalEntriesPanel
        accounts={accounts}
        parties={parties}
        accountsLoading={false}
        accountsError={null}
        onRefresh={vi.fn()}
      />,
    );

    expect(await screen.findByText("Rent accrual")).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /Edit journal entry: Rent accrual/ }));

    expect(await screen.findByRole("heading", { name: "Journal entry details" })).toBeInTheDocument();

    await user.clear(screen.getByLabelText("Entry description"));
    await user.type(screen.getByLabelText("Entry description"), "Updated");

    await user.click(screen.getByRole("button", { name: /Save changes/ }));

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Journal entries" })).toBeInTheDocument();
    });
  });

  it("requests needs_review=true on list when filter checkbox is enabled", async () => {
    const fetchMock = vi.spyOn(global, "fetch").mockResolvedValue(new Response(JSON.stringify([]), { status: 200 }));

    render(
      <JournalEntriesPanel
        accounts={accounts}
        parties={parties}
        accountsLoading={false}
        accountsError={null}
        onRefresh={vi.fn()}
      />,
    );

    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const isPlainJournalEntriesListUrl = (u: unknown) => {
      const s = String(u);
      return (
        s.includes("/journal-entries")
        && !s.includes("/journal-entry-filter-presets")
        && !/\/journal-entries\/\d/.test(s)
      );
    };
    const firstListCall = fetchMock.mock.calls.find(([u]) => isPlainJournalEntriesListUrl(u));
    expect(firstListCall).toBeTruthy();
    expect(String(firstListCall![0])).not.toContain("needs_review");

    const user = userEvent.setup();
    await user.click(screen.getByLabelText("Requires review"));

    await waitFor(() => {
      const listCalls = fetchMock.mock.calls.filter(([u]) => isPlainJournalEntriesListUrl(u));
      const lastUrl = String(listCalls[listCalls.length - 1]![0]);
      expect(lastUrl).toContain("needs_review=true");
    });
  });

  it("shows journal API error text from list failure", async () => {
    vi.spyOn(global, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/accrual-plans")) {
        return new Response(JSON.stringify({ plans: [] }), { status: 200 });
      }
      if (url.includes("/journal-entry-filter-presets")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      return new Response(JSON.stringify({ detail: "service unavailable" }), { status: 503 });
    });

    render(
      <JournalEntriesPanel
        accounts={accounts}
        parties={parties}
        accountsLoading={false}
        accountsError={null}
        onRefresh={vi.fn()}
      />,
    );

    expect(await screen.findByRole("alert")).toHaveTextContent("service unavailable");
  });

  it("opens attachments from list and shows empty state", async () => {
    const listPayload = [
      {
        id: 7,
        entry_date: "2026-04-10",
        summary: "Rent accrual",
        description: "Test",
        requires_review: false,
        cheque_id: null,
        created_at: "2026-04-01T00:00:00Z",
        updated_at: "2026-04-01T00:00:00Z",
        debit_side_label: "Cash",
        credit_side_label: "Income",
        party_labels: "Acme Yard Maintenance",
        amount: "25.00",
      },
    ];

    vi.spyOn(global, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/cheques")) {
        return new Response(JSON.stringify({ cheques: [] }), { status: 200 });
      }
      if (url.includes("/accrual-plans")) {
        return new Response(JSON.stringify({ plans: [] }), { status: 200 });
      }
      if (url.includes("/journal-entry-filter-presets")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/journal-entries/7/attachments")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/journal-entries")) {
        return new Response(JSON.stringify(listPayload), { status: 200 });
      }
      const dateRange = maybeDateRangeResolveResponse(url);
      if (dateRange) {
        return dateRange;
      }
      return new Response("not mocked", { status: 500 });
    });

    render(
      <JournalEntriesPanel
        accounts={accounts}
        parties={parties}
        accountsLoading={false}
        accountsError={null}
        onRefresh={vi.fn()}
      />,
    );

    expect(await screen.findByText("Rent accrual")).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /Attachments for Rent accrual/ }));

    expect(await screen.findByRole("heading", { name: "Attachments" })).toBeInTheDocument();
    expect(await screen.findByText("No attachments yet.")).toBeInTheDocument();
  });

  it("opens attachments from journal entry details header", async () => {
    const listPayload = [
      {
        id: 7,
        entry_date: "2026-04-10",
        summary: "Rent accrual",
        description: "Test",
        requires_review: false,
        cheque_id: null,
        created_at: "2026-04-01T00:00:00Z",
        updated_at: "2026-04-01T00:00:00Z",
        debit_side_label: "Cash",
        credit_side_label: "Income",
        party_labels: "Acme Yard Maintenance",
        amount: "25.00",
      },
    ];
    const entryPayload = {
      id: 7,
      entry_date: "2026-04-10",
      summary: "Rent accrual",
      description: "Test",
      requires_review: false,
      cheque_id: null,
      created_at: "2026-04-01T00:00:00Z",
      updated_at: "2026-04-01T00:00:00Z",
      review_messages: [],
      lines: [
        {
          id: 10,
          account_id: 1,
          party_id: 1,
          amount: "25.00",
          account_name: "Cash",
          party_name: "Acme Yard Maintenance",
        },
        {
          id: 11,
          account_id: 2,
          party_id: 1,
          amount: "-25.00",
          account_name: "Income",
          party_name: "Acme Yard Maintenance",
        },
      ],
    };

    vi.spyOn(global, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/cheques")) {
        return new Response(JSON.stringify({ cheques: [] }), { status: 200 });
      }
      if (url.includes("/accrual-plans")) {
        return new Response(JSON.stringify({ plans: [] }), { status: 200 });
      }
      if (url.includes("/journal-entry-filter-presets")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/journal-entries/7/attachments")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (/\/journal-entries\/7\/?$/.test(url)) {
        return new Response(JSON.stringify(entryPayload), { status: 200 });
      }
      if (url.includes("/journal-entries")) {
        return new Response(JSON.stringify(listPayload), { status: 200 });
      }
      const ledgerSettings = maybeLedgerSettingsResponse(url);
      if (ledgerSettings) {
        return ledgerSettings;
      }
      const dateRange = maybeDateRangeResolveResponse(url);
      if (dateRange) {
        return dateRange;
      }
      return new Response("not mocked", { status: 500 });
    });

    render(
      <JournalEntriesPanel
        accounts={accounts}
        parties={parties}
        accountsLoading={false}
        accountsError={null}
        onRefresh={vi.fn()}
      />,
    );

    const user = userEvent.setup();
    await user.click(
      await screen.findByRole("button", { name: /Edit journal entry: Rent accrual/ }),
    );
    await user.click(await screen.findByRole("button", { name: "Attachments" }));

    expect(await screen.findByRole("heading", { name: "Attachments" })).toBeInTheDocument();
    expect(await screen.findByText("No attachments yet.")).toBeInTheDocument();
  });

  it("unlinks an attachment after confirmation", async () => {
    const listPayload = [
      {
        id: 7,
        entry_date: "2026-04-10",
        summary: "Rent accrual",
        description: "Test",
        requires_review: false,
        cheque_id: null,
        created_at: "2026-04-01T00:00:00Z",
        updated_at: "2026-04-01T00:00:00Z",
        debit_side_label: "Cash",
        credit_side_label: "Income",
        party_labels: "Acme Yard Maintenance",
        amount: "25.00",
      },
    ];
    const att = {
      id: 44,
      summary: "Receipt",
      external_reference: null,
      mime_type: "application/pdf",
      original_filename: "receipt.pdf",
      created_at: "2026-04-01T00:00:00Z",
      updated_at: "2026-04-01T00:00:00Z",
    };
    let attachmentList: typeof att[] = [att];

    vi.spyOn(window, "confirm").mockReturnValue(true);

    const fetchMock = vi.spyOn(global, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.includes("/cheques")) {
        return new Response(JSON.stringify({ cheques: [] }), { status: 200 });
      }
      if (url.includes("/accrual-plans")) {
        return new Response(JSON.stringify({ plans: [] }), { status: 200 });
      }
      if (url.includes("/journal-entry-filter-presets")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/journal-entries/7/attachments/44") && method === "DELETE") {
        attachmentList = [];
        return new Response(null, { status: 204 });
      }
      if (url.includes("/journal-entries/7/attachments")) {
        return new Response(JSON.stringify(attachmentList), { status: 200 });
      }
      if (url.includes("/journal-entries")) {
        return new Response(JSON.stringify(listPayload), { status: 200 });
      }
      const dateRange = maybeDateRangeResolveResponse(url);
      if (dateRange) {
        return dateRange;
      }
      return new Response("not mocked", { status: 500 });
    });

    render(
      <JournalEntriesPanel
        accounts={accounts}
        parties={parties}
        accountsLoading={false}
        accountsError={null}
        onRefresh={vi.fn()}
      />,
    );

    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /Attachments for Rent accrual/ }));
    expect(await screen.findByText("Receipt")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Remove" }));

    await waitFor(() => {
      expect(screen.getByText("No attachments yet.")).toBeInTheDocument();
    });

    const deleteCalls = fetchMock.mock.calls.filter(
      ([u, i]) => String(u).includes("/attachments/44") && (i?.method ?? "GET") === "DELETE",
    );
    expect(deleteCalls.length).toBe(1);
  });

  it("forwards new filter dimensions as repeated query params", async () => {
    const fetchMock = vi.spyOn(global, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/import-batches")) {
        return new Response(
          JSON.stringify([
            {
              id: 1,
              basename: "Stmt.csv",
              loaded_at: "2026-01-01T00:00:00Z",
              is_active: true,
              is_latest_loaded_import: true,
            },
          ]),
          { status: 200 },
        );
      }
      if (url.includes("/accrual-plans")) {
        return new Response(JSON.stringify({ plans: [] }), { status: 200 });
      }
      if (url.includes("/journal-entry-filter-presets")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      return new Response(JSON.stringify([]), { status: 200 });
    });

    render(
      <JournalEntriesPanel
        accounts={accounts}
        parties={parties}
        accountsLoading={false}
        accountsError={null}
        onRefresh={vi.fn()}
      />,
    );

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Filter by accounts" }));
    await user.click(screen.getByRole("checkbox", { name: "Cash" }));
    await user.click(screen.getByRole("checkbox", { name: "Income" }));
    await user.selectOptions(screen.getByLabelText("Filter by cheque association"), ["with_cheque"]);
    await user.type(screen.getByLabelText("Filter amount low"), "10");
    await user.type(screen.getByLabelText("Filter amount high"), "99");
    await user.selectOptions(screen.getByLabelText("Filter by CSV import file basename"), "Stmt.csv");

    await waitFor(() => {
      const listCalls = fetchMock.mock.calls.filter(([u]) => {
        const s = String(u);
        return (
          s.includes("/journal-entries")
          && !s.includes("/journal-entry-filter-presets")
          && !/\/journal-entries\/\d/.test(s)
        );
      });
      const last = String(listCalls[listCalls.length - 1]![0]);
      expect(last).toContain("account_ids=1");
      expect(last).toContain("account_ids=2");
      expect(last).toContain("cheque_association=with_cheque");
      expect(last).toContain("amount_low=10");
      expect(last).toContain("amount_high=99");
      expect(last).toContain("import_basename=Stmt.csv");
    });
  });

  it("saves the current filter as a preset via the save dialog", async () => {
    const createdPreset = {
      id: 11,
      name: "Needs review",
      definition: { needs_review: true },
      created_at: "2026-04-01T00:00:00Z",
      updated_at: "2026-04-01T00:00:00Z",
    };
    let presets: typeof createdPreset[] = [];

    const fetchMock = vi.spyOn(global, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.includes("/accrual-plans")) {
        return new Response(JSON.stringify({ plans: [] }), { status: 200 });
      }
      if (url.includes("/journal-entry-filter-presets")) {
        if (method === "POST") {
          presets = [createdPreset];
          return new Response(JSON.stringify(createdPreset), { status: 201 });
        }
        return new Response(JSON.stringify(presets), { status: 200 });
      }
      if (url.includes("/cheques")) {
        return new Response(JSON.stringify({ cheques: [] }), { status: 200 });
      }
      if (url.includes("/journal-entries")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      const dateRange = maybeDateRangeResolveResponse(url);
      if (dateRange) {
        return dateRange;
      }
      return new Response("not mocked", { status: 500 });
    });

    // jsdom doesn't implement HTMLDialogElement.showModal/close.
    HTMLDialogElement.prototype.showModal = function () {
      this.setAttribute("open", "");
    };
    HTMLDialogElement.prototype.close = function () {
      this.removeAttribute("open");
    };

    render(
      <JournalEntriesPanel
        accounts={accounts}
        parties={parties}
        accountsLoading={false}
        accountsError={null}
        onRefresh={vi.fn()}
      />,
    );

    const user = userEvent.setup();
    await user.click(await screen.findByLabelText("Requires review"));
    await user.click(screen.getByRole("button", { name: /Save current filter as preset/ }));
    await user.type(await screen.findByLabelText("Preset name"), "Needs review");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      const postCalls = fetchMock.mock.calls.filter(([u, i]) => {
        return (
          String(u).includes("/journal-entry-filter-presets") && (i?.method ?? "GET") === "POST"
        );
      });
      expect(postCalls.length).toBe(1);
      const body = JSON.parse(String(postCalls[0]![1]!.body));
      expect(body.name).toBe("Needs review");
      expect(body.definition.needs_review).toBe(true);
    });
  });

  it("confirms before overwriting an existing preset name and uses PUT", async () => {
    const existingPreset = {
      id: 22,
      name: "Cash band",
      definition: { amount_low: 0, amount_high: 100 },
      created_at: "2026-04-01T00:00:00Z",
      updated_at: "2026-04-01T00:00:00Z",
    };

    vi.spyOn(window, "confirm").mockReturnValue(true);

    const fetchMock = vi.spyOn(global, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.includes("/accrual-plans")) {
        return new Response(JSON.stringify({ plans: [] }), { status: 200 });
      }
      if (
        url.includes("/journal-entry-filter-presets/22")
        && method === "PUT"
      ) {
        return new Response(
          JSON.stringify({ ...existingPreset, name: "Cash band" }),
          { status: 200 },
        );
      }
      if (url.includes("/journal-entry-filter-presets")) {
        return new Response(JSON.stringify([existingPreset]), { status: 200 });
      }
      if (url.includes("/cheques")) {
        return new Response(JSON.stringify({ cheques: [] }), { status: 200 });
      }
      if (url.includes("/journal-entries")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      const dateRange = maybeDateRangeResolveResponse(url);
      if (dateRange) {
        return dateRange;
      }
      return new Response("not mocked", { status: 500 });
    });

    HTMLDialogElement.prototype.showModal = function () {
      this.setAttribute("open", "");
    };
    HTMLDialogElement.prototype.close = function () {
      this.removeAttribute("open");
    };

    render(
      <JournalEntriesPanel
        accounts={accounts}
        parties={parties}
        accountsLoading={false}
        accountsError={null}
        onRefresh={vi.fn()}
      />,
    );

    const user = userEvent.setup();
    await waitFor(() =>
      expect(screen.getByRole("option", { name: "Cash band" })).toBeInTheDocument(),
    );
    await user.click(screen.getByRole("button", { name: /Save current filter as preset/ }));
    const nameInput = await screen.findByLabelText("Preset name");
    await user.clear(nameInput);
    await user.type(nameInput, "Cash band");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      const putCalls = fetchMock.mock.calls.filter(([u, i]) => {
        return (
          String(u).includes("/journal-entry-filter-presets/22")
          && (i?.method ?? "GET") === "PUT"
        );
      });
      expect(putCalls.length).toBe(1);
    });
    expect(window.confirm).toHaveBeenCalled();
  });

  it("applying a preset fills filters and clears selection when filters edit manually", async () => {
    const preset = {
      id: 33,
      name: "Needs review only",
      definition: { needs_review: true },
      created_at: "2026-04-01T00:00:00Z",
      updated_at: "2026-04-01T00:00:00Z",
    };

    const fetchMock = vi.spyOn(global, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/accrual-plans")) {
        return new Response(JSON.stringify({ plans: [] }), { status: 200 });
      }
      if (url.includes("/journal-entry-filter-presets")) {
        return new Response(JSON.stringify([preset]), { status: 200 });
      }
      if (url.includes("/cheques")) {
        return new Response(JSON.stringify({ cheques: [] }), { status: 200 });
      }
      return new Response(JSON.stringify([]), { status: 200 });
    });

    render(
      <JournalEntriesPanel
        accounts={accounts}
        parties={parties}
        accountsLoading={false}
        accountsError={null}
        onRefresh={vi.fn()}
      />,
    );

    const user = userEvent.setup();
    const presetSelect = await screen.findByLabelText("Filter preset");
    await user.selectOptions(presetSelect, ["33"]);

    expect(screen.getByLabelText("Requires review")).toBeChecked();
    expect((presetSelect as HTMLSelectElement).value).toBe("33");

    await waitFor(() => {
      const listCalls = fetchMock.mock.calls.filter(([u]) => {
        const s = String(u);
        return (
          s.includes("/journal-entries")
          && !s.includes("/journal-entry-filter-presets")
          && !/\/journal-entries\/\d/.test(s)
        );
      });
      const last = String(listCalls[listCalls.length - 1]![0]);
      expect(last).toContain("needs_review=true");
    });

    await user.click(screen.getByLabelText("Requires review"));
    expect((presetSelect as HTMLSelectElement).value).toBe("");
  });

  it("applies initialImportBasename and forwards import_basename on journal list", async () => {
    const onConsumed = vi.fn();
    const fetchMock = vi.spyOn(global, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/import-batches")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/accrual-plans")) {
        return new Response(JSON.stringify({ plans: [] }), { status: 200 });
      }
      if (url.includes("/journal-entry-filter-presets")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/cheques")) {
        return new Response(JSON.stringify({ cheques: [] }), { status: 200 });
      }
      if (url.includes("/journal-entries") && !/\/journal-entries\/\d/.test(url)) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      const dateRange = maybeDateRangeResolveResponse(url);
      if (dateRange) {
        return dateRange;
      }
      return new Response("not mocked", { status: 500 });
    });

    render(
      <JournalEntriesPanel
        accounts={accounts}
        parties={parties}
        accountsLoading={false}
        accountsError={null}
        onRefresh={vi.fn()}
        initialImportBasename="rent.csv"
        onInitialImportBasenameApplied={onConsumed}
      />,
    );

    await waitFor(() => expect(onConsumed).toHaveBeenCalled());
    await waitFor(() => {
      const listCalls = fetchMock.mock.calls.filter(([u]) => {
        const s = String(u);
        return s.includes("/journal-entries") && s.includes("import_basename=rent.csv");
      });
      expect(listCalls.length).toBeGreaterThan(0);
    });
  });

  it("cycles amount sort on header click and refetches with sort query param", async () => {
    const listPayload = [
      {
        id: 7,
        entry_date: "2026-04-10",
        summary: "Rent accrual",
        description: "Test",
        requires_review: false,
        cheque_id: null,
        created_at: "2026-04-01T00:00:00Z",
        updated_at: "2026-04-01T00:00:00Z",
        debit_side_label: "Cash",
        credit_side_label: "Income",
        party_labels: "—",
        amount: "25.00",
      },
    ];
    const fetchMock = vi.spyOn(global, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/accrual-plans")) {
        return new Response(JSON.stringify({ plans: [] }), { status: 200 });
      }
      if (url.includes("/journal-entry-filter-presets")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/cheques")) {
        return new Response(JSON.stringify({ cheques: [] }), { status: 200 });
      }
      if (url.includes("/journal-entries") && !/\/journal-entries\/\d/.test(url)) {
        return new Response(JSON.stringify(listPayload), { status: 200 });
      }
      const dateRange = maybeDateRangeResolveResponse(url);
      if (dateRange) {
        return dateRange;
      }
      return new Response("not mocked", { status: 500 });
    });

    render(
      <JournalEntriesPanel
        accounts={accounts}
        parties={parties}
        accountsLoading={false}
        accountsError={null}
        onRefresh={vi.fn()}
      />,
    );

    const user = userEvent.setup();
    await screen.findByText("Rent accrual");
    await screen.findByRole("button", { name: "Sort by Amount" });

    await user.click(screen.getByRole("button", { name: "Sort by Amount" }));
    await waitFor(() => {
      const listCalls = fetchMock.mock.calls.filter(([u]) => {
        const s = String(u);
        return (
          s.includes("/journal-entries")
          && !s.includes("/journal-entry-filter-presets")
          && !/\/journal-entries\/\d/.test(s)
        );
      });
      const last = String(listCalls[listCalls.length - 1]![0]);
      expect(last).toContain("sort=amount%3Aasc");
    });

    await user.click(screen.getByRole("button", { name: "Sort by Amount, ascending" }));
    await waitFor(() => {
      const listCalls = fetchMock.mock.calls.filter(([u]) => {
        const s = String(u);
        return (
          s.includes("/journal-entries")
          && !s.includes("/journal-entry-filter-presets")
          && !/\/journal-entries\/\d/.test(s)
        );
      });
      const last = String(listCalls[listCalls.length - 1]![0]);
      expect(last).toContain("sort=amount%3Adesc");
    });

    await user.click(screen.getByRole("button", { name: "Sort by Amount, descending" }));
    await waitFor(() => {
      const listCalls = fetchMock.mock.calls.filter(([u]) => {
        const s = String(u);
        return (
          s.includes("/journal-entries")
          && !s.includes("/journal-entry-filter-presets")
          && !/\/journal-entries\/\d/.test(s)
        );
      });
      const last = String(listCalls[listCalls.length - 1]![0]);
      expect(last).not.toContain("sort=");
    });
  });

  it("applies preset sort keys and saves them with filters", async () => {
    const listPayload = [
      {
        id: 7,
        entry_date: "2026-04-10",
        summary: "Rent accrual",
        description: "Test",
        requires_review: true,
        cheque_id: null,
        created_at: "2026-04-01T00:00:00Z",
        updated_at: "2026-04-01T00:00:00Z",
        debit_side_label: "Cash",
        credit_side_label: "Income",
        party_labels: "Acme Yard Maintenance",
        amount: "25.00",
      },
    ];
    const presetWithSort = {
      id: 44,
      name: "By amount",
      definition: {
        needs_review: true,
        sort: [{ field: "amount", direction: "desc" }],
      },
      created_at: "2026-04-01T00:00:00Z",
      updated_at: "2026-04-01T00:00:00Z",
    };
    const createdPreset = {
      ...presetWithSort,
      id: 45,
      name: "By amount copy",
    };

    const fetchMock = vi.spyOn(global, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.includes("/accrual-plans")) {
        return new Response(JSON.stringify({ plans: [] }), { status: 200 });
      }
      if (url.includes("/journal-entry-filter-presets") && (init?.method ?? "GET") === "POST") {
        return new Response(JSON.stringify(createdPreset), { status: 201 });
      }
      if (url.includes("/journal-entry-filter-presets")) {
        return new Response(JSON.stringify([presetWithSort]), { status: 200 });
      }
      if (url.includes("/cheques")) {
        return new Response(JSON.stringify({ cheques: [] }), { status: 200 });
      }
      if (url.includes("/journal-entries") && !/\/journal-entries\/\d/.test(url)) {
        return new Response(JSON.stringify(listPayload), { status: 200 });
      }
      return new Response(JSON.stringify([]), { status: 200 });
    });

    render(
      <JournalEntriesPanel
        accounts={accounts}
        parties={parties}
        accountsLoading={false}
        accountsError={null}
        onRefresh={vi.fn()}
      />,
    );

    const user = userEvent.setup();
    await screen.findByText("Rent accrual");
    const presetSelect = await screen.findByLabelText("Filter preset");
    await user.selectOptions(presetSelect, ["44"]);

    await waitFor(() => {
      const listCalls = fetchMock.mock.calls.filter(([u]) => {
        const s = String(u);
        return (
          s.includes("/journal-entries")
          && !s.includes("/journal-entry-filter-presets")
          && !/\/journal-entries\/\d/.test(s)
        );
      });
      const last = String(listCalls[listCalls.length - 1]![0]);
      expect(last).toContain("needs_review=true");
      expect(last).toContain("sort=amount%3Adesc");
    });
    expect(screen.getByRole("button", { name: "Sort by Amount, descending" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Save current filter as preset/ }));
    await user.type(screen.getByLabelText("Preset name"), "By amount copy");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      const postCalls = fetchMock.mock.calls.filter(
        ([u, i]) =>
          String(u).includes("/journal-entry-filter-presets")
          && (i?.method ?? "GET") === "POST",
      );
      expect(postCalls.length).toBeGreaterThan(0);
      const body = JSON.parse(String(postCalls[postCalls.length - 1]![1]?.body));
      expect(body.definition.sort).toEqual([{ field: "amount", direction: "desc" }]);
      expect(body.definition.needs_review).toBe(true);
    });
  });

  describe("create settlement confirmation (#222)", () => {
    const arAccount: Account = {
      id: 3,
      name: "Accounts Receivable",
      type: "asset",
      is_active: true,
      created_at: "2026-04-01T00:00:00Z",
      updated_at: "2026-04-01T00:00:00Z",
    };
    const panelAccounts = [...accounts, arAccount];

    const ledgerSettingsPayload = {
      accounts_receivable_account_id: 3,
      accounts_payable_account_id: 4,
      unearned_revenue_account_id: 5,
      prepaid_expenses_account_id: 6,
      unallocated_debits_account_id: null,
      unallocated_credits_account_id: null,
      default_cheque_credit_account_id: null,
      default_cheque_debit_account_id: null,
      default_cash_account_id: null,
      max_attachment_upload_bytes: 5_242_880,
      max_cheque_series_count: 12,
      scanner_device_uri: null,
      max_scanned_pages: 1,
      scan_dpi: 300,
      scan_color_mode: "greyscale",
      pdf_page_size: "us-letter",
      updated_at: "2026-04-01T00:00:00Z",
    };

    const createdEntry = {
      id: 99,
      entry_date: "2026-04-20",
      summary: "Rent receipt",
      description: null,
      requires_review: false,
      cheque_id: null,
      created_at: "2026-04-01T00:00:00Z",
      updated_at: "2026-04-01T00:00:00Z",
      lines: [],
      review_messages: [],
    };

    const previewOffer = {
      party_id: 1,
      party_name: "Acme Yard Maintenance",
      lines: [
        { account_id: 1, party_id: 1, amount: "100.00" },
        { account_id: 3, party_id: 1, amount: "-100.00", obligation_id: 55 },
        { account_id: 2, party_id: 1, amount: "-100.00" },
      ],
      allocations: [
        {
          obligation_id: 55,
          accrual_date: "2026-01-01",
          source_entry_summary: "January rent accrual",
          open_amount: "100.00",
          applied_amount: "100.00",
          settlement_type: "receipt",
        },
      ],
      receipt_cash_amount: "100.00",
      payment_cash_amount: null,
    };

    function defaultListFetch(url: string): Response | undefined {
      if (url.includes("/ledger-settings")) {
        return new Response(JSON.stringify(ledgerSettingsPayload), { status: 200 });
      }
      if (url.includes("/cheques")) {
        return new Response(JSON.stringify({ cheques: [] }), { status: 200 });
      }
      if (url.includes("/accrual-plans")) {
        return new Response(JSON.stringify({ plans: [] }), { status: 200 });
      }
      if (url.includes("/journal-entry-filter-presets")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/journal-entries") && !url.includes("settlement-preview")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      const dateRange = maybeDateRangeResolveResponse(url);
      if (dateRange) {
        return dateRange;
      }
      return undefined;
    }

    async function openNewEntryForm(user: ReturnType<typeof userEvent.setup>) {
      await user.click(await screen.findByLabelText(/Add Journal Entry/));
      await screen.findByRole("heading", { name: "New journal entry" });
    }

    async function fillAndPostBalancedEntry(user: ReturnType<typeof userEvent.setup>) {
      await user.type(screen.getByLabelText("Entry summary"), "Rent receipt");
      const accountSelects = screen
        .getAllByRole("combobox")
        .filter((el) => String(el.getAttribute("aria-label")).startsWith("Account for line"));
      await user.selectOptions(accountSelects[0]!, "1");
      await user.selectOptions(accountSelects[1]!, "2");
      const partySelects = screen
        .getAllByRole("combobox")
        .filter((el) => String(el.getAttribute("aria-label")).startsWith("Party for line"));
      await user.selectOptions(partySelects[0]!, "1");
      const amountInputs = screen.getAllByPlaceholderText("100.00 or -100.00");
      await user.clear(amountInputs[0]!);
      await user.type(amountInputs[0]!, "100.00");
      await user.clear(amountInputs[1]!);
      await user.type(amountInputs[1]!, "-100.00");
      await user.click(screen.getByRole("button", { name: /Post entry/ }));
    }

    it("posts immediately when settlement preview returns no offer", async () => {
      const fetchMock = vi.spyOn(global, "fetch").mockImplementation(async (input, init) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url.includes("/journal-entries/settlement-preview") && method === "POST") {
          return new Response("null", { status: 200 });
        }
        if (url.includes("/journal-entries") && method === "POST") {
          return new Response(JSON.stringify(createdEntry), { status: 201 });
        }
        const fallback = defaultListFetch(url);
        if (fallback) {
          return fallback;
        }
        return new Response("not mocked", { status: 500 });
      });

      render(
        <JournalEntriesPanel
          accounts={panelAccounts}
          parties={parties}
          accountsLoading={false}
          accountsError={null}
          onRefresh={vi.fn()}
        />,
      );

      const user = userEvent.setup();
      await openNewEntryForm(user);
      await fillAndPostBalancedEntry(user);

      await waitFor(() => {
        expect(screen.queryByRole("heading", { name: "New journal entry" })).not.toBeInTheDocument();
      });
      expect(screen.queryByRole("dialog", { name: "Confirm obligation settlement" })).toBeNull();

      const previewCalls = fetchMock.mock.calls.filter(([u, i]) => {
        return String(u).includes("settlement-preview") && (i?.method ?? "GET") === "POST";
      });
      expect(previewCalls).toHaveLength(1);
      const createCalls = fetchMock.mock.calls.filter(([u, i]) => {
        const s = String(u);
        return s.includes("/journal-entries") && !s.includes("settlement-preview") && (i?.method ?? "GET") === "POST";
      });
      expect(createCalls).toHaveLength(1);
      const body = JSON.parse(String(createCalls[0]![1]!.body));
      expect(body.lines.every((l: { obligation_id?: number }) => l.obligation_id == null)).toBe(true);
    });

    it("shows confirmation dialog on offer and posts proposed lines on accept", async () => {
      const fetchMock = vi.spyOn(global, "fetch").mockImplementation(async (input, init) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url.includes("/journal-entries/settlement-preview") && method === "POST") {
          return new Response(JSON.stringify(previewOffer), { status: 200 });
        }
        if (url.includes("/journal-entries") && method === "POST") {
          return new Response(JSON.stringify(createdEntry), { status: 201 });
        }
        const fallback = defaultListFetch(url);
        if (fallback) {
          return fallback;
        }
        return new Response("not mocked", { status: 500 });
      });

      render(
        <JournalEntriesPanel
          accounts={panelAccounts}
          parties={parties}
          accountsLoading={false}
          accountsError={null}
          onRefresh={vi.fn()}
        />,
      );

      const user = userEvent.setup();
      await openNewEntryForm(user);
      await fillAndPostBalancedEntry(user);

      const dialog = await screen.findByRole("dialog", { name: "Confirm obligation settlement" });
      expect(within(dialog).getByRole("heading", { name: "Settle open obligations?" })).toBeInTheDocument();
      expect(within(dialog).getByRole("table", { name: "Settlement allocations" })).toBeInTheDocument();
      expect(within(dialog).getByRole("table", { name: "Proposed journal lines" })).toBeInTheDocument();
      expect(within(dialog).getAllByText("January rent accrual")).toHaveLength(2);
      expect(within(dialog).queryByText("55")).toBeNull();

      await user.click(screen.getByRole("button", { name: /Accept — post with settlement/ }));

      await waitFor(() => {
        expect(screen.queryByRole("dialog", { name: "Confirm obligation settlement" })).toBeNull();
      });

      const createCalls = fetchMock.mock.calls.filter(([u, i]) => {
        const s = String(u);
        return s.includes("/journal-entries") && !s.includes("settlement-preview") && (i?.method ?? "GET") === "POST";
      });
      expect(createCalls).toHaveLength(1);
      const body = JSON.parse(String(createCalls[0]![1]!.body));
      expect(body.lines.some((l: { obligation_id?: number }) => l.obligation_id === 55)).toBe(true);
    });

    it("posts original draft on decline", async () => {
      const fetchMock = vi.spyOn(global, "fetch").mockImplementation(async (input, init) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url.includes("/journal-entries/settlement-preview") && method === "POST") {
          return new Response(JSON.stringify(previewOffer), { status: 200 });
        }
        if (url.includes("/journal-entries") && method === "POST") {
          return new Response(JSON.stringify(createdEntry), { status: 201 });
        }
        const fallback = defaultListFetch(url);
        if (fallback) {
          return fallback;
        }
        return new Response("not mocked", { status: 500 });
      });

      render(
        <JournalEntriesPanel
          accounts={panelAccounts}
          parties={parties}
          accountsLoading={false}
          accountsError={null}
          onRefresh={vi.fn()}
        />,
      );

      const user = userEvent.setup();
      await openNewEntryForm(user);
      await fillAndPostBalancedEntry(user);

      await screen.findByRole("dialog", { name: "Confirm obligation settlement" });
      await user.click(screen.getByRole("button", { name: /Decline — post without settlement/ }));

      await waitFor(() => {
        expect(screen.queryByRole("dialog", { name: "Confirm obligation settlement" })).toBeNull();
      });

      const createCalls = fetchMock.mock.calls.filter(([u, i]) => {
        const s = String(u);
        return s.includes("/journal-entries") && !s.includes("settlement-preview") && (i?.method ?? "GET") === "POST";
      });
      expect(createCalls).toHaveLength(1);
      const body = JSON.parse(String(createCalls[0]![1]!.body));
      expect(body.lines).toHaveLength(2);
      expect(body.lines.every((l: { obligation_id?: number }) => l.obligation_id == null)).toBe(true);
    });

    it("shows collapsed lines in preview when same-day full payment will collapse", async () => {
      const payableAccount: Account = {
        id: 4,
        name: "Accounts Payable",
        type: "liability",
        is_active: true,
        created_at: "2026-04-01T00:00:00Z",
        updated_at: "2026-04-01T00:00:00Z",
      };
      const expenseAccount: Account = {
        id: 5,
        name: "Maintenance and Repairs",
        type: "expense",
        is_active: true,
        created_at: "2026-04-01T00:00:00Z",
        updated_at: "2026-04-01T00:00:00Z",
      };
      const fetchMock = vi.spyOn(global, "fetch").mockImplementation(async (input, init) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url.includes("/journal-entries/settlement-preview") && method === "POST") {
          const request = JSON.parse(String(init?.body));
          const previewCollapseOffer = {
            party_id: 1,
            party_name: "Acme Yard Maintenance",
            lines: [
              { account_id: 1, party_id: 1, amount: "-904.00" },
              { account_id: 4, party_id: 1, amount: "904.00", obligation_id: 88 },
            ],
            allocations: [
              {
                obligation_id: 88,
                accrual_date: request.entry_date,
                source_entry_summary: "2025/6 Snow Removal 2026-02",
                open_amount: "904.00",
                applied_amount: "904.00",
                settlement_type: "payment",
              },
            ],
            receipt_cash_amount: null,
            payment_cash_amount: "904.00",
          };
          return new Response(JSON.stringify(previewCollapseOffer), { status: 200 });
        }
        if (url.includes("/journal-entries") && method === "POST") {
          return new Response(JSON.stringify(createdEntry), { status: 201 });
        }
        const fallback = defaultListFetch(url);
        if (fallback) {
          return fallback;
        }
        return new Response("not mocked", { status: 500 });
      });

      render(
        <JournalEntriesPanel
          accounts={[...panelAccounts, payableAccount, expenseAccount]}
          parties={parties}
          accountsLoading={false}
          accountsError={null}
          onRefresh={vi.fn()}
        />,
      );

      const user = userEvent.setup();
      await openNewEntryForm(user);
      await user.type(screen.getByLabelText("Entry summary"), "Pay Mower Man");
      const accountSelects = screen
        .getAllByRole("combobox")
        .filter((el) => String(el.getAttribute("aria-label")).startsWith("Account for line"));
      await user.selectOptions(accountSelects[0]!, "5");
      await user.selectOptions(accountSelects[1]!, "1");
      const partySelects = screen
        .getAllByRole("combobox")
        .filter((el) => String(el.getAttribute("aria-label")).startsWith("Party for line"));
      await user.selectOptions(partySelects[0]!, "1");
      await user.selectOptions(partySelects[1]!, "1");
      const amountInputs = screen.getAllByPlaceholderText("100.00 or -100.00");
      await user.clear(amountInputs[0]!);
      await user.type(amountInputs[0]!, "904.00");
      await user.clear(amountInputs[1]!);
      await user.type(amountInputs[1]!, "-904.00");
      await user.click(screen.getByRole("button", { name: /Post entry/ }));

      const dialog = await screen.findByRole("dialog", { name: "Confirm obligation settlement" });
      const proposed = within(dialog).getByRole("table", { name: "Proposed journal lines" });
      expect(within(proposed).getByText("Maintenance and Repairs")).toBeInTheDocument();
      expect(within(proposed).queryByText("Accounts Payable")).toBeNull();
      expect(
        within(dialog).getByText(
          "Same-day full settlement collapse applies: allocation is recorded in settlement breakdown; the collapsed journal lines shown here do not carry per-line obligation ids.",
        ),
      ).toBeInTheDocument();

      await user.click(screen.getByRole("button", { name: /Accept — post with settlement/ }));

      await waitFor(() => {
        expect(screen.queryByRole("dialog", { name: "Confirm obligation settlement" })).toBeNull();
      });
      const createCalls = fetchMock.mock.calls.filter(([u, i]) => {
        const s = String(u);
        return s.includes("/journal-entries") && !s.includes("settlement-preview") && (i?.method ?? "GET") === "POST";
      });
      expect(createCalls).toHaveLength(1);
      const body = JSON.parse(String(createCalls[0]![1]!.body));
      expect(body.lines.some((l: { obligation_id?: number }) => l.obligation_id === 88)).toBe(true);
    });

    it("shows collapsed lines in preview when same-day full receipt will collapse", async () => {
      const fetchMock = vi.spyOn(global, "fetch").mockImplementation(async (input, init) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url.includes("/journal-entries/settlement-preview") && method === "POST") {
          const request = JSON.parse(String(init?.body));
          const previewReceiptOffer = {
            party_id: 1,
            party_name: "Acme Yard Maintenance",
            lines: [
              { account_id: 1, party_id: 1, amount: "100.00" },
              { account_id: 3, party_id: 1, amount: "-100.00", obligation_id: 56 },
            ],
            allocations: [
              {
                obligation_id: 56,
                accrual_date: request.entry_date,
                source_entry_summary: "April rent accrual",
                open_amount: "100.00",
                applied_amount: "100.00",
                settlement_type: "receipt",
              },
            ],
            receipt_cash_amount: "100.00",
            payment_cash_amount: null,
          };
          return new Response(JSON.stringify(previewReceiptOffer), { status: 200 });
        }
        if (url.includes("/journal-entries") && method === "POST") {
          return new Response(JSON.stringify(createdEntry), { status: 201 });
        }
        const fallback = defaultListFetch(url);
        if (fallback) {
          return fallback;
        }
        return new Response("not mocked", { status: 500 });
      });

      render(
        <JournalEntriesPanel
          accounts={panelAccounts}
          parties={parties}
          accountsLoading={false}
          accountsError={null}
          onRefresh={vi.fn()}
        />,
      );

      const user = userEvent.setup();
      await openNewEntryForm(user);
      await fillAndPostBalancedEntry(user);

      const dialog = await screen.findByRole("dialog", { name: "Confirm obligation settlement" });
      const proposed = within(dialog).getByRole("table", { name: "Proposed journal lines" });
      expect(within(proposed).getByText("Income")).toBeInTheDocument();
      expect(within(proposed).queryByText("Accounts Receivable")).toBeNull();
      expect(
        within(dialog).getByText(
          "Same-day full settlement collapse applies: allocation is recorded in settlement breakdown; the collapsed journal lines shown here do not carry per-line obligation ids.",
        ),
      ).toBeInTheDocument();

      await user.click(screen.getByRole("button", { name: /Accept — post with settlement/ }));
      await waitFor(() => {
        expect(screen.queryByRole("dialog", { name: "Confirm obligation settlement" })).toBeNull();
      });
      const createCalls = fetchMock.mock.calls.filter(([u, i]) => {
        const s = String(u);
        return s.includes("/journal-entries") && !s.includes("settlement-preview") && (i?.method ?? "GET") === "POST";
      });
      const body = JSON.parse(String(createCalls[0]![1]!.body));
      expect(body.lines.some((l: { obligation_id?: number }) => l.obligation_id === 56)).toBe(true);
    });

    it("does not show dialog when preview is empty (e.g. multi-party)", async () => {
      const fetchMock = vi.spyOn(global, "fetch").mockImplementation(async (input, init) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url.includes("/journal-entries/settlement-preview") && method === "POST") {
          return new Response("null", { status: 200 });
        }
        if (url.includes("/journal-entries") && method === "POST") {
          return new Response(JSON.stringify(createdEntry), { status: 201 });
        }
        const fallback = defaultListFetch(url);
        if (fallback) {
          return fallback;
        }
        return new Response("not mocked", { status: 500 });
      });

      render(
        <JournalEntriesPanel
          accounts={panelAccounts}
          parties={parties}
          accountsLoading={false}
          accountsError={null}
          onRefresh={vi.fn()}
        />,
      );

      const user = userEvent.setup();
      await openNewEntryForm(user);
      await fillAndPostBalancedEntry(user);

      await waitFor(() => {
        expect(screen.queryByRole("heading", { name: "New journal entry" })).not.toBeInTheDocument();
      });
      expect(screen.queryByRole("dialog", { name: "Confirm obligation settlement" })).toBeNull();
      expect(fetchMock.mock.calls.filter(([u]) => String(u).includes("settlement-preview"))).toHaveLength(1);
    });

    it("skips settlement preview when a line has manual obligation_id (#272)", async () => {
      const fetchMock = vi.spyOn(global, "fetch").mockImplementation(async (input, init) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url.includes("/obligations/1")) {
          return new Response(
            JSON.stringify([
              {
                id: 55,
                party_id: 1,
                accrual_plan_id: 7,
                source_entry_id: 10,
                source_entry_date: "2026-01-01",
                source_entry_summary: "January rent",
                obligation_type: "receivable",
                status: "open",
                original_amount: "100.00",
                open_amount: "100.00",
                due_date: null,
              },
            ]),
            { status: 200 },
          );
        }
        if (url.includes("/accrual-plans")) {
          return new Response(
            JSON.stringify({
              plans: [
                {
                  id: 7,
                  name: "Rent plan",
                  direction: "revenue",
                  party_id: 1,
                  target_account_id: 2,
                  frequency: "monthly_day",
                  start_date: "2026-01-01",
                  end_date: "2026-12-31",
                  amount: "100.00",
                  summary_template: "Rent",
                  description_template: null,
                  day_of_week: null,
                  day_of_month: 1,
                  month_of_year: null,
                  business_day_adjust: false,
                  created_at: "2026-01-01T00:00:00Z",
                  updated_at: "2026-01-01T00:00:00Z",
                },
              ],
              filter_options: { party_ids: [1], target_account_ids: [2] },
            }),
            { status: 200 },
          );
        }
        if (url.includes("/journal-entries/settlement-preview") && method === "POST") {
          return new Response(JSON.stringify(previewOffer), { status: 200 });
        }
        if (url.includes("/journal-entries") && method === "POST") {
          return new Response(JSON.stringify(createdEntry), { status: 201 });
        }
        const fallback = defaultListFetch(url);
        if (fallback) {
          return fallback;
        }
        return new Response("not mocked", { status: 500 });
      });

      render(
        <JournalEntriesPanel
          accounts={panelAccounts}
          parties={parties}
          accountsLoading={false}
          accountsError={null}
          onRefresh={vi.fn()}
        />,
      );

      const user = userEvent.setup();
      await openNewEntryForm(user);
      await user.type(screen.getByLabelText("Entry summary"), "Manual settlement");
      const accountSelects = screen
        .getAllByRole("combobox")
        .filter((el) => String(el.getAttribute("aria-label")).startsWith("Account for line"));
      const partySelects = screen
        .getAllByRole("combobox")
        .filter((el) => String(el.getAttribute("aria-label")).startsWith("Party for line"));
      const obligationSelects = screen
        .getAllByRole("combobox")
        .filter((el) => String(el.getAttribute("aria-label")).startsWith("Obligation for line"));
      await user.selectOptions(accountSelects[0]!, "2");
      await user.selectOptions(partySelects[0]!, "1");
      await waitFor(() => {
        expect(obligationSelects[0]!.querySelectorAll("option").length).toBeGreaterThan(1);
      });
      await user.selectOptions(obligationSelects[0]!, "55");
      await user.selectOptions(accountSelects[1]!, "1");
      const amountInputs = screen.getAllByPlaceholderText("100.00 or -100.00");
      await user.clear(amountInputs[1]!);
      await user.type(amountInputs[1]!, "100.00");
      await user.click(screen.getByRole("button", { name: /Post entry/ }));

      await waitFor(() => {
        expect(screen.queryByRole("heading", { name: "New journal entry" })).not.toBeInTheDocument();
      });
      expect(
        fetchMock.mock.calls.filter(([u]) => String(u).includes("settlement-preview")),
      ).toHaveLength(0);
      const createCalls = fetchMock.mock.calls.filter(([u, i]) => {
        const s = String(u);
        return s.includes("/journal-entries") && !s.includes("settlement-preview") && (i?.method ?? "GET") === "POST";
      });
      expect(createCalls).toHaveLength(1);
      const body = JSON.parse(String(createCalls[0]![1]!.body));
      expect(body.lines.some((l: { obligation_id?: number }) => l.obligation_id === 55)).toBe(true);
    });
  });
});
