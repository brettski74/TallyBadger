import { FormEvent, useEffect, useState } from "react";

import { PHONE_PRESET, createApiKey, type CreatedApiKey } from "../api/apiKeys";
import { errorText } from "../api/errors";
import { companionAppApkUrl, getCompanionAppVersion, type CompanionAppVersion } from "../api/companionApp";
import { CreatedApiKeyNotice, QrImage } from "./CreatedApiKeyNotice";

const DEFAULT_KEY_NAME = "Phone (Companion app)";

interface Props {
  /** Start folded away (the owner has already onboarded a phone); the person can still open it. */
  collapsed?: boolean;
}

type VersionState =
  | { state: "loading" }
  | { state: "none" }
  | { state: "error"; message: string }
  | { state: "ready"; version: CompanionAppVersion };

/** Walks the owner through onboarding a phone: install the Companion app, then pair it with a phone-preset key. */
export function SetUpPhone({ collapsed = false }: Props) {
  const [toggled, setToggled] = useState<boolean | null>(null);
  const open = toggled ?? !collapsed;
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
    <section className="set-up-phone" aria-labelledby="set-up-phone-heading">
      <h3 id="set-up-phone-heading">
        <button
          type="button"
          className="link-button"
          aria-expanded={open}
          aria-controls="set-up-phone-body"
          onClick={() => setToggled(!open)}
        >
          Set up phone
        </button>
      </h3>
      {open && (
        <div id="set-up-phone-body">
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
      )}
    </section>
  );
}
