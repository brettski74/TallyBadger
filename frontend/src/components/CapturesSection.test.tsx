import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Account } from "../api/accounts";
import type { CaptureOut, DuplicateMatch, ReviewReason } from "../api/captures";
import type { Party } from "../api/parties";
import { renderSignedInAs } from "../test/signedInAs";
import { CapturesSection } from "./CapturesSection";

const REVIEWER = ["captures:read", "captures:review", "attachments:create", "parties:create"];

const audit = { created_at: "2026-04-01T00:00:00Z", updated_at: "2026-04-01T00:00:00Z" };

const accounts: Account[] = [
  { id: 1, name: "Bank", type: "asset", is_active: true, ...audit } as Account,
  { id: 2, name: "Repairs", type: "expense", is_active: true, ...audit } as Account,
  { id: 3, name: "Fuel", type: "expense", is_active: true, ...audit } as Account,
];

const parties: Party[] = [
  {
    id: 10, name: "Acme Hardware", role: "vendor", is_active: true, match_patterns: [], ...audit,
    created_at: audit.created_at, updated_at: audit.updated_at,
  } as Party,
];

const unknownParty: ReviewReason = { code: "unknown_party", message: 'party "Bolt Barn" is not a known party' };

function capture(over: Partial<CaptureOut> = {}): CaptureOut {
  return {
    id: 7, client_id: "c-7", status: "pending_review", review_reasons: [unknownParty],
    party_id: null, party_name: "Bolt Barn", expense_account_id: 2, amount: "42.50",
    bill_date: "2026-04-03", due_date: null, summary: "Fence bolts", external_reference: null,
    payment_kind: "unpaid", cash_account_id: null, captured_at: "2026-04-03T10:00:00Z",
    mime_type: "application/pdf", page_count: 1, has_document: true, accrual_plan_id: null,
    journal_entry_id: null, settlement_entry_id: null, merged_entry_id: null,
    uploaded_by: "alice", uploaded_via: "alice-phone", discard_reason: null,
    reviewed_by: null, reviewed_via: null, ...over,
  };
}

const match: DuplicateMatch = {
  journal_entry_id: 55, obligation_id: 9, entry_date: "2026-04-02", amount: "42.50", summary: "Bolt Barn fence bolts",
};

interface Calls { method: string; path: string; body: unknown }

/** A stateful stand-in for the Captures API. */
function mockApi(initial: CaptureOut[], opts: { matches?: DuplicateMatch[]; onPatch?: (c: CaptureOut) => void } = {}) {
  const store = new Map(initial.map((c) => [c.id, c]));
  const calls: Calls[] = [];
  const pending = () => [...store.values()].filter((c) => c.status === "pending_review").length;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = new URL(String(input), "http://test");
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    calls.push({ method, path: url.pathname, body });
    const m = url.pathname.match(/\/captures\/(\d+)(\/\w+)?$/);
    if (url.pathname.endsWith("/captures") && method === "GET") {
      return Response.json({ captures: [...store.values()], pending_count: pending() });
    }
    if (url.pathname.endsWith("/parties") && method === "POST") {
      return Response.json({
        id: 99, name: body.name, role: body.role, is_active: true, match_patterns: [], ...audit,
      }, { status: 201 });
    }
    if (m) {
      const id = Number(m[1]);
      const c = store.get(id)!;
      const action = m[2];
      if (!action && method === "GET") {
        return Response.json({ ...c, duplicate_matches: opts.matches ?? [] });
      }
      if (action === "/document") return new Response(new Blob(["%PDF"]), { status: 200 });
      if (!action && method === "PATCH") {
        const next = { ...c, ...body } as CaptureOut;
        if (next.party_id != null) next.review_reasons = next.review_reasons.filter((r) => r.code !== "unknown_party");
        store.set(id, next);
        opts.onPatch?.(next);
        return Response.json(next);
      }
      if (action === "/post") {
        const next = { ...c, status: "posted", journal_entry_id: 100, has_document: false, reviewed_by: "pat" } as CaptureOut;
        store.set(id, next);
        return Response.json(next);
      }
      if (action === "/merge") {
        const next = { ...c, status: "posted", merged_entry_id: body.journal_entry_id, has_document: false, reviewed_by: "pat" } as CaptureOut;
        store.set(id, next);
        return Response.json(next);
      }
      if (action === "/discard") {
        const next = { ...c, status: "discarded", discard_reason: body.reason ?? null, has_document: false, reviewed_by: "pat" } as CaptureOut;
        store.set(id, next);
        return Response.json(next);
      }
    }
    return new Response("{}", { status: 404 });
  });
  return calls;
}

