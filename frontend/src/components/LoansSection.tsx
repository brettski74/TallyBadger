import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, Eye, FilePlus2, RefreshCcw } from "lucide-react";

import type { Account } from "../api/accounts";
import { errorText } from "../api/errors";
import {
  Compounding,
  FirstPaymentCheck,
  OddDaysMethod,
  InterestAdjustmentMode,
  Loan,
  LoanCreateInput,
  LoanPreview,
  LoanStatus,
  LoanTermsInput,
  OpeningDifferenceError,
  PaymentFrequency,
  RateChangePolicy,
  StandardPaymentInput,
  createLoan,
  getLoan,
  listLoanRegister,
  previewLoan,
  standardLoanPayment,
} from "../api/loans";
import type { Party } from "../api/parties";
import { useCan } from "../auth/permissions";
import { isNewChord, isSaveChord } from "../lib/keyboardChords";
import {
  newActionTooltip,
  newAriaKeyShortcuts,
  newEntityAriaLabel,
  saveActionTooltip,
  saveAriaKeyShortcuts,
} from "../lib/keyboardHints";
import { helpLastTabOrder } from "../lib/helpLastTabOrder";
import { isMacLikeUserAgent } from "../lib/platformKeyboard";
import { AdjustmentAccountField, useAdjustmentAccount } from "./AdjustmentAccountField";
import { LoanPayOut } from "./LoanPayOut";
import { LoanRenewalGuide } from "./LoanRenewalGuide";
import { LoanReconciliationsSection } from "./LoanReconciliationsSection";
import { LoanRenewSection } from "./LoanRenewSection";
import { LoanScheduleView } from "./LoanScheduleView";
import { LoanWarningsSection } from "./LoanWarningsSection";
import { PostInterestToDate } from "./PostInterestToDate";
import { RegisterListCard, RegisterListChrome, RegisterListTable } from "./RegisterListLayout";
import { TableRowIconButton } from "./TableRowIconButton";
import { LoanField } from "./LoanField";
import { LOAN_FIELD_HELP } from "./loanFieldHelp";
import { LoanChangesSection, LoanTermsForm } from "./LoanChangesAndTerms";
import {
  ADJUSTMENT_MODE_LABELS,
  COMPOUNDING_LABELS,
  ODD_DAYS_LABELS,
  FREQUENCY_LABELS,
  POLICY_LABELS,
  STATUS_LABELS,
  formatMoney,
  formatRate,
} from "./loanLabels";

interface Props {
  accounts: Account[];
  /** An adjustment account was created from a Loan form; the app adds it to its accounts list. */
  onAccountCreated?: (account: Account) => void;
  parties: Party[];
  /** A Loan to open on arrival, e.g. from a Loan-owned journal entry (#381). */
  openLoanId?: number | null;
  onOpenLoanHandled?: () => void;
  /** Loans with unacknowledged warnings, after each register load: the tab badge (#386). */
  onWarningCountChange?: (count: number) => void;
}

const PREVIEW_DELAY_MS = 300;
const COLUMNS = 9;

interface Form {
  name: string;
  lender_party_id: string;
  liability_account_id: string;
  interest_account_id: string;
  start_date: string;
  opening_balance: string;
  advance_date: string;
  original_principal: string;
  /** "" for no interest adjustment. */
  interest_adjustment_mode: InterestAdjustmentMode | "";
  maturity_date: string;
  amortization_months: string;
  compounding: Compounding;
  odd_days_method: OddDaysMethod;
  payment_frequency: PaymentFrequency;
  first_payment_date: string;
  second_payment_day: string;
  annual_rate: string;
  payment: string;
  rate_change_policy: RateChangePolicy;
  grace_days: string;
  /** The lender's balance after the first payment, to check the terms against; never saved. */
  first_payment_balance: string;
}

const EMPTY_FORM: Form = {
  name: "",
  lender_party_id: "",
  liability_account_id: "",
  interest_account_id: "",
  start_date: "",
  opening_balance: "",
  advance_date: "",
  original_principal: "",
  interest_adjustment_mode: "",
  maturity_date: "",
  amortization_months: "",
  compounding: "semi_annual",
  odd_days_method: "simple",
  payment_frequency: "monthly",
  first_payment_date: "",
  second_payment_day: "",
  annual_rate: "",
  payment: "",
  rate_change_policy: "held",
  grace_days: "5",
  first_payment_balance: "",
};

