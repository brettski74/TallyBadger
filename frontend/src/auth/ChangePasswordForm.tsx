import { FormEvent, useState } from "react";

import { changePassword, type Identity } from "../api/auth";
import { PasswordFeedback } from "./PasswordFeedback";

type Props = {
  onChanged: (user: Identity) => void;
  onCancel?: () => void;
  /** Signed in with a temporary password, which that sign-in used up, so there is no current password to ask for. */
  forced?: boolean;
};

export function ChangePasswordForm({ onChanged, onCancel, forced = false }: Props) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [repeat, setRepeat] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (next !== repeat) {
      setError("The new passwords do not match.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      onChanged(await changePassword(forced ? "" : current, next));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="auth-form" onSubmit={submit}>
      {!forced && (
        <label>
          Current password
          <input type="password" autoComplete="current-password" value={current}
            onChange={(e) => setCurrent(e.target.value)} required />
        </label>
      )}
      <label>
        New password
        <input type="password" autoComplete="new-password" value={next}
          onChange={(e) => setNext(e.target.value)} required />
      </label>
      <PasswordFeedback password={next} />
      <label>
        Repeat new password
        <input type="password" autoComplete="new-password" value={repeat}
          onChange={(e) => setRepeat(e.target.value)} required />
      </label>
      {error && <p className="auth-error" role="alert">{error}</p>}
      <div className="auth-actions">
        <button type="submit" disabled={busy}>Change password</button>
        {onCancel && <button type="button" onClick={onCancel}>Cancel</button>}
      </div>
    </form>
  );
}
