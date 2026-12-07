import { useState } from "react";

import { errorText } from "../api/errors";
import { Loan, postInterestToDate } from "../api/loans";
import { useCan } from "../auth/permissions";

/** Today in the browser's time zone, as YYYY-MM-DD. */
function localToday(): string {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/**
 * A Loan's "Post interest to date" action (#382): posts every Interest charge due up to the
 * chosen date, with a partial one on it, e.g. at month-end or year-end. Hidden without
 * `loans:manage`.
 */
export function PostInterestToDate({ loan, onPosted }: { loan: Loan; onPosted: (loan: Loan) => void }) {
  const can = useCan();
  const [asOf, setAsOf] = useState(localToday);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (!can("loans:manage")) return null;

  async function post() {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      onPosted(await postInterestToDate(loan.id, asOf));
      setMessage(`Interest posted to ${asOf}.`);
    } catch (err) {
      setError(errorText(err, "Could not post interest"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="loan-post-interest">
      <label>
        Post interest to
        <input type="date" value={asOf} max={localToday()} onChange={(e) => setAsOf(e.target.value)} />
      </label>
      <button type="button" disabled={busy || !asOf} onClick={() => void post()}>
        Post interest to date
      </button>
      {message && <p className="muted">{message}</p>}
      {error && <p className="error-text">{error}</p>}
    </div>
  );
}
