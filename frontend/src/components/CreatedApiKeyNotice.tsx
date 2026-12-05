import { useEffect, useState } from "react";

import QRCode from "qrcode";

import { getApiBase } from "../api/baseUrl";
import type { CreatedApiKey } from "../api/apiKeys";

/** Pairing payload the Companion app scans: Instance URL, the key's secret and the public key it pins (SPKI SHA-256). */
function pairingPayload(key: CreatedApiKey): string {
  return JSON.stringify({
    v: 2,
    url: getApiBase() || window.location.origin,
    key: key.secret,
    sha256: key.public_key_sha256,
  });
}

/** A QR code image encoding `payload`. */
export function QrImage({ payload, alt, className }: { payload: string; alt: string; className?: string }) {
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    void QRCode.toString(payload, { type: "svg", margin: 2, errorCorrectionLevel: "M" }).then((svg) => {
      if (live) setSrc(`data:image/svg+xml;utf8,${encodeURIComponent(svg)}`);
    });
    return () => {
      live = false;
    };
  }, [payload]);
  return src ? <img className={className} src={src} alt={alt} width={240} height={240} /> : null;
}

/**
 * Shows a just-created API key's secret once and, for a Companion app key, the pairing QR (or why there is none).
 * Shared by the API keys list and the Set up phone section.
 */
export function CreatedApiKeyNotice({ created, onDone }: { created: CreatedApiKey; onDone: () => void }) {
  return (
    <div className="api-key-secret" role="status" aria-label="New API key secret">
      <p>
        Copy the secret for <strong>{created.name}</strong> now. It is shown only this once and can't be
        retrieved later.
      </p>
      <code>{created.secret}</code>
      {created.permissions.includes("captures:create") && (
        created.public_key_sha256 ? (
          <>
            <p>Scan this with the Companion app to pair the phone. It carries the secret, so don't share a screenshot.</p>
            <QrImage className="api-key-qr" payload={pairingPayload(created)} alt="Pairing QR code" />
          </>
        ) : (
          <p className="muted">
            No pairing QR: this Instance serves no certificate to pin (it is behind a proxy or running without
            TLS), so the Companion app can't pin one.
          </p>
        )
      )}
      <div className="cheque-register-actions">
        <button type="button" className="button-secondary" onClick={() => void navigator.clipboard?.writeText(created.secret)}>
          Copy
        </button>
        <button type="button" onClick={onDone}>Done</button>
      </div>
    </div>
  );
}
