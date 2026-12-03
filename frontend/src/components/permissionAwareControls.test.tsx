import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Account } from "../api/accounts";
import { ADMINISTRATOR, BOOKKEEPER, VIEWER, renderSignedInAs } from "../test/signedInAs";
import { AccountsSection } from "./AccountsSection";
import { ConfigurationSection } from "./ConfigurationSection";
import { JournalEntriesPanel } from "./JournalEntriesPanel";
import { PartiesSection } from "./PartiesSection";

const cash: Account = {
  id: 1, name: "Cash", type: "asset", is_active: true, created_at: "", updated_at: "",
};

const income: Account = {
  id: 2, name: "Income", type: "revenue", is_active: true, created_at: "", updated_at: "",
};

const rent = {
  id: 7, entry_date: "2026-04-10", summary: "Rent", description: "", requires_review: false, cheque_id: null,
  created_at: "", updated_at: "", debit_side_label: "Cash", credit_side_label: "Income", party_labels: "",
  amount: "25.00",
};

let journalListResponse: () => Response = () => Response.json([rent]);

const party = {
  id: 7, name: "Acme", kind: "organization", is_active: true, is_customer: true, is_supplier: false,
  created_at: "", updated_at: "",
};

beforeEach(() => {
  journalListResponse = () => Response.json([rent]);
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = input.toString();
    if (url.endsWith("/parties") || url.includes("/parties?")) return Response.json([party]);
    if (url.includes("/cheques")) return Response.json({ cheques: [] });
    if (url.includes("/accrual-plans")) return Response.json({ plans: [] });
    if (url.includes("/date-range/resolve")) return Response.json({ from_date: "2026-01-01", to_date: "2026-05-06" });
    if (url.includes("/journal-entries/7/attachments")) return Response.json([]);
    if (url.includes("/journal-entry-filter-presets")) return Response.json([]);
    if (url.includes("/journal-entries")) return journalListResponse();
    if (url.endsWith("/ledger-settings")) return Response.json({ pdf_page_size: "us-letter", updated_at: "" });
    return Response.json([]);
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

function renderAccounts(permissions: string[]) {
  renderSignedInAs(
    permissions,
    <AccountsSection
      accounts={[cash]}
      loading={false}
      error={null}
      onAccountCreated={() => {}}
      onAccountUpdated={() => {}}
    />,
  );
}

describe("Accounts controls by Permission", () => {
  it("an Administrator may create, edit and deactivate", () => {
    renderAccounts(ADMINISTRATOR);
    expect(screen.getByRole("button", { name: /Create account/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Edit account Cash" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Deactivate account Cash" })).toBeInTheDocument();
  });

  it("a Viewer sees the account but no create, edit or deactivate", () => {
    renderAccounts(VIEWER);
    expect(screen.getByText("Cash")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Create account/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit account Cash" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Deactivate account Cash" })).not.toBeInTheDocument();
  });

  it("create and update are granted separately", () => {
    renderAccounts(["accounts:read", "accounts:create"]);
    expect(screen.getByRole("button", { name: /Create account/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit account Cash" })).not.toBeInTheDocument();
  });
});

describe("Parties controls by Permission", () => {
  it("a Viewer sees the party but no new, edit or deactivate", async () => {
    renderSignedInAs(VIEWER, <PartiesSection accounts={[cash]} onPartyCreated={() => {}} onPartyUpdated={() => {}} />);
    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /New party/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit party Acme" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Deactivate party Acme" })).not.toBeInTheDocument();
  });

  it("a Bookkeeper may create and edit parties", async () => {
    renderSignedInAs(BOOKKEEPER, <PartiesSection accounts={[cash]} onPartyCreated={() => {}} onPartyUpdated={() => {}} />);
    expect(await screen.findByRole("button", { name: "Edit party Acme" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /New party/ })).toBeInTheDocument();
  });
});

function renderJournal(permissions: string[]) {
  renderSignedInAs(
    permissions,
    <JournalEntriesPanel accounts={[cash, income]} parties={[]} accountsLoading={false} accountsError={null} />,
  );
}

describe("Journal entry controls by Permission", () => {
  it("an Administrator may add, edit, save presets and open attachments", async () => {
    renderJournal(ADMINISTRATOR);
    expect(await screen.findByRole("button", { name: "Edit journal entry: Rent" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Add Journal Entry/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save current filter as preset" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Attachments for Rent" })).toBeInTheDocument();
  });

  it("a Viewer lists entries and their attachments but cannot add, edit or save presets", async () => {
    renderJournal(VIEWER);
    expect(await screen.findByText("Rent")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Add Journal Entry/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit journal entry: Rent" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save current filter as preset" })).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Attachments for Rent" }));
    expect(await screen.findByText("No attachments yet.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Upload" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Scan from flatbed" })).not.toBeInTheDocument();
  });

  it("a stale page still shows the server's Missing permission message on 403", async () => {
    journalListResponse = () =>
      Response.json({ detail: "Missing permission journal-entries:read." }, { status: 403 });
    renderJournal(ADMINISTRATOR);
    expect(await screen.findByText("Missing permission journal-entries:read.")).toBeInTheDocument();
  });
});

describe("Configuration controls by Permission", () => {
  it("an Administrator may save settings, download and restore", async () => {
    renderSignedInAs(ADMINISTRATOR, <ConfigurationSection accounts={[cash]} />);
    expect(await screen.findByRole("button", { name: /Save configuration/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Download backup" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Restore from backup…" })).toBeInTheDocument();
  });

  it("a Bookkeeper may download a backup but not restore one", async () => {
    renderSignedInAs(BOOKKEEPER, <ConfigurationSection accounts={[cash]} />);
    expect(await screen.findByRole("button", { name: "Download backup" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Restore from backup…" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Restore from backup" })).not.toBeInTheDocument();
  });

  it("a Viewer reads the settings but cannot save them or touch backups", async () => {
    renderSignedInAs(VIEWER, <ConfigurationSection accounts={[cash]} />);
    expect(await screen.findByRole("heading", { name: "Settlement roles" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Save configuration/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /Backup/ })).not.toBeInTheDocument();
  });

  it("does not fetch ledger settings without their read", () => {
    renderSignedInAs(["backup:export"], <ConfigurationSection accounts={[cash]} />);
    expect(screen.getByRole("button", { name: "Download backup" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Settlement roles" })).not.toBeInTheDocument();
    const urls = vi.mocked(fetch).mock.calls.map(([input]) => input.toString());
    expect(urls.some((u) => u.includes("/ledger-settings"))).toBe(false);
  });
});
