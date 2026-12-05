# Companion app

The **Companion app** is an Android app that photographs a **Bill** away from home and holds the **Capture** until it can reach your **Instance**. This page explains how it behaves and what to do when it doesn't. Setting up a phone, syncing and updating are in the [README](../README.md#companion-app-photograph-bills-from-a-phone); the design is in [ARCH.md](../ARCH.md) and [ADR-0006](adr/0006-phone-captures-are-staged.md).

## How it fits together

- **Install:** the Instance serves the app it was released with, without sign-in (the phone has no key before pairing and the APK holds no secrets): `GET /companion-app/apk` and `GET /companion-app/version` (`{"version_name", "version_code"}`; every image bundles the app built from its own source, so 404 only when running from source).
- **Pairing:** the pairing QR holds `{v: 2, url, key, sha256}`: the Instance URL, an API key secret and the SHA-256 of the certificate's public key. The app keeps the secret in Android's secure key storage and accepts only a certificate with that public key, whether or not any CA signed it.
- **Upload:** each Capture is sent with `POST /captures`, identified by an ID the phone made up, so a retry never makes a second Bill. The Instance either posts the Bill (the same result as scan-a-bill, attributed to the key's User and key name) or holds the Capture in **Capture review** with its reasons.
- **Sync schedule:** about hourly, on app start and after saving a Capture, only on an unmetered network. **Sync now** tries immediately.
- **Notifications:** uploads (and how many went to review) under **Sync results**. Under **Sync problems**: a changed certificate key, a revoked key or a missing Permission (at once); Captures waiting 2 days with no answer from the Instance; and Captures that need a retake or fixed details. Each problem is announced once and cleared when sync next reaches the Instance.

## Installing the app

- **Certificate warning in the phone's browser.** Expected on the first download when the Instance uses its self-signed certificate. Continue past it. Later updates (**Update app**) download through the pinned connection, so they show no warning. If you installed a certificate from a public or internal CA with `tbad install-cert`, there is no warning at all.
- **What the app accepts for an update.** Once paired, the app downloads only from the paired Instance, through the pinned connection, and never falls back to the browser: if the certificate changed it tells you to pair again. Before pairing, scanning a download code shows the server's host and asks you to confirm. In both cases the app refuses the file unless it is this app (same package name), has a higher version code than the installed one, and is signed with the same key as the installed app.
- **"Install unknown apps" prompt.** The app isn't in an app store, so Android asks you to allow installs from the browser you downloaded with (and later from the Companion app itself, for **Update app**). Allow it for that app. You can switch it off again afterwards in Android's app settings.
- **Google Play Protect.** It may offer to scan the app, or warn that it is from an unknown developer, because it is signed with the owner's own key and isn't in the Play Store. Choose to scan it or install anyway.
- **Developer verification.** Google has announced that in some regions Android will require apps installed outside a store to come from a verified developer. If your phone refuses the install with a message about developer verification, check Google's current rules for your region. There may be a setting for installing from unverified developers, but TallyBadger can't work around it.
- **Nothing to install.** **Set up phone** says the Instance has no bundled app when it runs from source (`make dev`). Run a TallyBadger image (a Release or a PR image) instead.

## Certificate changed

The app says **The Instance's certificate changed. Pair again by scanning a new pairing code.** and stops retrying in the background. The Instance now presents a certificate with a different public key than the one the phone paired with, which is also what an attacker on the network would look like.

Renewals that keep the key do not trigger this: Let's Encrypt with `--reuse-key`, or an internal CA re-issuing for the same key pair. Installing a certificate with a new key (`tbad install-cert <cert.pem> <key.pem>`) or replacing it with a new self-signed one (`tbad install-cert --self-signed`) does. To recover:

1. Check that `tbad status` shows the certificate you expect, so you don't pair with the wrong host.
2. Open **Captures**, press the phone button (**Set up phone**) at the top right, and press **Pair phone** with a new key name (key names are unique among your live keys), or create the key under **My API keys** with the **Phone (Companion app)** button.
3. In the app, tap **Scan pairing code (pair again)** and scan the new QR. Captures still waiting stay on the phone and upload once it is paired.
4. Revoke the old key under **My API keys** once the phone works.

If the key dialog shows no pairing QR, the Instance serves no certificate to pin (`TALLYBADGER_TLS=proxy` or `off`), so the Companion app can't pair with it.

## Key revoked or rejected

**The Instance no longer accepts this phone's key. Pair again with a new pairing code.** means the API key was revoked, expired, or its User was disabled (a 401). That is the expected result for a retired or lost phone, whose key you revoked. For a phone you still use, create a new key as above and scan its QR.

**The phone's key lacks a permission the app needs** means the key (or its User's Role) lacks one of `captures:create`, `accounts:read` and `parties:read`; create a new key with the phone preset.

