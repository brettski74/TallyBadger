"""Snapshot format 2.3.0: Captures ride in the ``financial`` scope (#367, spec #114)."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import tarfile

import pytest
from fastapi.testclient import TestClient
from psycopg import connect
from psycopg.rows import dict_row

from tallybadger.backup.errors import SnapshotValidationError
from tallybadger.backup.snapshot import export_snapshot, import_snapshot
from test_capture_review_integration import (  # noqa: F401  (fixtures)
    PDF, REVIEWER, chart, clean_database, details, existing_entry, ledger, migrated_database,
    pending, phone, plans_of, reviewer, upload, user_client,
)

pytestmark = pytest.mark.integration


def _members(archive: bytes) -> dict[str, bytes]:
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(archive)), mode="r:") as tar:
        return {m.name: tar.extractfile(m).read() for m in tar if m.isfile()}


def _rows(archive: bytes, member: str) -> list[dict]:
    return json.loads(_members(archive)[member])["rows"]


def _export(db_url: str, export_type: str) -> bytes:
    with connect(db_url, row_factory=dict_row) as conn:
        return export_snapshot(conn, export_type)


def _import(db_url: str, archive: bytes, mode: str = "erase-reload"):
    with connect(db_url, row_factory=dict_row) as conn:
        return import_snapshot(conn, archive, restore_mode=mode)


def _captures(db_url: str) -> list[dict]:
    with connect(db_url, row_factory=dict_row) as conn:
        return conn.execute("SELECT * FROM captures ORDER BY id").fetchall()


def _pack(bodies: dict[str, bytes], meta: dict) -> bytes:
    """Write ``bodies`` in manifest order (digests recomputed), then metadata last."""
    meta["member_manifest"] = [
        {"path": p, "sha256": hashlib.sha256(b).hexdigest()} for p, b in bodies.items()
    ]
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, body in {**bodies, "metadata.json": json.dumps(meta).encode()}.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    return out.getvalue()


def _older(archive: bytes, *, drop: set[str], format_version: str) -> bytes:
    """An older-format archive: ``drop`` members removed and envelopes re-versioned."""
    members = _members(archive)
    meta = json.loads(members.pop("metadata.json"))
    meta["format_version"] = format_version
    bodies: dict[str, bytes] = {}
    for item in meta["member_manifest"]:
        path = item["path"]
        if path in drop:
            continue
        body = members[path]
        if path.endswith(".json"):
            envelope = json.loads(body)
            envelope["format_version"] = format_version
            body = json.dumps(envelope).encode()
        bodies[path] = body
    return _pack(bodies, meta)


@pytest.fixture
def seeded(client_with_api_key, reviewer: TestClient, chart, ledger) -> dict:
    """A pending, an auto-posted, a reviewer-posted, a merged and a discarded Capture."""
    c = phone(client_with_api_key)
    waiting = pending(c, chart, summary="Still waiting")
    auto = upload(c, details(chart, summary="Auto posted", amount="10.00")).json()
    posted = pending(c, chart, summary="Reviewer posted", amount="20.00")
    reviewer.patch(f"/captures/{posted['id']}", json={"party_id": chart["party"]})
    assert reviewer.post(f"/captures/{posted['id']}/post", json={"duplicates_seen": True}).status_code == 200
    merged = pending(c, chart, summary="Merged one", amount="30.00")
    entry_id = existing_entry(ledger, chart)
    assert reviewer.post(
        f"/captures/{merged['id']}/merge", json={"journal_entry_id": entry_id}).status_code == 200
    discarded = pending(c, chart, summary="Dropped", amount="40.00")
    assert reviewer.post(
        f"/captures/{discarded['id']}/discard", json={"reason": "paper copy"}).status_code == 200
    return {"client": c, "waiting": waiting, "auto": auto, "posted": posted, "merged": merged,
            "discarded": discarded}


@pytest.mark.parametrize("export_type", ["financial", "data", "complete"])
def test_captures_belong_to_the_financial_scope(integration_db_url: str, seeded, export_type: str) -> None:
    members = _members(_export(integration_db_url, export_type))
    assert "captures.json" in members
    config = _members(_export(integration_db_url, "configuration"))
    assert "captures.json" not in config
    assert json.loads(members["metadata.json"])["format_version"] == "2.4.0"


def test_only_a_pending_capture_carries_its_document(integration_db_url: str, seeded) -> None:
    archive = _export(integration_db_url, "financial")
    members = _members(archive)
    rows = {r["summary"]: r for r in _rows(archive, "captures.json")}
    assert len(rows) == 5 and all("document" not in r for r in rows.values())
    blobs = {n: b for n, b in members.items() if n.startswith("captures/")}
    assert blobs == {f"captures/{rows['Still waiting']['id']}.pdf": PDF}
    assert rows["Still waiting"]["status"] == "pending_review"


@pytest.mark.parametrize("export_type", ["financial", "data", "complete"])
def test_every_capture_round_trips_with_its_review_fields(
    integration_db_url: str, seeded, export_type: str,
) -> None:
    before = _captures(integration_db_url)
    by_summary = {r["summary"]: r for r in before}
    assert by_summary["Reviewer posted"]["reviewed_by"] == REVIEWER
    assert by_summary["Merged one"]["merged_entry_id"] is not None
    assert by_summary["Dropped"]["discard_reason"] == "paper copy"
    assert by_summary["Auto posted"]["journal_entry_id"] is not None
    assert by_summary["Auto posted"]["reviewed_by"] is None
    assert by_summary["Still waiting"]["review_reasons"], "the pending Capture keeps its stored reasons"
    archive = _export(integration_db_url, export_type)

    _import(integration_db_url, archive, "overwrite" if export_type == "financial" else "erase-reload")

    after = _captures(integration_db_url)
    assert after == before
    docs = {r["summary"]: r["document"] for r in after}
    assert bytes(docs["Still waiting"]) == PDF
    assert [s for s, d in docs.items() if d is not None] == ["Still waiting"]


def test_resending_a_client_id_after_a_restore_returns_the_stored_status(
    integration_db_url: str, seeded, chart,
) -> None:
    c: TestClient = seeded["client"]
    plans_before = len(plans_of(c))
    _import(integration_db_url, _export(integration_db_url, "data"))

    for key, status in (("waiting", "pending_review"), ("auto", "posted"), ("posted", "posted"),
                        ("merged", "posted"), ("discarded", "discarded")):
        original = seeded[key]
        r = upload(c, details(
            chart, client_id=original["client_id"], party_id=None, party_name="Acme Plumbing"))
        assert (r.status_code, r.json()["status"], r.json()["id"]) == (200, status, original["id"]), key
    assert len(plans_of(c)) == plans_before
    assert len(_captures(integration_db_url)) == 5


def test_new_captures_after_a_restore_get_fresh_ids(integration_db_url: str, seeded, chart) -> None:
    _import(integration_db_url, _export(integration_db_url, "data"))
    newest = max(r["id"] for r in _captures(integration_db_url))
    created = upload(seeded["client"], details(chart, summary="After restore", amount="5.00"))
    assert created.status_code == 201 and created.json()["id"] > newest


def test_an_archive_from_before_captures_still_imports(integration_db_url: str, seeded) -> None:
    archive = _export(integration_db_url, "data")
    pending_id = next(r["id"] for r in _rows(archive, "captures.json") if r["status"] == "pending_review")
    old = _older(archive, drop={"captures.json", f"captures/{pending_id}.pdf", "loans.json", "loan_changes.json", "loan_reconciliations.json", "loan_warning_acknowledgements.json"}, format_version="2.2.0")

    result = _import(integration_db_url, old)

    assert result.format_deprecation_warning is not None
    assert _captures(integration_db_url) == []


def test_a_capture_pointing_at_a_missing_entry_is_refused(integration_db_url: str, seeded) -> None:
    archive = _export(integration_db_url, "data")
    members = _members(archive)
    meta = json.loads(members.pop("metadata.json"))
    envelope = json.loads(members["captures.json"])
    next(r for r in envelope["rows"] if r["status"] == "posted")["journal_entry_id"] = 99999
    members["captures.json"] = json.dumps(envelope).encode()
    bodies = {i["path"]: members[i["path"]] for i in meta["member_manifest"]}

    with pytest.raises(SnapshotValidationError, match="journal_entry_id=99999"):
        _import(integration_db_url, _pack(bodies, meta))
