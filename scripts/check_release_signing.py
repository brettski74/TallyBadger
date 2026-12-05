#!/usr/bin/env python3
"""Fail a Release or PR image build when the Capture app signing secrets are missing (never ship a debug-signed APK)."""

import os
import sys

SECRETS = (
    "CAPTURE_APP_KEYSTORE_BASE64",
    "CAPTURE_APP_KEYSTORE_PASSWORD",
    "CAPTURE_APP_KEY_ALIAS",
    "CAPTURE_APP_KEY_PASSWORD",
)


def main() -> int:
    missing = [name for name in SECRETS if not os.environ.get(name, "").strip()]
    if not missing:
        return 0
    print(
        "Capture app signing secrets are missing or empty: " + ", ".join(missing) + ". "
        "Release and PR images must sign the app with the owner's keystore, because a debug-signed app cannot "
        "upgrade an installed one. Set them under Settings > Secrets and variables > Actions (see README).",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
