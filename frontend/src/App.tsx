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
import { ApiKeysSection } from "./components/ApiKeysSection";
import { SecuritySettingsSection } from "./components/SecuritySettingsSection";
import { SettlementsSection } from "./components/SettlementsSection";
import { CelRuleSetsSection } from "./components/CelRuleSetsSection";
import { CsvImportSection } from "./components/CsvImportSection";
import { IncomeExpenseReportSection } from "./components/IncomeExpenseReportSection";
import { BalanceSheetReportSection } from "./components/BalanceSheetReportSection";
import { ChequesSection } from "./components/ChequesSection";
import { UserMenu } from "./auth/UserMenu";

type MainTab =
  | "accounts"
  | "journal"
  | "cheques"
  | "parties"
  | "accruals"
  | "configuration"
  | "settlements"
  | "import_rules"
  | "csv_import"
  | "reports";

const MAIN_TABS: readonly MainTab[] = [
  "accounts", "journal", "cheques", "parties", "accruals",
  "configuration", "settlements", "import_rules", "csv_import", "reports",
];

/** The tab lives in the URL hash so a sign-in can return to it. */
function tabFromLocation(): MainTab {
  const hash = window.location.hash.replace(/^#/, "");
  return (MAIN_TABS as readonly string[]).includes(hash) ? (hash as MainTab) : "accounts";
}

function App() {
  const [tab, setTab] = useState<MainTab>(tabFromLocation);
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

  const loadAccounts = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [accountData, partyData] = await Promise.all([listAccounts(), listParties()]);
      setAccounts(accountData);
      setParties(partyData);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load accounts and parties");
    } finally {
      setLoading(false);
    }
  }, []);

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
        <UserMenu />
        <nav className="app-nav" aria-label="Main">
          <button
            type="button"
            className={tab === "accounts" ? "app-nav-active" : undefined}
            onClick={() => setTab("accounts")}
          >
            Accounts
          </button>
          <button
            type="button"
            className={tab === "journal" ? "app-nav-active" : undefined}
            onClick={() => setTab("journal")}
          >
            Journal entries
          </button>
          <button
            type="button"
            className={tab === "cheques" ? "app-nav-active" : undefined}
            onClick={() => setTab("cheques")}
          >
            Cheques
          </button>
          <button
            type="button"
            className={tab === "parties" ? "app-nav-active" : undefined}
            onClick={() => setTab("parties")}
          >
            Parties
          </button>
          <button
            type="button"
            className={tab === "accruals" ? "app-nav-active" : undefined}
            onClick={() => setTab("accruals")}
          >
            Accrual plans
          </button>
          <button
            type="button"
            className={tab === "configuration" ? "app-nav-active" : undefined}
            onClick={() => setTab("configuration")}
          >
            Configuration
          </button>
          <button
            type="button"
            className={tab === "settlements" ? "app-nav-active" : undefined}
            onClick={() => setTab("settlements")}
          >
            Settlements
          </button>
          <button
            type="button"
            className={tab === "import_rules" ? "app-nav-active" : undefined}
            onClick={() => setTab("import_rules")}
          >
            Import rules
          </button>
          <button
            type="button"
            className={tab === "csv_import" ? "app-nav-active" : undefined}
            onClick={() => setTab("csv_import")}
          >
            CSV import
          </button>
          <button
            type="button"
            className={tab === "reports" ? "app-nav-active" : undefined}
            onClick={() => setTab("reports")}
          >
            Reports
          </button>
        </nav>
      </header>

      <main className="content">
        {tab === "accounts" && (
          <AccountsSection
            accounts={accounts}
            loading={loading}
            error={error}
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
            initialImportBasename={journalInitialImportBasename}
            onInitialImportBasenameApplied={clearJournalInitialImportBasename}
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
        {tab === "configuration" && (
          <>
            <ConfigurationSection accounts={accounts} />
            <UsersSection />
            <RolesSection />
            <ApiKeysSection />
            <SecuritySettingsSection />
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
