import { FormEvent, useEffect, useMemo, useRef, useState } from "react";

import type { Account } from "../api/accounts";
import {
  type BackupExportType,
  type RestoreMode,
  exportBackupToDisk,
  importBackup,
  isCompleteBackupFile,
} from "../api/backup";
import { getLedgerSettings, LedgerSettingsValidationError, updateLedgerSettings } from "../api/settlements";
import { accountsForSettingPicker } from "../journal/accountSelect";
import {
  discardActionTooltip,
  discardAriaKeyShortcuts,
  saveActionTooltip,
  saveAriaKeyShortcuts,
} from "../lib/keyboardHints";
import { isMacLikeUserAgent } from "../lib/platformKeyboard";
import { useCan } from "../auth/permissions";

interface ConfigurationSectionProps {
  accounts: Account[];
}

export function ConfigurationSection({ accounts }: ConfigurationSectionProps) {
  const [arId, setArId] = useState("");
  const [arBaseline, setArBaseline] = useState("");
  const [apId, setApId] = useState("");
  const [apBaseline, setApBaseline] = useState("");
  const [urId, setUrId] = useState("");
  const [urBaseline, setUrBaseline] = useState("");
  const [prepaidId, setPrepaidId] = useState("");
  const [prepaidBaseline, setPrepaidBaseline] = useState("");
  const [defaultCashId, setDefaultCashId] = useState("");
  const [defaultCashBaseline, setDefaultCashBaseline] = useState("");
  const [unallocDrId, setUnallocDrId] = useState("");
  const [unallocDrBaseline, setUnallocDrBaseline] = useState("");
  const [unallocCrId, setUnallocCrId] = useState("");
  const [unallocCrBaseline, setUnallocCrBaseline] = useState("");
  const [scannerDeviceUri, setScannerDeviceUri] = useState("");
  const [scannerDeviceUriBaseline, setScannerDeviceUriBaseline] = useState("");
  const [maxScannedPages, setMaxScannedPages] = useState("50");
  const [maxScannedPagesBaseline, setMaxScannedPagesBaseline] = useState("50");
  const [scanDpi, setScanDpi] = useState("300");
  const [scanDpiBaseline, setScanDpiBaseline] = useState("300");
  const [pdfPageSize, setPdfPageSize] = useState<"us-letter" | "a4">("us-letter");
  const [pdfPageSizeBaseline, setPdfPageSizeBaseline] = useState<"us-letter" | "a4">("us-letter");
  const [settingsErrors, setSettingsErrors] = useState<string[]>([]);
  const [savedMessage, setSavedMessage] = useState<string | null>(null);
  const [backupError, setBackupError] = useState<string | null>(null);
  const [backupMessage, setBackupMessage] = useState<string | null>(null);
  const [backupFormatWarning, setBackupFormatWarning] = useState<string | null>(null);
  const [backupBusy, setBackupBusy] = useState(false);
  const [backupExportType, setBackupExportType] = useState<BackupExportType>("complete");
  const [restoreMode, setRestoreMode] = useState<RestoreMode>("abort");
  const restoreInputRef = useRef<HTMLInputElement>(null);
  const [stagedCompleteFile, setStagedCompleteFile] = useState<File | null>(null);
  const [skipUserData, setSkipUserData] = useState(false);
  const [backupWarnings, setBackupWarnings] = useState<string[]>([]);

  const runRestore = (file: File, skip: boolean) => {
    void (async () => {
      setBackupError(null);
      setBackupMessage(null);
      setBackupFormatWarning(null);
      setBackupWarnings([]);
      setBackupBusy(true);
      try {
        const result = await importBackup(file, restoreMode, skip);
        setBackupMessage("Restore finished successfully.");
        if (result.formatDeprecationWarning) {
          setBackupFormatWarning(result.formatDeprecationWarning);
        }
        setBackupWarnings(result.warnings ?? []);
      } catch (err) {
        setBackupError(err instanceof Error ? err.message : "Restore failed");
      } finally {
        setBackupBusy(false);
      }
    })();
  };
  const settingsFormRef = useRef<HTMLFormElement>(null);
  const isMac = useMemo(() => isMacLikeUserAgent(), []);
  const can = useCan();
  const canReadSettings = can("ledger-settings:read");
  const canUpdateSettings = can("ledger-settings:update");

  function revertSettings() {
    setArId(arBaseline);
    setApId(apBaseline);
    setUrId(urBaseline);
    setPrepaidId(prepaidBaseline);
    setDefaultCashId(defaultCashBaseline);
    setUnallocDrId(unallocDrBaseline);
    setUnallocCrId(unallocCrBaseline);
    setScannerDeviceUri(scannerDeviceUriBaseline);
    setMaxScannedPages(maxScannedPagesBaseline);
    setScanDpi(scanDpiBaseline);
    setPdfPageSize(pdfPageSizeBaseline);
    setSettingsErrors([]);
    setSavedMessage(null);
  }

  useEffect(() => {
    if (!canUpdateSettings) return undefined;
    const onKeyDown = (e: KeyboardEvent) => {
      const saveChord =
        (e.key === "s" || e.key === "S") && (e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey;
      const revertChord =
        (e.key === "d" || e.key === "D") && (e.metaKey || e.ctrlKey) && e.shiftKey && !e.altKey;
      if (saveChord) {
        e.preventDefault();
        settingsFormRef.current?.requestSubmit();
        return;
      }
      if (revertChord) {
        e.preventDefault();
        revertSettings();
      }
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, [arBaseline, apBaseline, urBaseline, prepaidBaseline, defaultCashBaseline, unallocDrBaseline, unallocCrBaseline, maxScannedPagesBaseline, scanDpiBaseline, scannerDeviceUriBaseline, pdfPageSizeBaseline, canUpdateSettings]);

  useEffect(() => {
    if (!canReadSettings) return;
    async function loadSettings() {
      try {
        const settings = await getLedgerSettings();
        const ar = settings.accounts_receivable_account_id ? String(settings.accounts_receivable_account_id) : "";
        const ap = settings.accounts_payable_account_id ? String(settings.accounts_payable_account_id) : "";
        const ur = settings.unearned_revenue_account_id ? String(settings.unearned_revenue_account_id) : "";
        const prepaid = settings.prepaid_expenses_account_id
          ? String(settings.prepaid_expenses_account_id)
          : "";
        const defaultCash = settings.default_cash_account_id
          ? String(settings.default_cash_account_id)
          : "";
        const udr = settings.unallocated_debits_account_id
          ? String(settings.unallocated_debits_account_id)
          : "";
        const ucr = settings.unallocated_credits_account_id
          ? String(settings.unallocated_credits_account_id)
          : "";
        setArId(ar);
        setArBaseline(ar);
        setApId(ap);
        setApBaseline(ap);
        setUrId(ur);
        setUrBaseline(ur);
        setPrepaidId(prepaid);
        setPrepaidBaseline(prepaid);
        setDefaultCashId(defaultCash);
        setDefaultCashBaseline(defaultCash);
        setUnallocDrId(udr);
        setUnallocDrBaseline(udr);
        setUnallocCrId(ucr);
        setUnallocCrBaseline(ucr);
        const deviceUri = settings.scanner_device_uri ?? "";
        setScannerDeviceUri(deviceUri);
        setScannerDeviceUriBaseline(deviceUri);
        const pages = String(settings.max_scanned_pages);
        setMaxScannedPages(pages);
        setMaxScannedPagesBaseline(pages);
        const dpi = String(settings.scan_dpi);
        setScanDpi(dpi);
        setScanDpiBaseline(dpi);
        setPdfPageSize(settings.pdf_page_size);
        setPdfPageSizeBaseline(settings.pdf_page_size);
      } catch (err) {
        setSettingsErrors([
          err instanceof Error ? err.message : "Failed to load ledger settings",
        ]);
      }
    }
    void loadSettings();
  }, [canReadSettings]);

  async function handleSaveSettings(event: FormEvent) {
    event.preventDefault();
    setSettingsErrors([]);
    setSavedMessage(null);
    try {
      const settings = await updateLedgerSettings({
        accounts_receivable_account_id: arId ? Number(arId) : null,
        accounts_payable_account_id: apId ? Number(apId) : null,
        unearned_revenue_account_id: urId ? Number(urId) : null,
        prepaid_expenses_account_id: prepaidId ? Number(prepaidId) : null,
        default_cash_account_id: defaultCashId ? Number(defaultCashId) : null,
        unallocated_debits_account_id: unallocDrId ? Number(unallocDrId) : null,
        unallocated_credits_account_id: unallocCrId ? Number(unallocCrId) : null,
        scanner_device_uri: scannerDeviceUri.trim() === "" ? null : scannerDeviceUri.trim(),
        max_scanned_pages: maxScannedPages.trim() === "" ? undefined : Number(maxScannedPages),
        scan_dpi: scanDpi.trim() === "" ? undefined : Number(scanDpi),
        pdf_page_size: pdfPageSize,
      });
      const ar = settings.accounts_receivable_account_id ? String(settings.accounts_receivable_account_id) : "";
      const ap = settings.accounts_payable_account_id ? String(settings.accounts_payable_account_id) : "";
      const ur = settings.unearned_revenue_account_id ? String(settings.unearned_revenue_account_id) : "";
      const prepaid = settings.prepaid_expenses_account_id
        ? String(settings.prepaid_expenses_account_id)
        : "";
      const defaultCash = settings.default_cash_account_id
        ? String(settings.default_cash_account_id)
        : "";
      const udr = settings.unallocated_debits_account_id
        ? String(settings.unallocated_debits_account_id)
        : "";
      const ucr = settings.unallocated_credits_account_id
        ? String(settings.unallocated_credits_account_id)
        : "";
      setArId(ar);
      setArBaseline(ar);
      setApId(ap);
      setApBaseline(ap);
      setUrId(ur);
      setUrBaseline(ur);
      setPrepaidId(prepaid);
      setPrepaidBaseline(prepaid);
      setDefaultCashId(defaultCash);
      setDefaultCashBaseline(defaultCash);
      setUnallocDrId(udr);
      setUnallocDrBaseline(udr);
      setUnallocCrId(ucr);
      setUnallocCrBaseline(ucr);
      const deviceUri = settings.scanner_device_uri ?? "";
      setScannerDeviceUri(deviceUri);
      setScannerDeviceUriBaseline(deviceUri);
      const pages = String(settings.max_scanned_pages);
      setMaxScannedPages(pages);
      setMaxScannedPagesBaseline(pages);
      const dpi = String(settings.scan_dpi);
      setScanDpi(dpi);
      setScanDpiBaseline(dpi);
      setPdfPageSize(settings.pdf_page_size);
      setPdfPageSizeBaseline(settings.pdf_page_size);
      setSavedMessage("Settings saved.");
    } catch (err) {
      if (err instanceof LedgerSettingsValidationError) {
        setSettingsErrors(err.errors);
        return;
      }
      setSettingsErrors([
        err instanceof Error ? err.message : "Failed to update settings",
      ]);
    }
  }

  const assetAccounts = accounts.filter((a) => a.type === "asset");
  const liabilityAccounts = accounts.filter((a) => a.type === "liability");
  const settlementRoleAccountIds = new Set(
    [arId, apId, urId, prepaidId]
      .map((id) => Number(id))
      .filter((id) => Number.isFinite(id) && id > 0),
  );
  const cashDefaultAccounts = accounts.filter(
    (a) =>
      (a.type === "asset" || a.type === "liability") && !settlementRoleAccountIds.has(a.id),
  );
  const suspenseAccounts = accounts.filter((a) => a.type === "suspense");

  return (
    <section className="card journal-card-wide">
      <h2>Configuration</h2>
      {canReadSettings && (
      <>
      <p className="muted">
        Settlement workflow accounts (A/R, A/P, unearned revenue, prepaid expenses) and CSV import suspense
        buckets. Unallocated
        accounts must use the <strong>suspense</strong> type; configure those on the Accounts tab first.
      </p>
      <form ref={settingsFormRef} onSubmit={(e) => void handleSaveSettings(e)}>
        <h3 className="config-subheading">Settlement roles</h3>
        <label>
          Accounts receivable
          <select value={arId} onChange={(e) => setArId(e.target.value)}>
            <option value="">Select asset account</option>
            {accountsForSettingPicker(assetAccounts, arId, arBaseline).map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
                {!a.is_active ? " (inactive)" : ""}
              </option>
            ))}
          </select>
        </label>
        <label>
          Accounts payable
          <select value={apId} onChange={(e) => setApId(e.target.value)}>
            <option value="">Select liability account</option>
            {accountsForSettingPicker(liabilityAccounts, apId, apBaseline).map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
                {!a.is_active ? " (inactive)" : ""}
              </option>
            ))}
          </select>
        </label>
        <label>
          Unearned revenue
          <select value={urId} onChange={(e) => setUrId(e.target.value)}>
            <option value="">Select liability account</option>
            {accountsForSettingPicker(liabilityAccounts, urId, urBaseline).map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
                {!a.is_active ? " (inactive)" : ""}
              </option>
            ))}
          </select>
        </label>
        <label>
          Prepaid expenses
          <select value={prepaidId} onChange={(e) => setPrepaidId(e.target.value)}>
            <option value="">Select asset account</option>
            {accountsForSettingPicker(assetAccounts, prepaidId, prepaidBaseline).map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
                {!a.is_active ? " (inactive)" : ""}
              </option>
            ))}
          </select>
        </label>
        <label>
          Default cash account (accrual settlement)
          <select value={defaultCashId} onChange={(e) => setDefaultCashId(e.target.value)}>
            <option value="">No default</option>
            {accountsForSettingPicker(cashDefaultAccounts, defaultCashId, defaultCashBaseline).map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
                {!a.is_active ? " (inactive)" : ""}
              </option>
            ))}
          </select>
        </label>

        <h3 className="config-subheading">CSV import — unallocated accounts</h3>
        <p className="muted">
          When a row has no debit or credit account from rules, the import posts to these suspense accounts so
          cash still balances. Without them, those rows fail validation.
        </p>
        <label>
          Unallocated debits (default debit side)
          <select value={unallocDrId} onChange={(e) => setUnallocDrId(e.target.value)}>
            <option value="">Select suspense account</option>
            {accountsForSettingPicker(suspenseAccounts, unallocDrId, unallocDrBaseline).map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
                {!a.is_active ? " (inactive)" : ""}
              </option>
            ))}
          </select>
        </label>
        <label>
          Unallocated credits (default credit side)
          <select value={unallocCrId} onChange={(e) => setUnallocCrId(e.target.value)}>
            <option value="">Select suspense account</option>
            {accountsForSettingPicker(suspenseAccounts, unallocCrId, unallocCrBaseline).map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
                {!a.is_active ? " (inactive)" : ""}
              </option>
            ))}
          </select>
        </label>

        <h3 className="config-subheading">Reports</h3>
        <label>
          PDF page size
          <select
            value={pdfPageSize}
            onChange={(e) => setPdfPageSize(e.target.value as "us-letter" | "a4")}
          >
            <option value="us-letter">US Letter</option>
            <option value="a4">A4 (ISO 216)</option>
          </select>
        </label>

        <h3 className="config-subheading">Scanner (flatbed)</h3>
        <p className="muted">
          Server-side flatbed scan via SANE/HPLIP on the host running the API. Saving a device URI here
          enables real hardware scanning (no separate backend toggle). Containerised API scanning is not
          supported yet.
        </p>
        <label>
          Scanner device URI
          <input
            value={scannerDeviceUri}
            onChange={(e) => setScannerDeviceUri(e.target.value)}
            placeholder="hpaio:/net/HP_LaserJet_MFP_M227-M231?ip=192.168.1.1"
            spellCheck={false}
          />
        </label>
        <label>
          Max scanned pages (session guard)
          <input
            type="number"
            min={1}
            value={maxScannedPages}
            onChange={(e) => setMaxScannedPages(e.target.value)}
          />
        </label>
        <label>
          Scan DPI
          <input type="number" min={1} value={scanDpi} onChange={(e) => setScanDpi(e.target.value)} />
        </label>

        {canUpdateSettings && (
        <div className="form-actions-inline">
          <button
            type="submit"
            title={saveActionTooltip(isMac)}
            aria-label={isMac ? "Save configuration (⌘+S)" : "Save configuration (Ctrl+S)"}
            aria-keyshortcuts={saveAriaKeyShortcuts(isMac)}
          >
            Save configuration
          </button>
          <button
            type="button"
            className="button-secondary"
            onClick={revertSettings}
            title={discardActionTooltip(isMac)}
            aria-label={discardActionTooltip(isMac)}
            aria-keyshortcuts={discardAriaKeyShortcuts(isMac)}
          >
            Discard
          </button>
        </div>
        )}
        {settingsErrors.map((message, index) => (
          <p key={`settings-error-${index}`} className="error-text" role="alert">
            {message}
          </p>
        ))}
        {savedMessage && (
          <p className="muted" role="status">
            {savedMessage}
          </p>
        )}
      </form>
      </>
      )}

      {(can("backup:export") || can("backup:import")) && (
      <>
      <h3 className="config-subheading">Backup &amp; restore</h3>
      <p className="muted">
        Exports a versioned <strong>tar.gz</strong> of JSON table dumps (legacy <strong>.zip</strong> still
        accepted on import). Format:{" "}
        <a href="https://github.com/brettski74/TallyBadger/blob/main/docs/backup-snapshot-format.md">
          docs/backup-snapshot-format.md
        </a>
        . The archive records <strong>what</strong> was exported; restore behaviour is chosen below on each
        import.
      </p>
      <p className="muted">
        Large databases can produce a big archive—the request may take a while with no progress bar; wait until
        the download finishes or the server returns an error. Supported browsers stream the export directly to
        disk; others fall back to a conventional download.
      </p>
      {can("backup:export") && (
      <label className="backup-export-scope">
        Export scope
        <select
          value={backupExportType}
          onChange={(e) => setBackupExportType(e.target.value as BackupExportType)}
          disabled={backupBusy}
        >
          <option value="complete">Complete — data + Users, Roles, API keys and Security settings</option>
          <option value="data">Data — configuration + financial data</option>
          <option value="configuration">Configuration — chart, parties, templates, settings (no ledger or accrual plans)</option>
          <option value="financial">Financial — ledger, accrual plans, obligations, settlements</option>
        </select>
      </label>
      )}

      {can("backup:import") && (
      <>
      <h3 className="config-subheading">Restore from backup</h3>
      <p className="muted">
        <strong>Duplicate / conflict policy</strong> (this request only): how to merge when the database
        already has rows that collide with the snapshot (same primary keys or unique keys).{" "}
        <strong>Financial-only</strong> archives need matching configuration already in the database, unless
        you use erase+reload after importing a <strong>complete</strong> or <strong>configuration</strong>{" "}
        snapshot first.
      </p>
      <label className="backup-import-policy">
        On duplicate keys (restore mode)
        <select
          value={restoreMode}
          onChange={(e) => setRestoreMode(e.target.value as RestoreMode)}
          disabled={backupBusy}
        >
          <option value="abort">Abort — stop on first conflict (default)</option>
          <option value="overwrite">Overwrite — delete snapshot IDs in the DB, then insert</option>
          <option value="erase-reload">Erase + reload — truncate all app data tables, then load</option>
        </select>
      </label>
      </>
      )}
      <div className="backup-actions">
        {can("backup:export") && (
        <button
          type="button"
          disabled={backupBusy}
          onClick={() => {
            void (async () => {
              setBackupError(null);
              setBackupMessage(null);
              setBackupFormatWarning(null);
              setBackupBusy(true);
              try {
                await exportBackupToDisk(backupExportType);
                setBackupMessage("Backup file saved.");
              } catch (err) {
                setBackupError(err instanceof Error ? err.message : "Export failed");
              } finally {
                setBackupBusy(false);
              }
            })();
          }}
        >
          Download backup
        </button>
        )}
        {can("backup:import") && (
        <>
        <input
          ref={restoreInputRef}
          type="file"
          accept=".zip,.tar.gz,.tgz,application/zip,application/gzip"
          hidden
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = "";
            if (!file) return;
            if (isCompleteBackupFile(file)) {
              setSkipUserData(false);
              setStagedCompleteFile(file);
              return;
            }
            runRestore(file, false);
          }}
        />
        <button
          type="button"
          disabled={backupBusy}
          onClick={() => {
            restoreInputRef.current?.click();
          }}
        >
          Restore from backup…
        </button>
        </>
        )}
      </div>
      {stagedCompleteFile && (
        <div className="backup-staged-restore">
          <p className="muted">
            <strong>{stagedCompleteFile.name}</strong> is a complete backup: restoring it also replaces this
            Instance&apos;s Users, Roles, API keys and Security settings, and signs everyone out.
          </p>
          <label>
            <input
              type="checkbox"
              checked={skipUserData}
              onChange={(e) => setSkipUserData(e.target.checked)}
              disabled={backupBusy}
            />{" "}
            Skip user data — keep this Instance&apos;s Users, Roles, API keys and Security settings
          </label>
          <div className="backup-actions">
            <button
              type="button"
              disabled={backupBusy}
              onClick={() => {
                const file = stagedCompleteFile;
                setStagedCompleteFile(null);
                runRestore(file, skipUserData);
              }}
            >
              Restore
            </button>
            <button type="button" disabled={backupBusy} onClick={() => setStagedCompleteFile(null)}>
              Cancel
            </button>
          </div>
        </div>
      )}
      {backupError && (
        <p className="error" role="alert">
          {backupError}
        </p>
      )}
      {backupMessage && (
        <p className="muted" role="status">
          {backupMessage}
        </p>
      )}
      {backupFormatWarning && (
        <p className="error-text" role="alert">
          {backupFormatWarning}
        </p>
      )}
      {backupWarnings.map((warning) => (
        <p key={warning} className="error-text" role="alert">
          {warning}
        </p>
      ))}
      </>
      )}
    </section>
  );
}
