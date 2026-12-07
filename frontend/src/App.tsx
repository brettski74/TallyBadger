import { useCallback, useEffect, useState } from "react";

import headerLogo from "./assets/branding/TallyBadgerSimple-192.png";
import { Account, listAccounts } from "./api/accounts";
import { getInstanceIdentity, type InstanceIdentity } from "./api/health";
import { Party, listParties } from "./api/parties";
import { AccrualPlansSection } from "./components/AccrualPlansSection";
import { AccountsSection } from "./components/AccountsSection";
import { JournalEntriesPanel } from "./components/JournalEntriesPanel";
import { PartiesSection } from "./components/PartiesSection";
import { ConfigurationSection } from "./components/ConfigurationSection";
import { UsersSection } from "./components/UsersSection";
import { RolesSection } from "./components/RolesSection";
import { ApiKeysSection, MyApiKeysSection } from "./components/ApiKeysSection";
import { SecuritySettingsSection } from "./components/SecuritySettingsSection";
import { SettlementsSection } from "./components/SettlementsSection";
import { CelRuleSetsSection } from "./components/CelRuleSetsSection";
import { CsvImportSection } from "./components/CsvImportSection";
import { IncomeExpenseReportSection } from "./components/IncomeExpenseReportSection";
import { BalanceSheetReportSection } from "./components/BalanceSheetReportSection";
import { CapturesSection } from "./components/CapturesSection";
import { listCaptures } from "./api/captures";
import { ChequesSection } from "./components/ChequesSection";
import { LoansSection } from "./components/LoansSection";
import { listLoanRegister } from "./api/loans";
import { UserMenu } from "./auth/UserMenu";
import { useCan } from "./auth/permissions";

type MainTab =
  | "accounts"
  | "journal"
  | "captures"
  | "cheques"
  | "parties"
  | "accruals"
  | "loans"
  | "configuration"
  | "settlements"
  | "import_rules"
  | "csv_import"
  | "reports";

const MAIN_TABS: readonly MainTab[] = [
  "accounts", "journal", "captures", "cheques", "parties", "accruals", "loans",
  "configuration", "settlements", "import_rules", "csv_import", "reports",
];

const TAB_LABELS: Record<MainTab, string> = {
  accounts: "Accounts",
  journal: "Journal entries",
  captures: "Captures",
  cheques: "Cheques",
  parties: "Parties",
  accruals: "Accrual plans",
  loans: "Loans",
  configuration: "Configuration",
  settlements: "Settlements",
  import_rules: "Import rules",
  csv_import: "CSV import",
  reports: "Reports",
};

/** A tab shows when the User holds any one of its Permissions. */
const TAB_PERMISSIONS: Record<MainTab, readonly string[]> = {
  accounts: ["accounts:read"],
  journal: ["journal-entries:read"],
  captures: ["captures:read"],
  cheques: ["cheques:read"],
  parties: ["parties:read"],
  accruals: ["accrual-plans:read"],
  loans: ["loans:read"],
  configuration: [
    "ledger-settings:read", "backup:export", "backup:import",
    "users:manage", "roles:manage", "security-settings:read",
  ],
  settlements: ["settlements:create"],
  import_rules: ["cel-rule-sets:read"],
  csv_import: ["import-batches:read", "imports:execute"],
  reports: ["reports:read"],
};

/** A page shown in place of a tab without a tab of its own, such as My API keys from the user menu. */
type Page = MainTab | "api_keys";