beforeEach(() => {
  URL.createObjectURL = vi.fn(() => "blob:capture");
  URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  vi.restoreAllMocks();
});

function show(permissions: string[], onPendingCountChange = vi.fn(), onPartyCreated = vi.fn()) {
  renderSignedInAs(
    permissions,
    <CapturesSection
      accounts={accounts}
      parties={parties}
      onPartyCreated={onPartyCreated}
      onPendingCountChange={onPendingCountChange}
    />,
  );
  return { onPendingCountChange, onPartyCreated };
}

async function openFirst() {
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: /Fence bolts/ }));
  await screen.findByRole("heading", { name: "Review capture" });
  return user;
}

describe("CapturesSection", () => {
  it("lists waiting Captures, reports the pending count, and opens one beside its document", async () => {
    mockApi([capture()]);
    const { onPendingCountChange } = show(REVIEWER);
    await openFirst();
    expect(await screen.findByTitle("Capture document")).toHaveAttribute("src", "blob:capture");
    expect(screen.getByLabelText("Amount")).toHaveValue("42.50");
    expect(screen.getByLabelText("Summary")).toHaveValue("Fence bolts");
    expect(screen.getByText(/Bolt Barn.*not a known party/)).toBeInTheDocument();
    expect(onPendingCountChange).toHaveBeenLastCalledWith(1);
  });

  it("saves edits and shows the refreshed reasons", async () => {
    const calls = mockApi([capture({ review_reasons: [unknownParty, { code: "inactive_account", message: "account Repairs is inactive" }] })], {
      onPatch: (c) => {
        c.review_reasons = [];
      },
    });
    show(REVIEWER);
    const user = await openFirst();
    expect(screen.getByText(/account Repairs is inactive/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Expense account"), "Fuel");
    await user.clear(screen.getByLabelText("Amount"));
    await user.type(screen.getByLabelText("Amount"), "40.00");
    await user.click(screen.getByRole("button", { name: "Save details" }));
    await waitFor(() => expect(screen.queryByText(/account Repairs is inactive/)).not.toBeInTheDocument());
    const patch = calls.find((c) => c.method === "PATCH")!;
    expect(patch.body).toMatchObject({ expense_account_id: 3, amount: "40.00", summary: "Fence bolts" });
    expect(screen.getByText("No review reasons.")).toBeInTheDocument();
  });

  it("creates a party from the typed name and clears unknown_party", async () => {
    const calls = mockApi([capture()]);
    const { onPartyCreated } = show(REVIEWER);
    const user = await openFirst();
    await user.click(screen.getByRole("button", { name: /Create party .Bolt Barn./ }));
    await waitFor(() => expect(screen.queryByText(/not a known party/)).not.toBeInTheDocument());
    expect(calls.find((c) => c.method === "POST" && c.path.endsWith("/parties"))!.body).toMatchObject({
      name: "Bolt Barn", role: "vendor", is_active: true,
    });
    expect(calls.find((c) => c.method === "PATCH")!.body).toMatchObject({ party_id: 99 });
    expect(onPartyCreated).toHaveBeenCalledWith(expect.objectContaining({ id: 99, name: "Bolt Barn" }));
  });

  it("picks an existing party", async () => {
    const calls = mockApi([capture()]);
    show(REVIEWER);
    const user = await openFirst();
    await user.selectOptions(screen.getByLabelText("Party"), "Acme Hardware");
    await user.click(screen.getByRole("button", { name: "Save details" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PATCH")).toBe(true));
    expect(calls.find((c) => c.method === "PATCH")!.body).toMatchObject({ party_id: 10 });
  });

  it("posts, then updates the list and the badge", async () => {
    const calls = mockApi([capture({ review_reasons: [] , party_id: 10, party_name: null})]);
    const { onPendingCountChange } = show(REVIEWER);
    const user = await openFirst();
    await user.click(screen.getByRole("button", { name: "Post" }));
    await waitFor(() => expect(onPendingCountChange).toHaveBeenLastCalledWith(0));
    expect(calls.find((c) => c.path.endsWith("/post"))!.body).toEqual({ duplicates_seen: false });
    expect(screen.queryByRole("heading", { name: "Review capture" })).not.toBeInTheDocument();
    expect(screen.getByText("No Captures are waiting for review.")).toBeInTheDocument();
    const recent = screen.getByRole("table", { name: "Recent Captures" });
    expect(within(recent).getByText("Fence bolts")).toBeInTheDocument();
  });

  it("shows a refused post's message and keeps the Capture open", async () => {
    mockApi([capture()]);
    const user = await openFirst2();
    vi.mocked(fetch).mockImplementationOnce(async () =>
      Response.json({ detail: 'party "Bolt Barn" is not a known party' }, { status: 422 }),
    );
    await user.click(screen.getByRole("button", { name: "Post" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/not a known party/);
    expect(screen.getByRole("heading", { name: "Review capture" })).toBeInTheDocument();
  });

  async function openFirst2() {
    show(REVIEWER);
    return openFirst();
  }

  it("discards with a reason", async () => {
    const calls = mockApi([capture()]);
    const { onPendingCountChange } = show(REVIEWER);
    const user = await openFirst();
    await user.click(screen.getByRole("button", { name: "Discard" }));
    await user.type(screen.getByLabelText("Discard reason"), "Blurry");
    await user.click(screen.getByRole("button", { name: "Confirm discard" }));
    await waitFor(() => expect(onPendingCountChange).toHaveBeenLastCalledWith(0));
    expect(calls.find((c) => c.path.endsWith("/discard"))!.body).toEqual({ reason: "Blurry" });
    expect(screen.getByText("Discarded")).toBeInTheDocument();
  });

  it("shows the possible duplicates and merges the document into one", async () => {
    const dup: ReviewReason = { code: "possible_duplicate", message: "possible duplicate of 1 entry", matches: [match] };
    const calls = mockApi([capture({ party_id: 10, party_name: null, review_reasons: [dup] })], { matches: [match] });
    const { onPendingCountChange } = show(REVIEWER);
    const user = await openFirst();
    const dupes = await screen.findByRole("region", { name: "Possible duplicates" });
    expect(within(dupes).getByText(/Bolt Barn fence bolts/)).toBeInTheDocument();
    expect(within(dupes).getByText(/2026-04-02/)).toBeInTheDocument();
    expect(within(dupes).getByText(/42\.50/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Merge into existing…" }));
    await user.click(screen.getByRole("button", { name: "Merge into entry 55" }));
    await waitFor(() => expect(onPendingCountChange).toHaveBeenLastCalledWith(0));
    expect(calls.find((c) => c.path.endsWith("/merge"))!.body).toEqual({ journal_entry_id: 55 });
    expect(screen.getByText(/Merged into entry 55/)).toBeInTheDocument();
  });

  it("posts anyway once the duplicates have been seen", async () => {
    const dup: ReviewReason = { code: "possible_duplicate", message: "possible duplicate", matches: [match] };
    const calls = mockApi([capture({ party_id: 10, party_name: null, review_reasons: [dup] })], { matches: [match] });
    show(REVIEWER);
    const user = await openFirst();
    await screen.findByRole("region", { name: "Possible duplicates" });
    await user.click(screen.getByRole("button", { name: "Post" }));
    await waitFor(() => expect(calls.some((c) => c.path.endsWith("/post"))).toBe(true));
    expect(calls.find((c) => c.path.endsWith("/post"))!.body).toEqual({ duplicates_seen: true });
  });

  it("lists recent posted and discarded Captures with uploader, key and reviewer", async () => {
    mockApi([
      capture({ id: 1, status: "posted", summary: "Posted bill", journal_entry_id: 5, reviewed_by: "bob", reviewed_via: null, review_reasons: [] }),
      capture({ id: 2, status: "discarded", summary: "Junk", discard_reason: "Blurry", reviewed_by: "carol", reviewed_via: "desk-key", review_reasons: [] }),
    ]);
    show(REVIEWER);
    const table = await screen.findByRole("table", { name: "Recent Captures" });
    const posted = within(table).getByText("Posted bill").closest("tr")!;
    expect(posted).toHaveTextContent("alice");
    expect(posted).toHaveTextContent("alice-phone");
    expect(posted).toHaveTextContent("bob");
    const junk = within(table).getByText("Junk").closest("tr")!;
    expect(junk).toHaveTextContent("carol");
    expect(junk).toHaveTextContent("desk-key");
    expect(junk).toHaveTextContent("Blurry");
  });

  it("without captures:review shows the review but no actions", async () => {
    mockApi([capture()], { matches: [match] });
    show(["captures:read"]);
    await openFirst();
    for (const name of ["Post", "Discard", "Merge into existing…", "Save details"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    }
    expect(screen.getByLabelText("Amount")).toBeDisabled();
  });

  it("hides Merge without attachments:create", async () => {
    mockApi([capture()], { matches: [match] });
    show(["captures:read", "captures:review"]);
    await openFirst();
    expect(screen.getByRole("button", { name: "Post" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Merge into existing…" })).not.toBeInTheDocument();
  });
});
