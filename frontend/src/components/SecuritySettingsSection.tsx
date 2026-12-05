import { FormEvent, useEffect, useRef, useState } from "react";

import {
  ATTACKERS,
  getSecuritySettings,
  type SecuritySettings,
  type SecuritySettingsUpdate,
  updateSecuritySettings,
} from "../api/security";
import { useCan } from "../auth/permissions";

type Draft = Required<SecuritySettingsUpdate>;

function draftOf(settings: SecuritySettings): Draft {
  return {
    password_min_length: settings.password_min_length,
    password_history: settings.password_history,
    password_attacker: settings.password_attacker,
    password_crack_time: settings.password_crack_time,
    session_idle_timeout: settings.session_idle_timeout,
    session_max_lifetime: settings.session_max_lifetime,
  };
}

/** Security settings: the password policy and Session lifetimes; editable with `security-settings:update`. */
export function SecuritySettingsSection() {
  const canUpdate = useCan()("security-settings:update");
  const [saved, setSaved] = useState<SecuritySettings | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const formRef = useRef<HTMLFormElement>(null);

  useEffect(() => {
    getSecuritySettings()
      .then((settings) => {
        setSaved(settings);
        setDraft(draftOf(settings));
      })
      .catch((err: unknown) => setError(err instanceof Error ? err.message : String(err)));
  }, []);

  function discard() {
    if (!saved) return;
    setDraft(draftOf(saved));
    setError(null);
    setMessage(null);
  }

  useEffect(() => {
    if (!canUpdate) return undefined;
    const onKeyDown = (e: KeyboardEvent) => {
      const saveChord =
        (e.key === "s" || e.key === "S") && (e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey;
      const discardChord =
        (e.key === "d" || e.key === "D") && (e.metaKey || e.ctrlKey) && e.shiftKey && !e.altKey;
      if (saveChord) {
        e.preventDefault();
        formRef.current?.requestSubmit();
      } else if (discardChord) {
        e.preventDefault();
        discard();
      }
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, [saved, canUpdate]);

  function edit<K extends keyof Draft>(key: K, value: Draft[K]) {
    setDraft((d) => (d ? { ...d, [key]: value } : d));
    setMessage(null);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!draft) return;
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const settings = await updateSecuritySettings(draft);
      setSaved(settings);
      setDraft(draftOf(settings));
      setMessage("Security settings saved.");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card journal-card-wide">
      <h2>Security settings</h2>
      <p className="muted">
        Durations are a whole number followed by s, m, h, d or y (for example 8h, 7d, 3y). Session changes apply to
        Sessions already signed in.
      </p>
      {draft && saved && (
        <form ref={formRef} className="security-settings-form" onSubmit={submit}>
          <label htmlFor="sec-min-length">Minimum password length (8–128)</label>
          <input disabled={!canUpdate} id="sec-min-length" type="number" min={8} max={128} value={draft.password_min_length}
            onChange={(e) => edit("password_min_length", Number(e.target.value))} />
          <label htmlFor="sec-history">Password history (0–24, 0 turns it off)</label>
          <input disabled={!canUpdate} id="sec-history" type="number" min={0} max={24} value={draft.password_history}
            onChange={(e) => edit("password_history", Number(e.target.value))} />
          <label htmlFor="sec-attacker">Attacker</label>
          <select disabled={!canUpdate} id="sec-attacker" value={draft.password_attacker}
            onChange={(e) => edit("password_attacker", e.target.value)}>
            {ATTACKERS.map((a) => (
              <option key={a.name} value={a.name}>{`${a.name} (${a.rate})`}</option>
            ))}
          </select>
          <label htmlFor="sec-crack-time">Crack time</label>
          <input disabled={!canUpdate} id="sec-crack-time" value={draft.password_crack_time}
            onChange={(e) => edit("password_crack_time", e.target.value)} />
          <label htmlFor="sec-idle">Session idle timeout (5m–30d)</label>
          <input disabled={!canUpdate} id="sec-idle" value={draft.session_idle_timeout}
            onChange={(e) => edit("session_idle_timeout", e.target.value)} />
          <label htmlFor="sec-lifetime">Session max lifetime (idle timeout–365d)</label>
          <input disabled={!canUpdate} id="sec-lifetime" value={draft.session_max_lifetime}
            onChange={(e) => edit("session_max_lifetime", e.target.value)} />
          <span>Required guesses</span>
          <span data-testid="required-guesses">
            10<sup>{saved.password_required_log10.toFixed(1)}</sup>
          </span>
          {canUpdate && (
            <div className="form-actions-inline">
              <button type="submit" disabled={busy}>Save security settings</button>
            </div>
          )}
        </form>
      )}
      {error && <p className="error-text" role="alert">{error}</p>}
      {message && <p className="muted" role="status">{message}</p>}
    </section>
  );
}
