import { useCallback, useEffect, useRef, useState } from "react";
import { RefreshCcw } from "lucide-react";

import type { Account } from "../api/accounts";
import {
  CaptureDetailOut,
  CaptureOut,
  CapturePaymentKind,
  CaptureUpdateInput,
  DuplicateMatch,
  discardCapture,
  fetchCaptureDocument,
  getCapture,
  listCaptures,
  mergeCapture,
  postCapture,
  updateCapture,
} from "../api/captures";
import { errorText } from "../api/errors";
import { Party, createParty } from "../api/parties";
import { useCan } from "../auth/permissions";
import { useFormSaveRevertShortcuts } from "../hooks/useFormSaveRevertShortcuts";
import { SetUpPhoneDialog } from "./SetUpPhone";
import { SmartphoneUserRound } from "./SmartphoneUserRoundIcon";
import { RegisterListCard, RegisterListChrome, RegisterListTable } from "./RegisterListLayout";
import { TableRowIconButton } from "./TableRowIconButton";

interface Props {
  accounts: Account[];
  parties: Party[];
  onPartyCreated: (party: Party) => void;
  /** Called with the number of Captures waiting for review whenever the list loads (the tab badge). */
  onPendingCountChange?: (count: number) => void;
}

interface Form {
  party_id: string;
  party_name: string;
  expense_account_id: string;
  amount: string;
  bill_date: string;
  due_date: string;
  summary: string;
  external_reference: string;
  payment_kind: CapturePaymentKind;
  cash_account_id: string;
}

function toForm(c: CaptureOut): Form {
  return {
    party_id: c.party_id == null ? "" : String(c.party_id),
    party_name: c.party_name ?? "",
    expense_account_id: String(c.expense_account_id),
    amount: c.amount,
    bill_date: c.bill_date,
    due_date: c.due_date ?? "",
    summary: c.summary,
    external_reference: c.external_reference ?? "",
    payment_kind: c.payment_kind,
    cash_account_id: c.cash_account_id == null ? "" : String(c.cash_account_id),
  };
}

function toUpdate(f: Form): CaptureUpdateInput {
  return {
    party_id: f.party_id ? Number(f.party_id) : null,
    party_name: f.party_name.trim() || null,
    expense_account_id: Number(f.expense_account_id),
    amount: f.amount.trim(),
    bill_date: f.bill_date,
    due_date: f.due_date || null,
    summary: f.summary,
    external_reference: f.external_reference.trim() || null,
    payment_kind: f.payment_kind,
    cash_account_id: f.payment_kind === "cash" && f.cash_account_id ? Number(f.cash_account_id) : null,
  };
}

const PENDING_LIMIT = 500;
const RECENT_LIMIT = 50;

function uploader(c: CaptureOut): string {
  return c.uploaded_via ? `${c.uploaded_by} via ${c.uploaded_via}` : c.uploaded_by;
}

function reviewer(c: CaptureOut): string {
  if (!c.reviewed_by) return "—";
  return c.reviewed_via ? `${c.reviewed_by} via ${c.reviewed_via}` : c.reviewed_by;
}

function outcome(c: CaptureOut): string {
  if (c.status === "discarded") return c.discard_reason ?? "";
  if (c.merged_entry_id != null) return `Merged into entry ${c.merged_entry_id}`;
  if (c.journal_entry_id != null) return `Posted as entry ${c.journal_entry_id}`;
  return "Posted";
}

function matchText(m: DuplicateMatch): string {
  return `Entry ${m.journal_entry_id} · ${m.entry_date} · ${m.amount} · ${m.summary}`;
}