/** The page lives in the URL hash so a sign-in can return to it. */
function pageFromLocation(visible: readonly Page[]): Page {
  const hash = window.location.hash.replace(/^#/, "");
  return (visible as readonly string[]).includes(hash) ? (hash as Page) : (visible[0] ?? "accounts");
}

function App() {
  const can = useCan();
  const visibleTabs = MAIN_TABS.filter((t) => TAB_PERMISSIONS[t].some((p) => can(p)));
  const visiblePages: Page[] = can("api-keys:create") ? [...visibleTabs, "api_keys"] : visibleTabs;
  const [tab, setTab] = useState<Page>(() => pageFromLocation(visiblePages));
  useEffect(() => {
    window.history.replaceState(null, "", `#${tab}`);
  }, [tab]);
  const [journalEntriesPanelKey, setJournalEntriesPanelKey] = useState(0);
  const [journalInitialImportBasename, setJournalInitialImportBasename] = useState<
    string | undefined
  >(undefined);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [parties, setParties] = useState<Party[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [instance, setInstance] = useState<InstanceIdentity | "unavailable" | null>(null);

  const [loanToOpen, setLoanToOpen] = useState<number | null>(null);
  const canReadLoans = can("loans:read");
  const openLoan = useCallback((loanId: number) => {
    setLoanToOpen(loanId);
    setTab("loans");
  }, []);

  const [loansWithWarnings, setLoansWithWarnings] = useState(0);
  useEffect(() => {
    if (!canReadLoans) return;
    let active = true;
    void listLoanRegister().then(
      (data) => {
        if (active) setLoansWithWarnings(data.loans_with_warnings);
      },
      () => {},
    );
    return () => {
      active = false;
    };
  }, [canReadLoans]);

  const [pendingCaptures, setPendingCaptures] = useState(0);
  const canReadCaptures = can("captures:read");
  useEffect(() => {
    if (!canReadCaptures) return;
    let active = true;
    void listCaptures("pending_review", 1).then(
      (data) => {
        if (active) setPendingCaptures(data.pending_count);
      },
      () => {},
    );
    return () => {
      active = false;
    };
  }, [canReadCaptures]);

  const canReadAccounts = can("accounts:read");
  const canReadParties = can("parties:read");
  const loadAccounts = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [accountData, partyData] = await Promise.all([
        canReadAccounts ? listAccounts() : [],
        canReadParties ? listParties() : [],
      ]);
      setAccounts(accountData);
      setParties(partyData);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load accounts and parties");
    } finally {
      setLoading(false);
    }
  }, [canReadAccounts, canReadParties]);

  useEffect(() => {
    void loadAccounts();
  }, [loadAccounts]);

  useEffect(() => {
    let active = true;
    void getInstanceIdentity().then(
      (identity) => {
        if (active) setInstance(identity);
      },
      () => {
        if (active) setInstance("unavailable");
      },
    );
    return () => {
      active = false;
    };
  }, []);

  const refreshAccounts = useCallback(() => void loadAccounts(), [loadAccounts]);

  function handleAccountCreated(created: Account) {
    setAccounts((prev) => [...prev, created].sort((a, b) => a.name.localeCompare(b.name)));
  }

  function handleAccountUpdated(updated: Account) {
    setAccounts((prev) =>
      prev.map((a) => (a.id === updated.id ? updated : a)).sort((a, b) => a.name.localeCompare(b.name)),
    );
  }

  function handlePartyCreated(created: Party) {
    setParties((prev) => [...prev, created].sort((a, b) => a.name.localeCompare(b.name)));
  }

  const handlePartyUpdated = useCallback((updated: Party) => {
    setParties((prev) =>
      prev.map((p) => (p.id === updated.id ? updated : p)).sort((a, b) => a.name.localeCompare(b.name)),
    );
  }, []);

  const clearJournalInitialImportBasename = useCallback(() => {
    setJournalInitialImportBasename(undefined);
  }, []);

  const warning = instance === "unavailable"
    ? "Can't confirm which instance this is"
    : instance?.instance_kind === "uat"
      ? `UAT instance: ${instance.instance_name}, not your real books`
      : null;

  return (
    <div className="app-shell">
      {warning && (
        <div className="app-uat-banner" role="alert">
          {warning}
        </div>
      )}
      <header className="app-header">
        <div className="app-header-main">
          <img src={headerLogo} alt="TallyBadger" className="app-header-logo" width={192} height={192} />
          <div className="app-header-text">
            <h1>TallyBadger</h1>
            <p>Ledger: chart of accounts and journal entries</p>
            {instance && instance !== "unavailable" && <p className="app-release">Release {instance.release}</p>}
          </div>
        </div>
        <UserMenu onOpenApiKeys={() => setTab("api_keys")} />
        <nav className="app-nav" aria-label="Main">
          {visibleTabs.map((t) => (
            <button
              key={t}
              type="button"
              className={tab === t ? "app-nav-active" : undefined}
              onClick={() => setTab(t)}
            >
              {TAB_LABELS[t]}
              {t === "captures" && pendingCaptures > 0 && (
                <span className="app-nav-badge" aria-label={`${pendingCaptures} waiting for review`}>
                  {pendingCaptures}
                </span>
              )}
              {t === "loans" && loansWithWarnings > 0 && (
                <span
                  className="app-nav-badge"
                  aria-label={`${loansWithWarnings} Loan${loansWithWarnings === 1 ? "" : "s"} with warnings`}
                >
                  {loansWithWarnings}
                </span>
              )}
            </button>
          ))}
        </nav>
      </header>

      <main className="content">
        {tab === "accounts" && (
          <AccountsSection
            accounts={accounts}
            loading={loading}
            error={error}
            onRefresh={refreshAccounts}
            onAccountCreated={handleAccountCreated}
            onAccountUpdated={handleAccountUpdated}
          />
        )}
        {tab === "journal" && (
          <JournalEntriesPanel
            key={journalEntriesPanelKey}
            accounts={accounts}
            parties={parties}
            accountsLoading={loading}
            accountsError={error}
            onRefresh={refreshAccounts}
            initialImportBasename={journalInitialImportBasename}
            onInitialImportBasenameApplied={clearJournalInitialImportBasename}
            onOpenLoan={canReadLoans ? openLoan : undefined}
          />
        )}
        {tab === "captures" && (
          <CapturesSection
            accounts={accounts}
            parties={parties}
            onPartyCreated={handlePartyCreated}
            onPendingCountChange={setPendingCaptures}
          />
        )}
        {tab === "cheques" && <ChequesSection accounts={accounts} parties={parties} />}
        {tab === "parties" && (
          <PartiesSection
            accounts={accounts}
            onPartyCreated={handlePartyCreated}
            onPartyUpdated={handlePartyUpdated}
          />
        )}
        {tab === "accruals" && <AccrualPlansSection accounts={accounts} parties={parties} />}
        {tab === "loans" && (
          <LoansSection
            accounts={accounts}
            onAccountCreated={handleAccountCreated}
            parties={parties}
            openLoanId={loanToOpen}
            onOpenLoanHandled={() => setLoanToOpen(null)}
            onWarningCountChange={setLoansWithWarnings}
          />
        )}
        {tab === "configuration" && (
          <>
            <ConfigurationSection accounts={accounts} />
            {can("users:manage") && <UsersSection />}
            {can("roles:manage") && <RolesSection />}
            {can("users:manage") && <ApiKeysSection />}
            {can("security-settings:read") && <SecuritySettingsSection />}
          </>
        )}
        {tab === "settlements" && <SettlementsSection accounts={accounts} parties={parties} />}
        {tab === "import_rules" && <CelRuleSetsSection />}
        {tab === "csv_import" && (
          <CsvImportSection
            accounts={accounts}
            onImportSucceeded={(info) => {
              setJournalInitialImportBasename(info.basename);
              setJournalEntriesPanelKey((k) => k + 1);
              setTab("journal");
            }}
          />
        )}
        {tab === "api_keys" && <MyApiKeysSection />}
        {tab === "reports" && (
          <>
            <BalanceSheetReportSection />
            <IncomeExpenseReportSection />
          </>
        )}
      </main>
    </div>
  );
}

export default App;
