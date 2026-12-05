import { FormEvent, useEffect, useRef, useState } from "react";

import { PHONE_PRESET, createApiKey, type CreatedApiKey } from "../api/apiKeys";
import { errorText } from "../api/errors";
import { companionAppApkUrl, getCompanionAppVersion, type CompanionAppVersion } from "../api/companionApp";
import { CreatedApiKeyNotice, QrImage } from "./CreatedApiKeyNotice";

const DEFAULT_KEY_NAME = "Phone (Companion app)";

interface Props {
  open: boolean;
  onClose: () => void;
}

type VersionState =
  | { state: "loading" }
  | { state: "none" }
  | { state: "error"; message: string }
  | { state: "ready"; version: CompanionAppVersion };

/**
 * The Set up phone dialog, opened from the Captures toolbar: install the Companion app, then pair it with a
 * phone-preset key. The steps unmount on close, so a pairing QR (it carries the key's secret) never lingers.
 */
export function SetUpPhoneDialog({ open, onClose }: Props) {
  const dialogRef = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const el = dialogRef.current;
    if (open && el && !el.open) el.showModal();
    else if (!open && el?.open) el.close();
  }, [open]);

  return (
    <dialog ref={dialogRef} className="cheque-dialog set-up-phone-dialog" aria-labelledby="set-up-phone-title" onClose={onClose}>
      <div className="cheque-dialog-inner">
        <div className="cheque-dialog-header">
          <h2 id="set-up-phone-title">Set up phone</h2>
          <button type="button" className="button-secondary" onClick={onClose}>Close</button>
        </div>
        {open && <SetUpPhoneSteps />}
      </div>
    </dialog>
  );
}

function SetUpPhoneSteps() {
  const [version, setVersion] = useState<VersionState>({ state: "loading" });
  const [name, setName] = useState(DEFAULT_KEY_NAME);
  const [created, setCreated] = useState<CreatedApiKey | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    getCompanionAppVersion().then(
      (v) => live && setVersion(v ? { state: "ready", version: v } : { state: "none" }),
      (err) => live && setVersion({ state: "error", message: `Could not check for the Companion app: ${errorText(err, "unknown error")}` }),
    );
    return () => {
      live = false;
    };
  }, []);

  async function pair(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      setCreated(await createApiKey(name.trim(), PHONE_PRESET, null));
      setName(DEFAULT_KEY_NAME);
    } catch (err) {
      setError(errorText(err, "Could not create the API key"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="set-up-phone">
          <h4>1. Install the app</h4>
          {version.state === "loading" && <p className="muted">Checking for the Companion app…</p>}
          {version.state === "error" && <p className="error-text" role="alert">{version.message}</p>}
          {version.state === "none" && (
            <p className="muted">This Instance has no bundled app (it runs from source, not from an image), so there is nothing to install from here.</p>
          )}
          {version.state === "ready" && (
            <>
              <p>
                Scan this with the phone to download the Companion app, version {version.version.version_name}.
              </p>
              <QrImage className="api-key-qr" payload={companionAppApkUrl()} alt="Companion app download QR code" />
              <p className="muted">
                The phone's browser will warn about the self-signed certificate; continue past it. Android will also
                ask you to allow installs from the browser.
              </p>
            </>
          )}

          <h4>2. Pair the phone</h4>
          {created ? (
            <CreatedApiKeyNotice created={created} onDone={() => setCreated(null)} />
          ) : (
            <form className="api-key-form" aria-label="Pair phone" onSubmit={(e) => void pair(e)}>
              <label>
                Key name
                <input value={name} onChange={(e) => setName(e.target.value)} maxLength={100} required />
              </label>
              {error && <p className="error-text" role="alert">{error}</p>}
              <button type="submit" disabled={busy || !name.trim()}>Pair phone</button>
            </form>
          )}
    </div>
  );
}