/** The preview's terms, or null while any required term is missing. */
function termsOf(f: Form): LoanTermsInput | null {
  const required = [f.start_date, f.opening_balance, f.maturity_date, f.amortization_months, f.first_payment_date, f.annual_rate];
  if (required.some((v) => !v.trim())) return null;
  if (f.payment_frequency === "semi_monthly" && !f.second_payment_day.trim()) return null;
  const months = Number(f.amortization_months);
  if (!Number.isInteger(months) || months <= 0) return null;
  return {
    start_date: f.start_date,
    maturity_date: f.maturity_date,
    amortization_months: months,
    compounding: f.compounding,
    odd_days_method: f.odd_days_method,
    payment_frequency: f.payment_frequency,
    first_payment_date: f.first_payment_date,
    second_payment_day: f.payment_frequency === "semi_monthly" ? Number(f.second_payment_day) : null,
    interest_adjustment_mode: f.interest_adjustment_mode || null,
    opening_balance: f.opening_balance.trim(),
    annual_rate: f.annual_rate.trim(),
    payment: f.payment.trim() || null,
  };
}

/** What the standard payment needs, or null while any of it is missing: no dates, unlike the preview. */
function paymentTermsOf(f: Form): StandardPaymentInput | null {
  if ([f.opening_balance, f.annual_rate, f.amortization_months].some((v) => !v.trim())) return null;
  const months = Number(f.amortization_months);
  if (!Number.isInteger(months) || months <= 0) return null;
  return {
    opening_balance: f.opening_balance.trim(),
    annual_rate: f.annual_rate.trim(),
    compounding: f.compounding,
    payment_frequency: f.payment_frequency,
    amortization_months: months,
  };
}

/** The form with its payment blanked unless it is the user's own, so the standard payment applies. */
function withPayment(f: Form, manual: boolean): Form {
  return manual ? f : { ...f, payment: "" };
}

function createInputOf(f: Form, terms: LoanTermsInput, adjustmentAccountId?: number): LoanCreateInput {
  const input: LoanCreateInput = {
    ...terms,
    name: f.name.trim(),
    lender_party_id: Number(f.lender_party_id),
    liability_account_id: Number(f.liability_account_id),
    interest_account_id: Number(f.interest_account_id),
    advance_date: f.advance_date || null,
    original_principal: f.original_principal.trim() || null,
    rate_change_policy: f.rate_change_policy,
    grace_days: Number(f.grace_days || "5"),
  };
  if (adjustmentAccountId) input.adjustment_account_id = adjustmentAccountId;
  return input;
}