/** Captures tab: Captures waiting in Capture review, the review view, and the recent posted and discarded ones. */
export function CapturesSection({ accounts, parties, onPartyCreated, onPendingCountChange }: Props) {
  const can = useCan();
  const canReview = can("captures:review");
  const canSetUpPhone = can("captures:create");
  const [settingUpPhone, setSettingUpPhone] = useState(false);
  const canMerge = canReview;
  const canCreateParty = canReview && can("parties:create");

  const [pending, setPending] = useState<CaptureOut[]>([]);
  const [recent, setRecent] = useState<CaptureOut[]>([]);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);
  const [detail, setDetail] = useState<CaptureDetailOut | null>(null);
  const [form, setForm] = useState<Form | null>(null);
  const [documentUrl, setDocumentUrl] = useState<string | null>(null);
  const [documentError, setDocumentError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [merging, setMerging] = useState(false);
  const [discarding, setDiscarding] = useState(false);
  const [discardReason, setDiscardReason] = useState("");

  const reviewFormRef = useRef<HTMLFormElement>(null);
  const noFormRef = useRef<HTMLFormElement>(null);
  const notify = useRef(onPendingCountChange);
  notify.current = onPendingCountChange;

  const refresh = useCallback(async () => {
    setLoading(true);
    setListError(null);
    try {
      // Waiting Captures are fetched on their own so a long history never pushes them off the list.
      const [waiting, posted, discarded] = await Promise.all([
        listCaptures("pending_review", PENDING_LIMIT),
        listCaptures("posted", RECENT_LIMIT),
        listCaptures("discarded", RECENT_LIMIT),
      ]);
      setPending(waiting.captures);
      setRecent([...posted.captures, ...discarded.captures].sort((a, b) => b.id - a.id).slice(0, RECENT_LIMIT));
      notify.current?.(waiting.pending_count);
    } catch (err) {
      setListError(errorText(err, "Failed to load Captures"));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const openId = detail?.id;
  const hasDocument = detail?.has_document;
  useEffect(() => {
    if (openId == null || !hasDocument) {
      setDocumentUrl(null);
      return;
    }
    let active = true;
    let url: string | null = null;
    setDocumentError(null);
    void fetchCaptureDocument(openId).then(
      (blob) => {
        if (!active) return;
        url = URL.createObjectURL(blob);
        setDocumentUrl(url);
      },
      (err) => {
        if (active) setDocumentError(errorText(err, "Could not load the document"));
      },
    );
    return () => {
      active = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [openId, hasDocument]);

  function show(next: CaptureDetailOut | null) {
    setDetail(next);
    setForm(next ? toForm(next) : null);
    setMerging(false);
    setDiscarding(false);
    setDiscardReason("");
    setError(null);
  }

  async function open(id: number) {
    setBusy(true);
    try {
      show(await getCapture(id));
    } catch (err) {
      setError(errorText(err, "Could not open the Capture"));
    } finally {
      setBusy(false);
    }
  }

  async function reload(id: number) {
    try {
      const fresh = await getCapture(id);
      setDetail(fresh);
      setForm(toForm(fresh));
    } catch {
      /* keep what is on screen; the next action reports any real problem */
    }
  }

  /** Runs a review action; on success closes the review view and refreshes the list and badge. */
  async function resolve(work: () => Promise<unknown>, failureText: string) {
    if (!detail) return;
    setBusy(true);
    setError(null);
    try {
      await work();
      show(null);
      await refresh();
    } catch (err) {
      setError(errorText(err, failureText));
      await reload(detail.id);
    } finally {
      setBusy(false);
    }
  }

  async function save(extra: CaptureUpdateInput = {}) {
    if (!detail || !form) return;
    setBusy(true);
    setError(null);
    try {
      await updateCapture(detail.id, { ...toUpdate(form), ...extra });
      await reload(detail.id);
    } catch (err) {
      setError(errorText(err, "Could not save the details"));
    } finally {
      setBusy(false);
    }
  }

  async function createPartyFromName() {
    if (!detail || !form) return;
    const name = form.party_name.trim();
    setBusy(true);
    setError(null);
    try {
      const created = await createParty({ name, role: "vendor", is_active: true });
      onPartyCreated(created);
      await updateCapture(detail.id, { ...toUpdate(form), party_id: created.id, party_name: null });
      await reload(detail.id);
    } catch (err) {
      setError(errorText(err, `Could not create party "${name}"`));
    } finally {
      setBusy(false);
    }
  }

  const dirty = detail != null && form != null && JSON.stringify(form) !== JSON.stringify(toForm(detail));
  const hasDuplicates = (detail?.duplicate_matches.length ?? 0) > 0;

  /** Posts the Capture. Unsaved edits are saved first and the refreshed duplicates shown: the
   * reviewer only acknowledges duplicates they have seen for the details being posted. */
  async function post() {
    if (!detail || !form) return;
    let current = detail;
    if (dirty) {
      setBusy(true);
      setError(null);
      try {
        await updateCapture(detail.id, toUpdate(form));
        current = await getCapture(detail.id);
      } catch (err) {
        setError(errorText(err, "Could not save the details"));
        setBusy(false);
        return;
      }
      setDetail(current);
      setForm(toForm(current));
      const shown = new Set(detail.duplicate_matches.map((m) => m.journal_entry_id));
      if (current.duplicate_matches.some((m) => !shown.has(m.journal_entry_id))) {
        setError("Saving your changes found possible duplicates you have not seen. Check them, then click Post again.");
        setBusy(false);
        return;
      }
      setBusy(false);
    }
    const seen =
      current.duplicate_matches.length > 0 || current.review_reasons.some((r) => r.code === "possible_duplicate");
    await resolve(() => postCapture(current.id, seen), "Could not post the Capture");
  }

  function revertEdits() {
    if (detail) setForm(toForm(detail));
  }

  useFormSaveRevertShortcuts({
    createFormRef: noFormRef,
    editFormRef: reviewFormRef,
    editingId: detail?.id ?? null,
    canSubmitCreate: false,
    canSubmitEdit: canReview,
    createSubmitting: false,
    editSubmitting: busy,
    requestCreateSubmit: () => {},
    requestEditSubmit: () => void save(),
    requestEditRevert: revertEdits,
  });

  const activeFor = (current: string, list: Account[]) =>
    list.filter((a) => a.is_active || String(a.id) === current);
  const expenseAccounts = activeFor(form?.expense_account_id ?? "", accounts.filter((a) => a.type === "expense"));
  const cashAccounts = activeFor(form?.cash_account_id ?? "", accounts.filter((a) => a.type === "asset"));
  const partyOptions = parties.filter((p) => p.is_active || String(p.id) === form?.party_id);
  const partyKnown = form?.party_id ? partyOptions.some((p) => String(p.id) === form.party_id) : true;

  function field<K extends keyof Form>(key: K, value: Form[K]) {
    setForm((f) => (f ? { ...f, [key]: value } : f));
  }

  const typedName = form?.party_name.trim() ?? "";

  return (
    <RegisterListCard>
      <RegisterListChrome>
        <div className="cheque-register-toolbar">
          <h2>Captures</h2>
          <div className="cheque-register-actions">
            <TableRowIconButton
              aria-label="Refresh list"
              title="Refresh list"
              disabled={loading}
              onClick={() => void refresh()}
            >
              <RefreshCcw size={18} strokeWidth={2} aria-hidden />
            </TableRowIconButton>
            {canSetUpPhone && (
              <TableRowIconButton
                aria-label="Set up phone"
                title="Set up phone: install the Companion app and pair it"
                onClick={() => setSettingUpPhone(true)}
              >
                <SmartphoneUserRound size={18} strokeWidth={2} aria-hidden />
              </TableRowIconButton>
            )}
          </div>
        </div>
        <p className="muted">Bills photographed on the phone that need a look before they are posted.</p>
        {listError && <p role="alert" className="error">{listError}</p>}
      </RegisterListChrome>

      <RegisterListTable
        aria-label="Captures waiting for review"
        header={
          <tr>
            <th>Summary</th>
            <th>Amount</th>
            <th>Bill date</th>
            <th>Uploaded by</th>
            <th>Needs review</th>
          </tr>
        }
      >
        {loading && pending.length === 0 ? (
          <tr>
            <td colSpan={5} className="muted">Loading…</td>
          </tr>
        ) : pending.length === 0 ? (
          <tr>
            <td colSpan={5}>No Captures are waiting for review.</td>
          </tr>
        ) : (
          pending.map((c) => (
            <tr key={c.id} className={detail?.id === c.id ? "row-selected" : undefined}>
              <td>
                <button type="button" className="link-button" onClick={() => void open(c.id)}>
                  {c.summary}
                </button>
              </td>
              <td>{c.amount}</td>
              <td>{c.bill_date}</td>
              <td>{uploader(c)}</td>
              <td>{c.review_reasons.map((r) => r.code).join(", ")}</td>
            </tr>
          ))
        )}
      </RegisterListTable>

      {detail && form && (
        <section className="capture-review" aria-labelledby="capture-review-heading">
          <h3 id="capture-review-heading">Review capture</h3>
          <p className="muted">
            Uploaded by {uploader(detail)}, captured {new Date(detail.captured_at).toLocaleString()}.
          </p>
          {error && <p role="alert" className="error">{error}</p>}
          <div className="capture-review-body" style={{ display: "flex", gap: "1rem", flexWrap: "wrap" }}>
            <div style={{ flex: "1 1 24rem", minHeight: "24rem" }}>
              {documentError && <p className="error">{documentError}</p>}
              {documentUrl ? (
                <iframe
                  title="Capture document"
                  src={documentUrl}
                  style={{ width: "100%", height: "32rem", border: "1px solid var(--border, #ccc)" }}
                />
              ) : (
                !documentError && <p className="muted">{detail.has_document ? "Loading document…" : "No document."}</p>
              )}
            </div>
            <form
              ref={reviewFormRef}
              style={{ flex: "1 1 20rem" }}
              onSubmit={(e) => {
                e.preventDefault();
                void save();
              }}
            >
              <fieldset disabled={!canReview || busy} style={{ border: 0, padding: 0 }}>
                <label>
                  Party
                  <select value={form.party_id} onChange={(e) => field("party_id", e.target.value)}>
                    <option value="">— none selected —</option>
                    {!partyKnown && <option value={form.party_id}>Party {form.party_id}</option>}
                    {partyOptions.map((p) => (
                      <option key={p.id} value={String(p.id)}>{p.name}</option>
                    ))}
                  </select>
                </label>
                <label>
                  Typed party name
                  <input value={form.party_name} onChange={(e) => field("party_name", e.target.value)} />
                </label>
                {canCreateParty && !form.party_id && typedName && (
                  <button type="button" onClick={() => void createPartyFromName()}>
                    {`Create party “${typedName}”`}
                  </button>
                )}
                <label>
                  Expense account
                  <select value={form.expense_account_id} onChange={(e) => field("expense_account_id", e.target.value)}>
                    {expenseAccounts.map((a) => (
                      <option key={a.id} value={String(a.id)}>{a.name}</option>
                    ))}
                  </select>
                </label>
                <label>
                  Amount
                  <input value={form.amount} onChange={(e) => field("amount", e.target.value)} inputMode="decimal" />
                </label>
                <label>
                  Bill date
                  <input type="date" value={form.bill_date} onChange={(e) => field("bill_date", e.target.value)} />
                </label>
                <label>
                  Due date
                  <input type="date" value={form.due_date} onChange={(e) => field("due_date", e.target.value)} />
                </label>
                <label>
                  Summary
                  <input value={form.summary} onChange={(e) => field("summary", e.target.value)} />
                </label>
                <label>
                  Reference
                  <input
                    value={form.external_reference}
                    onChange={(e) => field("external_reference", e.target.value)}
                  />
                </label>
                <label>
                  Payment
                  <select
                    value={form.payment_kind}
                    onChange={(e) => field("payment_kind", e.target.value as CapturePaymentKind)}
                  >
                    <option value="unpaid">Unpaid</option>
                    <option value="card_or_transfer">Paid by card or transfer</option>
                    <option value="cash">Paid in cash</option>
                  </select>
                </label>
                {form.payment_kind === "cash" && (
                  <label>
                    Cash account
                    <select value={form.cash_account_id} onChange={(e) => field("cash_account_id", e.target.value)}>
                      <option value="">— none selected —</option>
                      {cashAccounts.map((a) => (
                        <option key={a.id} value={String(a.id)}>{a.name}</option>
                      ))}
                    </select>
                  </label>
                )}
              </fieldset>
              {canReview && (
                <>
                  <button type="submit" disabled={busy} title="Save details (Ctrl+S)" aria-keyshortcuts="Control+S">
                    Save details
                  </button>
                  <button
                    type="button"
                    disabled={busy || !dirty}
                    onClick={revertEdits}
                    title="Discard changes (Ctrl+Shift+D)"
                    aria-keyshortcuts="Control+Shift+D"
                  >
                    Discard changes
                  </button>
                </>
              )}
            </form>
          </div>

          <h4>Review reasons</h4>
          {detail.review_reasons.length === 0 ? (
            <p>No review reasons.</p>
          ) : (
            <ul>
              {detail.review_reasons.map((r, i) => (
                <li key={`${r.code}-${i}`}>{r.message}</li>
              ))}
            </ul>
          )}

          {hasDuplicates && (
            <section aria-label="Possible duplicates">
              <h4>Possible duplicates</h4>
              <ul>
                {detail.duplicate_matches.map((m) => (
                  <li key={m.journal_entry_id}>{matchText(m)}</li>
                ))}
              </ul>
            </section>
          )}

          {canReview && (
            <div className="dialog-actions">
              <button type="button" disabled={busy} onClick={() => void post()}>Post</button>
              {canMerge && hasDuplicates && (
                <button type="button" disabled={busy} onClick={() => setMerging((v) => !v)}>
                  Merge into existing…
                </button>
              )}
              <button type="button" disabled={busy} onClick={() => setDiscarding((v) => !v)}>Discard</button>
              <button type="button" disabled={busy} onClick={() => show(null)}>Close</button>
            </div>
          )}
          {canReview && merging && (
            <div role="group" aria-label="Merge into existing entry">
              <p>Attach this document to an existing entry instead of posting a new Bill.</p>
              {detail.duplicate_matches.map((m) => (
                <div key={m.journal_entry_id}>
                  <span>{matchText(m)} </span>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      void resolve(() => mergeCapture(detail.id, m.journal_entry_id), "Could not merge the Capture")
                    }
                  >
                    {`Merge into entry ${m.journal_entry_id}`}
                  </button>
                </div>
              ))}
            </div>
          )}
          {canReview && discarding && (
            <div role="group" aria-label="Discard capture">
              <label>
                Discard reason
                <input value={discardReason} onChange={(e) => setDiscardReason(e.target.value)} />
              </label>
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  void resolve(() => discardCapture(detail.id, discardReason), "Could not discard the Capture")
                }
              >
                Confirm discard
              </button>
            </div>
          )}
        </section>
      )}

      <h3>Recent</h3>
      <RegisterListTable
        aria-label="Recent Captures"
        header={
          <tr>
            <th>Summary</th>
            <th>Amount</th>
            <th>Status</th>
            <th>Uploaded by</th>
            <th>Reviewed by</th>
            <th>Outcome</th>
          </tr>
        }
      >
        {loading && recent.length === 0 ? (
          <tr>
            <td colSpan={6} className="muted">Loading…</td>
          </tr>
        ) : recent.length === 0 ? (
          <tr>
            <td colSpan={6}>
              No posted or discarded Captures yet.
              {canSetUpPhone && " To photograph Bills on a phone, use Set up phone (the phone button at the top right)."}
            </td>
          </tr>
        ) : (
          recent.map((c) => (
            <tr key={c.id}>
              <td>{c.summary}</td>
              <td>{c.amount}</td>
              <td>{c.status === "posted" ? "Posted" : "Discarded"}</td>
              <td>{uploader(c)}</td>
              <td>{reviewer(c)}</td>
              <td>{outcome(c)}</td>
            </tr>
          ))
        )}
      </RegisterListTable>
      {canSetUpPhone && <SetUpPhoneDialog open={settingUpPhone} onClose={() => setSettingUpPhone(false)} />}
    </RegisterListCard>
  );
}