## Uploads that don't happen

The app's main screen shows when it last reached the Instance and why the last attempt failed.

- **Could not reach the Instance. You may be not home yet.** The phone isn't on the LAN, the Instance is down, or its address changed. Background sync also waits for an unmetered network, so it doesn't run on mobile data (**Sync now** tries on any network). Check `tbad status` on the host and that the phone's browser can open `https://<host>:<port>/health`. If the Instance's address changed, pair again.
- **Nothing happens in the background.** Android defers work for apps it considers idle. Open the app (that triggers a sync), tap **Sync now**, and if it keeps being deferred, set the app's battery use to unrestricted in Android's settings.
- **Too large: retake with fewer pages.** The PDF couldn't be compressed under the Instance's attachment limit (`max_attachment_upload_bytes`, 5 MiB by default). Retake the Capture with fewer pages, or raise the limit under **Configuration**; the app learns the new limit at its next sync.
- **Refused by the Instance: fix the details.** The Instance rejected something, such as an expense account that no longer exists. Use **Edit** to correct it; the message says what was refused. A Capture can be edited and deleted until it uploads.
- **The Instance had a server error.** Try again later and check `tbad logs`.
- **Duplicates.** If the connection drops mid-upload, the phone sends the same Capture again and the Instance recognises it, so you never get two Bills. This also holds after restoring a Snapshot, because Captures keep their phone-made ID.

## Captures in review

A Capture shown as **In review** was stored but not posted, and the app lists the reasons. A User with `captures:review` sees it under **Captures** on the desktop (the tab's badge counts them) and chooses **Post**, **Merge into existing…** or **Discard**. A User with only `captures:read` can look but not act. Reasons you may meet:

| Reason | Meaning and usual fix |
|--------|----------------------|
| `unknown_party` | The party was typed on the phone and doesn't exist, or its id doesn't. Pick an existing party or create one from the typed name, then post. |
| `inactive_party`, `inactive_account` | The party, expense account or cash account was deactivated after the phone last synced. Choose an active one. |
| `invalid_cash_account` | Paid in cash with no cash account, or one that isn't a cash account. Choose the account the cash came from. |
| `possible_duplicate` | An entry or open payable for the same party has the same amount within 14 days of the bill date. Merge into the entry it duplicates, discard, or post it anyway after reviewing. |
| `not_permitted` | The key's User's Role can't create accrual plans and attachments. A User with the right Role must post it. |
| `post_failed` | Posting hit another error; its message is kept. Correct the details and post again. |

Editing a Capture recomputes its reasons. Each Capture can be acted on once: posted, merged and discarded Captures keep their record (who uploaded it, with which key, and who reviewed it) but drop their image. The phone shows the outcome in its history for 90 days.

## Updating the app

When the Instance offers a newer app than the one installed, the app shows **App update available** on its main screen. **Update app** downloads the Instance's current app through the pinned connection and hands it to Android's installer, which asks you to confirm. Nothing installs without your tap.

- **The Instance has no app to download (HTTP 404).** The Instance runs a development build, or an image built without the app.
- **This phone doesn't trust that server's certificate.** The address isn't the paired Instance's. Open the link in the browser instead, or pair first.
- **Install blocked, or "App not installed".** Either Android's **Install unknown apps** permission isn't granted to the Companion app (the app opens that settings screen for you), or the installed app and the new one are signed by different keys. Debug-signed and release-signed builds can't upgrade each other, and neither can builds from different keystores. Uninstall the old app and install the new one, then pair again. Uninstalling deletes Captures still waiting on the phone, so let them upload first.

## For maintainers

Release signing, the four `COMPANION_APP_*` secrets and local builds are in the README's [Companion app releases](../README.md#companion-app-releases-maintainers). The signing key must never change: phones can't upgrade across keys.