/** Loans tab: the register of Loans, the New Loan form with its live preview, and a Loan's terms. */
export function LoansSection({
  accounts, parties, openLoanId = null, onOpenLoanHandled, onWarningCountChange, onAccountCreated,
}: Props) {
  const can = useCan();
  const canManage = can("loans:manage");
  const isMac = useMemo(() => isMacLikeUserAgent(), []);

  const [status, setStatus] = useState<LoanStatus | "">("");
  const [loans, setLoans] = useState<Loan[]>([]);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);

  const [creating, setCreating] = useState(false);
  const [viewing, setViewing] = useState<Loan | null>(null);
  const [viewError, setViewError] = useState<string | null>(null);

  const warningCountChange = useRef(onWarningCountChange);
  warningCountChange.current = onWarningCountChange;
  const refresh = useCallback(async () => {
    setLoading(true);
    setListError(null);
    try {
      const register = await listLoanRegister(status || undefined);
      setLoans(register.loans);
      warningCountChange.current?.(register.loans_with_warnings);
    } catch (err) {
      setListError(errorText(err, "Failed to load Loans"));
    } finally {
      setLoading(false);
    }
  }, [status]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const modalOpen = creating;
  const keys = useRef({ modalOpen, canManage });
  keys.current = { modalOpen, canManage };
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!keys.current.modalOpen && keys.current.canManage && isNewChord(e)) {
        e.preventDefault();
        setCreating(true);
      }
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, []);

  useEffect(() => {
    if (openLoanId == null) return;
    onOpenLoanHandled?.();
    setViewError(null);
    getLoan(openLoanId).then(setViewing, (err) =>
      setViewError(errorText(err, `Could not open Loan #${openLoanId}`)),
    );
  }, [openLoanId, onOpenLoanHandled]);

  async function openView(id: number, name: string | null) {
    setViewError(null);
    try {
      setViewing(await getLoan(id));
    } catch (err) {
      setViewError(errorText(err, name ? `Could not open Loan "${name}"` : `Could not open Loan #${id}`));
    }
  }

  if (viewing && !creating) {
    return (
      <LoanPage
        key={viewing.id}
        loan={viewing}
        canManage={canManage}
        accounts={accounts}
        onAccountCreated={onAccountCreated}
        parties={parties}
        viewError={viewError}
        onOpenLoan={(id) => void openView(id, null)}
        onChanged={(changed) => {
          setViewing(changed);
          void refresh();
        }}
        onBack={() => {
          setViewing(null);
          setViewError(null);
          void refresh();
        }}
      />
    );
  }

  return (
    <>
      <RegisterListCard>
        <RegisterListChrome>
          <div className="cheque-register-toolbar">
            <h2>Loans</h2>
            <div className="cheque-register-actions">
              {canManage && (
                <TableRowIconButton
                  aria-label={newEntityAriaLabel("New loan", isMac)}
                  title={newActionTooltip(isMac)}
                  aria-keyshortcuts={newAriaKeyShortcuts(isMac)}
                  onClick={() => setCreating(true)}
                >
                  <FilePlus2 size={18} strokeWidth={2} aria-hidden />
                </TableRowIconButton>
              )}
              <TableRowIconButton
                aria-label="Refresh list"
                title="Refresh list"
                disabled={loading}
                onClick={() => void refresh()}
              >
                <RefreshCcw size={18} strokeWidth={2} aria-hidden />
              </TableRowIconButton>
            </div>
          </div>
          <div className="cheque-register-filters">
            <label>
              Status
              <select
                value={status}
                onChange={(e) => setStatus(e.target.value as LoanStatus | "")}
                aria-label="Filter loans by status"
              >
                <option value="">All</option>
                {(Object.keys(STATUS_LABELS) as LoanStatus[]).map((s) => (
                  <option key={s} value={s}>
                    {STATUS_LABELS[s]}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {listError && <p className="error-text">{listError}</p>}
          {viewError && <p className="error-text">{viewError}</p>}
        </RegisterListChrome>

        <RegisterListTable
          aria-label="Loans register"
          header={
            <tr>
              <th>Lender</th>
              <th>Account</th>
              <th>Rate</th>
              <th>Payment</th>
              <th>Balance</th>
              <th>Maturity</th>
              <th>Status</th>
              <th>Warnings</th>
              <th>Actions</th>
            </tr>
          }
        >
          {loading && loans.length === 0 ? (
            <tr>
              <td colSpan={COLUMNS} className="muted">
                Loading…
              </td>
            </tr>
          ) : loans.length === 0 ? (
            <tr>
              <td colSpan={COLUMNS} className="muted">
                No Loans for this filter.
              </td>
            </tr>
          ) : (
            loans.map((l) => (
              <tr key={l.id}>
                <td>{l.lender_name}</td>
                <td>{l.liability_account_name}</td>
                <td>{formatRate(l.current_rate)}</td>
                <td>{formatMoney(l.current_payment)}</td>
                <td>{formatMoney(l.current_balance)}</td>
                <td>{l.maturity_date}</td>
                <td>{STATUS_LABELS[l.status]}</td>
                <td>
                  {l.warning_count > 0 && (
                    <span
                      className="loan-warning-count"
                      aria-label={`${l.warning_count} unacknowledged warning${l.warning_count === 1 ? "" : "s"}`}
                    >
                      {l.warning_count}
                    </span>
                  )}
                </td>
                <td>
                  <div className="table-row-actions">
                    <TableRowIconButton
                      aria-label={`View loan ${l.name}`}
                      title="View loan"
                      onClick={() => void openView(l.id, l.name)}
                    >
                      <Eye size={18} strokeWidth={2} aria-hidden />
                    </TableRowIconButton>
                  </div>
                </td>
              </tr>
            ))
          )}
        </RegisterListTable>
      </RegisterListCard>

      {creating && (
        <NewLoanDialog
          accounts={accounts}
          onAccountCreated={onAccountCreated}
          parties={parties}
          isMac={isMac}
          onClose={() => setCreating(false)}
          onCreated={() => {
            setCreating(false);
            void refresh();
          }}
        />
      )}
    </>
  );
}

function useModal(onClose: () => void) {
  const ref = useRef<HTMLDialogElement>(null);
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    const el = ref.current;
    if (el && !el.open) el.showModal();
  }, []);
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        close.current();
      }
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, []);
  return ref;
}

