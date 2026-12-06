"""Helpers shared by routes that return files to download."""

from __future__ import annotations

from urllib.parse import quote


def attachment_content_disposition(filename: str) -> str:
    """A ``Content-Disposition: attachment`` value naming ``filename`` (ASCII-escaped plus RFC 5987 UTF-8)."""
    escaped = filename.replace("\\", "\\\\").replace('"', '\\"')
    utf8 = quote(filename, safe="")
    return f'attachment; filename="{escaped}"; filename*=UTF-8\'\'{utf8}'
