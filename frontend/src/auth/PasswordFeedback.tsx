import { useEffect, useState } from "react";

import { checkPassword, type PasswordCheck } from "../api/security";

const CHECK_DELAY_MS = 250;

/** Live policy feedback for a new password: acceptable or not, how strong, and zxcvbn's hints. */
export function PasswordFeedback({ password, username }: { password: string; username?: string }) {
  const [check, setCheck] = useState<PasswordCheck | null>(null);

  useEffect(() => {
    setCheck(null);
    if (!password) return undefined;
    let current = true;
    const timer = window.setTimeout(() => {
      checkPassword(password, username)
        .then((result) => {
          if (current) setCheck(result);
        })
        .catch(() => undefined);
    }, CHECK_DELAY_MS);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [password, username]);

  if (!check) return null;
  return (
    <div className="password-feedback" aria-live="polite" data-testid="password-feedback">
      <p className={check.acceptable ? "password-feedback-ok" : "password-feedback-bad"}>
        {check.acceptable ? "Acceptable password" : "Not acceptable yet"}
        {" — "}
        about 10<sup>{check.guesses_log10.toFixed(1)}</sup> guesses; the policy needs 10
        <sup>{check.required_log10.toFixed(1)}</sup>
      </p>
      {check.warning && <p className="password-feedback-warning">{check.warning}</p>}
      {check.suggestions.length > 0 && (
        <ul className="password-feedback-suggestions">
          {check.suggestions.map((s) => (
            <li key={s}>{s}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