interface LoanPageProps {
  onAccountCreated?: (account: Account) => void;
  loan: Loan;
  canManage: boolean;
  accounts: Account[];
  parties: Party[];
  /** Open another Loan's detail view (the predecessor or the Renewal, #387). */
  onOpenLoan: (id: number) => void;
  /** An action changed the Loan (a change, a term correction, posted interest, a reconciliation, a Renewal). */
  onChanged: (loan: Loan) => void;
  /** Set when opening another Loan from here failed. */
  viewError?: string | null;
  onBack: () => void;
}

function LoanPage({ loan, canManage, accounts, onAccountCreated, parties, viewError, onOpenLoan, onChanged, onBack }: LoanPageProps) {
  const [editing, setEditing] = useState(false);
  const opening = loan.changes[0];
  const terms: [string, string][] = [
    ["Lender", loan.lender_name],
    ["Liability account", loan.liability_account_name],
    ["Interest expense account", loan.interest_account_name],
    ["Status", STATUS_LABELS[loan.status]],
    ["Start date", loan.start_date],
    ["Advance date", loan.advance_date ?? "—"],
    ["Original principal", formatMoney(loan.original_principal)],
    ["Interest adjustment date", loan.interest_adjustment_date ?? "—"],
    ["Interest adjustment", loan.interest_adjustment_mode ? ADJUSTMENT_MODE_LABELS[loan.interest_adjustment_mode] : "—"],
    ["Maturity date", loan.maturity_date],
    ["Amortization", `${loan.amortization_months} months`],
    ["Compounding", COMPOUNDING_LABELS[loan.compounding]],
    ["Odd-days interest", ODD_DAYS_LABELS[loan.odd_days_method]],
    ["Payment frequency", FREQUENCY_LABELS[loan.payment_frequency]],
    ["First payment date", loan.first_payment_date],
    ["Second payment day", loan.second_payment_day == null ? "—" : String(loan.second_payment_day)],
    ["Opening rate", formatRate(opening?.annual_rate)],
    ["Opening payment", formatMoney(opening?.payment)],
    ["Current balance", formatMoney(loan.current_balance)],
    ["Rate change", POLICY_LABELS[loan.rate_change_policy]],
    ["Grace period", `${loan.grace_days} days`],
  ];
  return (
    <section className="card journal-card-wide loan-page" aria-labelledby="loan-page-title">
      <div className="loan-page-inner">
        <div>
          <button type="button" className="button-secondary loan-page-back" onClick={onBack}>
            <ArrowLeft size={16} strokeWidth={2} aria-hidden /> Back to Loans
          </button>
        </div>
        {viewError && <p className="error-text">{viewError}</p>}
        <div className="cheque-dialog-header">
          <h2 id="loan-page-title">{loan.name}</h2>
          {canManage && !editing && (
            <button type="button" className="button-secondary" onClick={() => setEditing(true)}>
              Edit terms
            </button>
          )}
        </div>
        {editing ? (
          <LoanTermsForm
            loan={loan}
            onCancel={() => setEditing(false)}
            onSaved={(saved) => {
              setEditing(false);
              onChanged(saved);
            }}
          />
        ) : (
          <dl className="loan-terms">
            {terms.map(([label, value]) => (
              <div key={label} className="loan-terms-item">
                <dt>{label}</dt>
                <dd>{value}</dd>
              </div>
            ))}
            {loan.predecessor_loan_id != null && (
              <LoanLink
                label="Renewal of"
                id={loan.predecessor_loan_id}
                name={loan.predecessor_loan_name}
                onOpen={onOpenLoan}
              />
            )}
            {loan.renewal_loan_id != null && (
              <LoanLink label="Renewed by" id={loan.renewal_loan_id} name={loan.renewal_loan_name} onOpen={onOpenLoan} />
            )}
          </dl>
        )}
        <LoanWarningsSection loan={loan} onChanged={onChanged} />
        <PostInterestToDate loan={loan} onPosted={onChanged} />
        <LoanPayOut loan={loan} accounts={accounts} onChanged={onChanged} />
        <LoanRenewSection loan={loan} accounts={accounts} onAccountCreated={onAccountCreated} parties={parties} onRenewed={onChanged} />
        <LoanChangesSection loan={loan} canManage={canManage} onChanged={onChanged} />
        <LoanReconciliationsSection loan={loan} accounts={accounts} onAccountCreated={onAccountCreated} onChanged={onChanged} />
        {/* Posting interest, a reconciliation, a rate change or a payout changes the Loan: remount to reload the schedule. */}
        <LoanScheduleView
          key={`${loan.current_balance}:${loan.reconciliations.length}:${loan.updated_at}:${loan.changes.length}:${loan.payout_date}`}
          loanId={loan.id}
        />
      </div>
    </section>
  );
}

