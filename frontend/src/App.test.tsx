import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import App from "./App";
import { AuthContext } from "./auth/AuthContext";

afterEach(() => {
  vi.restoreAllMocks();
});

function mockFetchImplementation(handlers: Array<(input: RequestInfo | URL, init?: RequestInit) => Response>) {
  let call = 0;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (input.toString().endsWith("/health")) {
      return Response.json({ release: "dev", instance_name: "Test", instance_kind: "prod" });
    }
    if (input.toString().endsWith("/security-settings")) {
      return Response.json({
        password_min_length: 12, password_history: 3, password_attacker: "identity-thief",
        password_crack_time: "3y", session_idle_timeout: "8h", session_max_lifetime: "7d",
        password_required_log10: 11.976,
      });
    }
    if (input.toString().includes("/captures")) {
      return Response.json({ captures: [], pending_count: 0 });
    }
    if (input.toString().endsWith("/loans")) {
      return Response.json({ loans: [], loans_with_warnings: 0 });
    }
    const handler = handlers[Math.min(call, handlers.length - 1)];
    call += 1;
    return handler(input, init);
  });
}

describe("App", () => {
  it.each([
    { kind: "uat", release: "pr-295", name: "Kitchen UAT" },
    { kind: "prod", release: "20261130-0637", name: "Kitchen Prod" },
  ])("shows the release and pins the warning above every tab only on UAT ($kind)", async ({ kind, release, name }) => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = input.toString();
      if (url.endsWith("/health")) {
        return Response.json({ status: "ok", app: "TallyBadger", release, instance_name: name, instance_kind: kind });
      }
      if (url.endsWith("/accounts") || url.endsWith("/parties")) {
        return Response.json([]);
      }
      return new Response("not mocked", { status: 404 });
    });

    render(<App />);

    expect(await screen.findByText(`Release ${release}`)).toBeInTheDocument();
    if (kind === "uat") {
      const warning = screen.getByText(`UAT instance: ${name}, not your real books`);
      expect(warning).toHaveAttribute("role", "alert");
      expect(warning.nextElementSibling).toBe(screen.getByRole("banner"));

      const user = userEvent.setup();
      const tabs = within(screen.getByRole("navigation", { name: "Main" })).getAllByRole("button");
      for (const tab of tabs) {
        await user.click(tab);
        expect(warning).toBeVisible();
      }
    } else {
      expect(screen.queryByText(/^UAT instance:/)).not.toBeInTheDocument();
      expect(screen.queryByText(name)).not.toBeInTheDocument();
    }
  });

  it.each(["http error", "network error", "incomplete identity"])(
    "warns when /health cannot confirm the Instance (%s)",
    async (failure) => {
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        if (input.toString().endsWith("/health")) {
          if (failure === "network error") throw new TypeError("Failed to fetch");
          if (failure === "incomplete identity") return Response.json({ status: "ok" });
          return new Response("Service unavailable", { status: 503 });
        }
        return Response.json([]);
      });

      render(<App />);

      const warning = await screen.findByRole("alert");
      expect(warning).toHaveTextContent("Can't confirm which instance this is");
      expect(warning.nextElementSibling).toBe(screen.getByRole("banner"));
    },
  );

  it("renders account list from API", async () => {
    mockFetchImplementation([
      () =>
        new Response(
          JSON.stringify([
            {
              id: 1,
              name: "Cash",
              type: "asset",
              is_active: true,
              created_at: "2026-04-01T00:00:00Z",
              updated_at: "2026-04-01T00:00:00Z",
            },
          ]),
          { status: 200 },
        ),
      () => new Response(JSON.stringify([]), { status: 200 }),
    ]);

    render(<App />);

    expect(await screen.findByText("Cash")).toBeInTheDocument();
    expect(screen.getByText("active")).toBeInTheDocument();
  });

  it("creates an account successfully", async () => {
    mockFetchImplementation([
      () => new Response(JSON.stringify([]), { status: 200 }),
      () => new Response(JSON.stringify([]), { status: 200 }),
      (_input, init) => {
        expect(init?.method).toBe("POST");
        return new Response(
          JSON.stringify({
            id: 2,
            name: "Repairs Expense",
            type: "expense",
            is_active: true,
            created_at: "2026-04-01T00:00:00Z",
            updated_at: "2026-04-01T00:00:00Z",
          }),
          { status: 201 },
        );
      },
    ]);

    render(<App />);

    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /Create account/i }));
    await user.type(screen.getByLabelText("New account name"), "Repairs Expense");
    await user.selectOptions(screen.getByLabelText("New account type"), "expense");
    await user.click(screen.getByRole("button", { name: /Save new account \(Ctrl\+S\)|Save new account \(⌘\+S\)/ }));

    expect(await screen.findByText("Repairs Expense")).toBeInTheDocument();
  });

  it("shows duplicate-name API error", async () => {
    mockFetchImplementation([
      () => new Response(JSON.stringify([]), { status: 200 }),
      () => new Response(JSON.stringify([]), { status: 200 }),
      () => new Response(JSON.stringify({ detail: "account name already exists" }), { status: 409 }),
    ]);

    render(<App />);

    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /Create account/i }));
    await user.type(screen.getByLabelText("New account name"), "Cash");
    await user.click(screen.getByRole("button", { name: /Save new account \(Ctrl\+S\)|Save new account \(⌘\+S\)/ }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("account name already exists");
    });
  });

  describe("Refresh list", () => {
    const account = (id: number, name: string, type = "asset") => ({
      id,
      name,
      type,
      is_active: true,
      created_at: "2026-04-01T00:00:00Z",
      updated_at: "2026-04-01T00:00:00Z",
    });
    const NAME_FILTER = "Filter accounts by name (glob: use * and ? as wildcards)";

    /**
     * Fakes the API. The n-th /accounts request gets `accountSets[n]` (the last set repeats).
     * With `reload: "hold"` every /accounts request after the first waits for `release()` and then
     * fails with "Ledger offline"; with `reload: "fail"` it fails at once.
     */
    function installRefreshFetch(accountSets: unknown[][], reload: "ok" | "hold" | "fail" = "ok") {
      const calls: string[] = [];
      let accountCalls = 0;
      let release: () => void = () => {};
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL) => {
        const url = input.toString();
        calls.push(url);
        if (url.endsWith("/health")) {
          return Response.json({ release: "dev", instance_name: "Test", instance_kind: "prod" });
        }
        if (url.includes("/captures")) return Response.json({ captures: [], pending_count: 0 });
        if (url.endsWith("/accounts")) {
          const n = accountCalls;
          accountCalls += 1;
          if (n > 0 && reload !== "ok") {
            if (reload === "hold") {
              await new Promise<void>((resolve) => {
                release = resolve;
              });
            }
            return new Response(JSON.stringify({ detail: "Ledger offline" }), { status: 500 });
          }
          return Response.json(accountSets[Math.min(n, accountSets.length - 1)]);
        }
        if (url.endsWith("/parties")) return Response.json([]);
        if (url.includes("/accrual-plans")) return Response.json({ plans: [] });
        if (url.includes("/journal-entries")) {
          return Response.json([
            {
              id: 11, entry_date: "2026-04-10", summary: "Garden shed", description: "", requires_review: false,
              cheque_id: null, created_at: "", updated_at: "", debit_side_label: "Wallet Alpha",
              credit_side_label: "Wallet Beta", party_labels: "", amount: "25.00",
            },
          ]);
        }
        return Response.json([]);
      });
      const count = (suffix: string) => calls.filter((u) => u.endsWith(suffix)).length;
      const entryCalls = () => calls.filter((u) => u.includes("/journal-entries"));
      return { calls, count, entryCalls, release: () => release() };
    }

    const refreshButton = () => screen.getByRole("button", { name: "Refresh list" });

    it("Accounts page re-requests accounts and parties and keeps its filters", async () => {
      const { count } = installRefreshFetch([
        [account(1, "Wallet Alpha"), account(2, "Pantry Beta", "liability")],
        [
          account(1, "Wallet Alpha"),
          account(2, "Pantry Beta", "liability"),
          account(3, "Wallet Gamma"),
          account(4, "Pantry Delta"),
        ],
      ]);
      render(<App />);
      const user = userEvent.setup();
      expect(await screen.findByText("Wallet Alpha")).toBeInTheDocument();

      await user.type(screen.getByLabelText(NAME_FILTER), "Wallet*");
      expect(screen.queryByText("Pantry Beta")).not.toBeInTheDocument();
      expect(count("/accounts")).toBe(1);
      expect(count("/parties")).toBe(1);

      await user.click(refreshButton());

      expect(await screen.findByText("Wallet Gamma")).toBeInTheDocument();
      expect(count("/accounts")).toBe(2);
      expect(count("/parties")).toBe(2);
      expect(screen.getByLabelText(NAME_FILTER)).toHaveValue("Wallet*");
      // Matches nothing in the filter, so it shows only if the filter was dropped.
      expect(screen.queryByText("Pantry Delta")).not.toBeInTheDocument();
      expect(screen.queryByText("Pantry Beta")).not.toBeInTheDocument();
    });

    it("Accounts page disables Refresh while loading and shows a failed reload's error", async () => {
      const { release } = installRefreshFetch([[account(1, "Wallet Alpha")]], "hold");
      render(<App />);
      const user = userEvent.setup();
      expect(await screen.findByText("Wallet Alpha")).toBeInTheDocument();

      await user.click(refreshButton());
      await waitFor(() => expect(refreshButton()).toBeDisabled());
      release();
      await waitFor(() => expect(refreshButton()).toBeEnabled());
      expect(screen.getByText(/Ledger offline/)).toBeInTheDocument();
    });

    it("Journal entries page re-requests entries from offset 0 and reloads accounts and parties", async () => {
      const { count, entryCalls } = installRefreshFetch([
        [account(1, "Wallet Alpha"), account(2, "Wallet Beta")],
        [account(1, "Wallet Alpha"), account(2, "Wallet Beta"), account(3, "Wallet Gamma")],
      ]);
      render(<App />);
      const user = userEvent.setup();
      await user.click(await screen.findByRole("button", { name: "Journal entries" }));
      await waitFor(() => expect(entryCalls().length).toBe(1));
      expect(entryCalls()[0]).toContain("offset=0");

      await user.click(refreshButton());

      await waitFor(() => expect(entryCalls().length).toBe(2));
      expect(entryCalls()[1]).toContain("offset=0");
      expect(count("/accounts")).toBe(2);
      expect(count("/parties")).toBe(2);

      await user.click(screen.getByRole("button", { name: /Filter by accounts/ }));
      expect(await screen.findByText("Wallet Gamma")).toBeInTheDocument();
    });

    it("Journal entries page keeps its filter and sort when refreshing", async () => {
      const { entryCalls } = installRefreshFetch([[account(1, "Wallet Alpha"), account(2, "Wallet Beta")]]);
      render(<App />);
      const user = userEvent.setup();
      await user.click(await screen.findByRole("button", { name: "Journal entries" }));
      await waitFor(() => expect(entryCalls().length).toBe(1));

      await user.click(screen.getByRole("button", { name: "Filter by accounts" }));
      await user.click(screen.getByRole("checkbox", { name: "Wallet Beta" }));
      await user.click(await screen.findByRole("button", { name: "Sort by Amount" }));
      await waitFor(() => expect(entryCalls().at(-1)).toContain("sort=amount%3Aasc"));
      const before = entryCalls().length;
      expect(entryCalls().at(-1)).toContain("account_ids=2");

      await user.click(refreshButton());

      await waitFor(() => expect(entryCalls().length).toBe(before + 1));
      const refreshed = entryCalls().at(-1)!;
      expect(refreshed).toContain("offset=0");
      expect(refreshed).toContain("account_ids=2");
      expect(refreshed).toContain("sort=amount%3Aasc");
    });

    it("Journal entries page disables Refresh while reloading and shows a failed reload's error", async () => {
      const { release } = installRefreshFetch([[account(1, "Wallet Alpha")]], "hold");
      render(<App />);
      const user = userEvent.setup();
      await user.click(await screen.findByRole("button", { name: "Journal entries" }));
      await waitFor(() => expect(refreshButton()).toBeEnabled());

      await user.click(refreshButton());
      await waitFor(() => expect(refreshButton()).toBeDisabled());
      release();
      await waitFor(() => expect(refreshButton()).toBeEnabled());
      // The accounts already loaded stay on screen, and the failure is still visible.
      expect(screen.getByRole("alert")).toHaveTextContent("Ledger offline");
    });

    it.each([
      { name: "parties:read", missing: "/parties", requested: "/accounts", granted: ["accounts:read", "journal-entries:read"] },
      { name: "accounts:read", missing: "/accounts", requested: "/parties", granted: ["parties:read", "journal-entries:read"] },
    ])("Refresh does not request the list a User without $name cannot read", async ({ missing, requested, granted }) => {
      const { count } = installRefreshFetch([[account(1, "Wallet Alpha")]]);
      render(
        <AuthContext.Provider
          value={{
            user: { username: "alice", role: null, permissions: granted, must_change_password: false },
            onSignedOut: () => {},
            onPasswordChanged: () => {},
          }}
        >
          <App />
        </AuthContext.Provider>,
      );
      const user = userEvent.setup();
      await user.click(await screen.findByRole("button", { name: "Journal entries" }));
      await waitFor(() => expect(count(requested)).toBe(1));

      await user.click(refreshButton());

      await waitFor(() => expect(count(requested)).toBe(2));
      expect(count(missing)).toBe(0);
    });
  });

  it("shows parties tab with loaded parties", async () => {
    const acme = {
      id: 1,
      name: "Acme Yard Maintenance",
      role: "customer",
      is_active: true,
      match_patterns: [],
      created_at: "2026-04-01T00:00:00Z",
      updated_at: "2026-04-01T00:00:00Z",
    };
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/accounts")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("subtype-suggestions")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/parties")) {
        return new Response(JSON.stringify([acme]), { status: 200 });
      }
      return new Response("not mocked", { status: 404 });
    });

    render(<App />);

    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Parties" }));

    expect(await screen.findByRole("heading", { name: "Parties" })).toBeInTheDocument();
    expect(screen.getByText("Acme Yard Maintenance")).toBeInTheDocument();
  });

  it("shows accrual plans tab and loads plans list", async () => {
    mockFetchImplementation([
      () => new Response(JSON.stringify([]), { status: 200 }),
      () => new Response(JSON.stringify([]), { status: 200 }),
      () =>
        new Response(
          JSON.stringify({
            plans: [],
            filter_options: { party_ids: [], target_account_ids: [] },
          }),
          { status: 200 },
        ),
    ]);

    render(<App />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Accrual plans" }));

    expect(await screen.findByRole("heading", { name: "Accrual plans" })).toBeInTheDocument();
  });

  it("shows Import rules tab and loads rule set list", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/accounts")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/parties")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/import-rules/cel/rule-sets")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      return new Response("not mocked", { status: 404 });
    });

    render(<App />);

    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Import rules" }));

    expect(await screen.findByRole("heading", { name: "Import rule sets (CEL)" })).toBeInTheDocument();
  });

  it("shows CSV import tab and loads template and rule set lists", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/accounts")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/parties")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.endsWith("/import-templates")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/import-rules/cel/rule-sets")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      return new Response("not mocked", { status: 404 });
    });

    render(<App />);

    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "CSV import" }));

    expect(await screen.findByRole("heading", { name: "CSV import" })).toBeInTheDocument();
    expect(screen.getByLabelText("Import template")).toBeInTheDocument();
  });

  it("shows configuration tab and loads ledger settings", async () => {
    mockFetchImplementation([
      () => new Response(JSON.stringify([]), { status: 200 }),
      () => new Response(JSON.stringify([]), { status: 200 }),
      () =>
        new Response(
          JSON.stringify({
            accounts_receivable_account_id: null,
            accounts_payable_account_id: null,
            unearned_revenue_account_id: null,
            prepaid_expenses_account_id: null,
            unallocated_debits_account_id: null,
            unallocated_credits_account_id: null,
            updated_at: "2026-04-01T00:00:00Z",
          }),
          { status: 200 },
        ),
      () => new Response(JSON.stringify([]), { status: 200 }),
    ]);

    render(<App />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Configuration" }));

    expect(await screen.findByRole("heading", { name: "Configuration" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Save configuration/i })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Users" })).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Security settings" })).toBeInTheDocument();
  });

  it("shows settlements tab without account role form", async () => {
    mockFetchImplementation([
      () => new Response(JSON.stringify([]), { status: 200 }),
      () => new Response(JSON.stringify([]), { status: 200 }),
    ]);

    render(<App />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Settlements" }));

    expect(await screen.findByRole("heading", { name: "Settle obligations" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Settlement account roles" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Post settlement" })).toBeInTheDocument();
  });
});