function LoanLink(props: { label: string; id: number; name: string | null; onOpen: (id: number) => void }) {
  return (
    <div className="loan-terms-item">
      <dt>{props.label}</dt>
      <dd>
        <button type="button" className="link-button" onClick={() => props.onOpen(props.id)}>
          {props.name ?? `Loan #${props.id}`}
        </button>
      </dd>
    </div>
  );
}

interface NewLoanDialogProps {
  accounts: Account[];
  onAccountCreated?: (account: Account) => void;
  parties: Party[];
  isMac: boolean;
  onClose: () => void;
  onCreated: (loan: Loan) => void;
}

/** The preview's check of its balance after the first payment against the lender's (#378). */
function FirstPaymentCheckPanel({
  check,
  onUse,
}: {
  check: FirstPaymentCheck;
  onUse: (startDate: string, method: OddDaysMethod) => void;
}) {
  return (
    <div role="status" aria-label="First payment check" className="loan-first-payment-check">
      {check.matches ? (
        <p>
          The balance after the first payment on {check.first_payment_date},{" "}
          {formatMoney(check.calculated_balance)}, matches the lender&apos;s.
        </p>
      ) : (
        <>
          <p>
            The balance after the first payment on {check.first_payment_date} works out to{" "}
            {formatMoney(check.calculated_balance)}, but the lender&apos;s is {formatMoney(check.lender_balance)}: a
            difference of {formatMoney(check.difference)}. Renewal documents are often dated a day after the date
            their interest runs from, so the start date may need to be the day before.
          </p>
          {check.suggestions.length > 0 ? (
            <ul>
              {check.suggestions.map((s) => {
                const method = ODD_DAYS_LABELS[s.odd_days_method].toLowerCase();
                return (
                  <li key={`${s.start_date}-${s.odd_days_method}`}>
                    <button
                      type="button"
                      className="button-secondary"
                      onClick={() => onUse(s.start_date, s.odd_days_method)}
                    >
                      Use start date {s.start_date} with {method} odd-days interest
                    </button>{" "}
                    matches the lender&apos;s balance.
                  </li>
                );
              })}
            </ul>
          ) : (
            <p>
              No start date a day either side, or the other odd-days method, matches it. Check the opening
              balance, rate and payment against the lender&apos;s documents.
            </p>
          )}
        </>
      )}
    </div>
  );
}

function NewLoanDialog({ accounts, onAccountCreated, parties, isMac, onClose, onCreated }: NewLoanDialogProps) {
  const ref = useModal(onClose);
  const [form, setForm] = useState<Form>(EMPTY_FORM);
  // The form as of the last field left (or choice made): the preview follows it, not each keystroke.
  const [committed, setCommitted] = useState<Form>(EMPTY_FORM);
  // Whether the payment is one the user typed; otherwise the preview fills in the standard payment.
  const [paymentManual, setPaymentManual] = useState(false);
  const paymentManualRef = useRef(paymentManual);
  paymentManualRef.current = paymentManual;
  // The payment field has been typed in since it was last left.
  const paymentEdited = useRef(false);
  // The latest standard payment, from the preview or worked out on its own before the dates are in.
  const [standard, setStandard] = useState<string | null>(null);
  const [preview, setPreview] = useState<LoanPreview | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [difference, setDifference] = useState<OpeningDifferenceError | null>(null);
  const adjustment = useAdjustmentAccount("equity", onAccountCreated);

  const terms = useMemo(() => termsOf(form), [form]);
  const previewTerms = useMemo(() => termsOf(withPayment(committed, paymentManual)), [committed, paymentManual]);
  const paymentTerms = useMemo(() => paymentTermsOf(committed), [committed]);
  const firstPaymentBalance = committed.first_payment_balance.trim() || null;
  const termsKey = JSON.stringify([previewTerms, firstPaymentBalance, paymentTerms]);

  useEffect(() => {
    const automatic = () => !paymentManualRef.current && !paymentEdited.current;
    const applyStandard = (payment: string | null) => {
      setStandard(payment);
      if (automatic()) setForm((f) => ({ ...f, payment: payment ?? "" }));
    };
    if (!previewTerms) setPreview(null);
    if (!previewTerms && !paymentTerms) {
      applyStandard(null);
      return;
    }
    let active = true;
    const timer = setTimeout(() => {
      if (!previewTerms) {
        // The dates aren't all in yet: the payment can still be worked out on its own.
        standardLoanPayment(paymentTerms!).then(
          (r) => {
            if (!active) return;
            applyStandard(r.standard_payment);
            setPreviewError(null);
          },
          (err) => {
            if (!active) return;
            applyStandard(null);
            setPreviewError(errorText(err, "Could not work out the payment"));
          },
        );
        return;
      }
      previewLoan({ ...previewTerms, first_payment_balance: firstPaymentBalance }).then(
        (p) => {
          if (!active) return;
          setPreview(p);
          applyStandard(p.standard_payment);
          setPreviewError(null);
        },
        (err) => {
          if (!active) return;
          setPreview(null);
          setPreviewError(errorText(err, "Could not preview the Loan"));
        },
      );
    }, PREVIEW_DELAY_MS);
    return () => {
      active = false;
      clearTimeout(timer);
    };
    // termsKey stands for previewTerms: a new object each render with the same content must not re-preview.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [termsKey]);

  /** Set a field; a choice (`commit`) updates the preview at once, typing only once the field is left. */
  function field<K extends keyof Form>(key: K, value: Form[K], commit = false) {
    const next = { ...form, [key]: value };
    setForm(next);
    if (commit) setCommitted(next);
    setDifference(null);
  }

  function fieldLeft() {
    setCommitted(form);
  }

  /** A payment typed in is kept; clearing it goes back to the standard payment. */
  function paymentLeft() {
    if (paymentEdited.current) {
      paymentEdited.current = false;
      const manual = form.payment.trim() !== "";
      setPaymentManual(manual);
      if (!manual) {
        const next = { ...form, payment: standard ?? "" };
        setForm(next);
        setCommitted(next);
        return;
      }
    }
    setCommitted(form);
  }

  function applySuggestion(startDate: string, method: OddDaysMethod) {
    const next = { ...form, start_date: startDate, odd_days_method: method };
    setForm(next);
    setCommitted(next);
    setDifference(null);
  }

  const active = (list: Account[], type: string) => list.filter((a) => a.type === type && a.is_active);
  const liabilityAccounts = active(accounts, "liability");
  const expenseAccounts = active(accounts, "expense");
  const activeParties = parties.filter((p) => p.is_active);
  const adjustmentAccounts = accounts.filter(
    (a) => a.is_active && String(a.id) !== form.liability_account_id,
  );

  const ready =
    terms != null && form.name.trim() !== "" && form.lender_party_id !== "" &&
    form.liability_account_id !== "" && form.interest_account_id !== "";

  async function save(withAdjustment = false) {
    if (!terms || !ready || saving) return;
    setSaving(true);
    setError(null);
    try {
      const manual = paymentManual || (paymentEdited.current && form.payment.trim() !== "");
      const adjustmentAccountId = withAdjustment ? await adjustment.resolve() : undefined;
      onCreated(await createLoan(createInputOf(form, termsOf(withPayment(form, manual)) ?? terms, adjustmentAccountId)));
    } catch (err) {
      if (err instanceof OpeningDifferenceError) {
        setDifference(err);
      } else {
        setError(errorText(err, "Could not create the Loan"));
      }
    } finally {
      setSaving(false);
    }
  }

  const saveRef = useRef(save);
  saveRef.current = save;
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (isSaveChord(e)) {
        e.preventDefault();
        void saveRef.current();
      }
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, []);

  const text = (
    key: keyof Form,
    label: string,
    help: string,
    type = "text",
    extra: Record<string, string> = {},
  ) => (
    <LoanField label={label} help={help}>
      {(control) => (
        <input
          {...control}
          type={type}
          value={form[key] as string}
          onChange={(e) => field(key, e.target.value)}
          onBlur={fieldLeft}
          {...extra}
        />
      )}
    </LoanField>
  );

  function choice<K extends keyof Form>(
    key: K,
    label: string,
    help: string,
    labels: Record<string, string>,
    extra: { none?: string } = {},
  ) {
    return (
      <LoanField label={label} help={help}>
        {(control) => (
          <select {...control} value={form[key] as string} onChange={(e) => field(key, e.target.value as Form[K], true)}>
            {extra.none !== undefined && <option value="">{extra.none}</option>}
            {Object.entries(labels).map(([value, text]) => (
              <option key={value} value={value}>
                {text}
              </option>
            ))}
          </select>
        )}
      </LoanField>
    );
  }

  function accountChoice(key: keyof Form, label: string, help: string, options: { id: number; name: string }[]) {
    return (
      <LoanField label={label} help={help}>
        {(control) => (
          <select {...control} value={form[key] as string} onChange={(e) => field(key, e.target.value, true)}>
            <option value="">Select…</option>
            {options.map((o) => (
              <option key={o.id} value={o.id}>
                {o.name}
              </option>
            ))}
          </select>
        )}
      </LoanField>
    );
  }

  return (
    <dialog
      ref={ref}
      className="cheque-dialog cheque-dialog-preview loan-create-dialog"
      aria-labelledby="loan-create-dialog-title"
      onClose={onClose}
    >
      <form
        method="dialog"
        className="cheque-dialog-inner"
        noValidate
        onKeyDown={helpLastTabOrder({ wrap: true })}
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <div className="cheque-dialog-header">
          <h2 id="loan-create-dialog-title">New Loan</h2>
          <button type="button" className="button-secondary" onClick={onClose}>
            Close
          </button>
        </div>
        <p className="muted">
          A new Loan starts from its advance; an existing one from the lender&apos;s balance on a statement date.
          Creating a Loan never posts the advance.
        </p>

        {text("name", "Name", LOAN_FIELD_HELP.name)}
        <div className="cheque-form-grid loan-form-grid">
          {accountChoice("lender_party_id", "Lender", LOAN_FIELD_HELP.lender, activeParties)}
          {accountChoice("liability_account_id", "Liability account", LOAN_FIELD_HELP.liability_account, liabilityAccounts)}
          {accountChoice("interest_account_id", "Interest expense account", LOAN_FIELD_HELP.interest_account, expenseAccounts)}

          {text("start_date", "Start date", LOAN_FIELD_HELP.start_date, "date")}
          {text("maturity_date", "Maturity date", LOAN_FIELD_HELP.maturity_date, "date")}
          {text("amortization_months", "Amortization (months)", LOAN_FIELD_HELP.amortization_months, "text", { inputMode: "numeric" })}

          {text("opening_balance", "Opening balance", LOAN_FIELD_HELP.opening_balance, "text", { inputMode: "decimal" })}
          {text("annual_rate", "Annual rate (%)", LOAN_FIELD_HELP.annual_rate, "text", { inputMode: "decimal" })}
          {choice("payment_frequency", "Payment frequency", LOAN_FIELD_HELP.payment_frequency, FREQUENCY_LABELS)}

          <LoanField label="Payment" help={LOAN_FIELD_HELP.payment}>
            {(control) => (
              <input
                {...control}
                type="text"
                inputMode="decimal"
                value={form.payment}
                onChange={(e) => {
                  paymentEdited.current = true;
                  field("payment", e.target.value);
                }}
                onBlur={paymentLeft}
              />
            )}
          </LoanField>
          {text("first_payment_date", "First payment date", LOAN_FIELD_HELP.first_payment_date, "date")}
          {text(
            "first_payment_balance", "Balance after first payment", LOAN_FIELD_HELP.first_payment_balance, "text",
            { inputMode: "decimal" },
          )}

          {form.payment_frequency === "semi_monthly" &&
            text("second_payment_day", "Second payment day", LOAN_FIELD_HELP.second_payment_day, "text", { inputMode: "numeric" })}
        </div>

        <details className="loan-advanced">
          <summary>Advanced</summary>
          <div className="cheque-form-grid loan-form-grid">
            {text("advance_date", "Advance date", LOAN_FIELD_HELP.advance_date, "date")}
            {text("original_principal", "Original principal", LOAN_FIELD_HELP.original_principal, "text", { inputMode: "decimal" })}
            {choice("interest_adjustment_mode", "Interest adjustment", LOAN_FIELD_HELP.interest_adjustment, ADJUSTMENT_MODE_LABELS, {
              none: "None",
            })}
            {choice("compounding", "Compounding", LOAN_FIELD_HELP.compounding, COMPOUNDING_LABELS)}
            {choice("odd_days_method", "Odd-days interest", LOAN_FIELD_HELP.odd_days_method, ODD_DAYS_LABELS)}
            {choice("rate_change_policy", "Rate change", LOAN_FIELD_HELP.rate_change_policy, POLICY_LABELS)}
            {text("grace_days", "Grace period (days)", LOAN_FIELD_HELP.grace_days, "text", { inputMode: "numeric" })}
          </div>
        </details>
        <LoanRenewalGuide forNewLoan />

        {preview?.first_payment_check && (
          <FirstPaymentCheckPanel check={preview.first_payment_check} onUse={applySuggestion} />
        )}

        {previewError && (
          <p className="error" role="alert">
            {previewError}
          </p>
        )}
        {preview && (
          <div className="loan-preview">
            <p>
              Standard payment: {preview.standard_payment}
              {form.payment.trim() && form.payment.trim() !== preview.standard_payment
                ? ` (using the lender's ${preview.payment})`
                : ""}
              {" · "}Balance at maturity: {formatMoney(preview.balance_at_maturity)}
            </p>
            <table className="journal-table" aria-label="Projected amortization schedule">
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Payment</th>
                  <th>Interest</th>
                  <th>Principal</th>
                  <th>Balance</th>
                </tr>
              </thead>
              <tbody>
                {preview.rows.map((r) => (
                  <tr key={`${r.kind}-${r.date}`}>
                    <td>
                      {r.date}
                      {r.kind === "interest_adjustment" ? " (interest adjustment)" : ""}
                    </td>
                    <td>{formatMoney(r.payment)}</td>
                    <td>{formatMoney(r.interest)}</td>
                    <td>{formatMoney(r.principal)}</td>
                    <td>{formatMoney(r.balance)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {difference && (
          <fieldset aria-label="Opening difference" className="loan-opening-difference">
            <legend>Opening difference</legend>
            <p>
              The account balance {formatMoney(difference.accountBalance)} at {form.start_date} differs from the
              opening balance {formatMoney(difference.openingBalance)}: difference{" "}
              {formatMoney(difference.difference)}. Choose the account that absorbs it (for example where the
              advance went, or opening balance equity).
            </p>
            <AdjustmentAccountField
              label="Account to absorb the difference"
              state={adjustment}
              accounts={adjustmentAccounts}
              emptyLabel="Select…"
            />
            <button
              type="button"
              disabled={!adjustment.complete || saving}
              onClick={() => void save(true)}
            >
              Create with adjustment
            </button>
          </fieldset>
        )}

        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="dialog-actions">
          <button type="button" className="button-secondary" onClick={onClose}>
            Cancel
          </button>
          <button
            type="submit"
            disabled={!ready || saving}
            title={saveActionTooltip(isMac)}
            aria-label={isMac ? "Create loan (⌘+S)" : "Create loan (Ctrl+S)"}
            aria-keyshortcuts={saveAriaKeyShortcuts(isMac)}
          >
            {saving ? "Creating…" : "Create loan"}
          </button>
        </div>
      </form>
    </dialog>
  );
}
