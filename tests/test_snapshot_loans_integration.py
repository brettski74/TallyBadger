"""Snapshot format 2.4.0: Loans, their changes and reconciliations ride in the ``financial`` scope (#380)."""

from __future__ import annotations

import json

import pytest
from psycopg import connect
from psycopg.rows import dict_row

from tallybadger.backup.errors import SnapshotValidationError
from test_loans_integration import (  # noqa: F401  (fixtures)
    api, chart, clean_database, ledger, loan_body, migrated_database, post_entry,
)
from test_snapshot_captures_integration import _export, _import, _members, _older, _pack, _rows

pytestmark = pytest.mark.integration

LOAN_TABLES = ("loans", "loan_changes", "loan_reconciliations", "loan_warning_acknowledgements")


def _table(db_url: str, table: str) -> list[dict]:
    with connect(db_url, row_factory=dict_row) as conn:
        return conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()


def _state(db_url: str) -> dict[str, list[dict]]:
    return {t: _table(db_url, t) for t in LOAN_TABLES}


@pytest.fixture
def seeded(api, chart, ledger) -> dict:
    """A new-advance Loan, and an existing-balance Loan whose opening reconciliation posted an adjustment."""
    post_entry(ledger, "2026-01-15", chart["trust"], "100000.00", chart["mortgage"])
    elm = api.post("/loans", json=loan_body(chart, advance_date="2026-01-15", original_principal="100000.00"))
    assert elm.status_code == 201, elm.text
    oak = api.post("/loans", json=loan_body(
        chart, name="Oak Ave mortgage", liability_account_id=chart["mortgage2"], start_date="2025-06-01",
        maturity_date="2028-06-01", first_payment_date="2025-06-15", opening_balance="80000.00",
        payment_frequency="semi_monthly", second_payment_day=30, interest_adjustment_date=None,
        adjustment_account_id=chart["equity"], payment="420.00", odd_days_method="compound",
    ))
    assert oak.status_code == 201, oak.text
    assert oak.json()["reconciliations"][0]["adjustment_entry_id"] is not None
    return {"elm": elm.json(), "oak": oak.json()}


@pytest.mark.parametrize("export_type", ["financial", "data", "complete"])
def test_loans_belong_to_the_financial_scope(integration_db_url: str, seeded, export_type: str) -> None:
    members = _members(_export(integration_db_url, export_type))
    assert {f"{t}.json" for t in LOAN_TABLES} <= set(members)
    assert json.loads(members["metadata.json"])["format_version"] == "2.4.0"
    config = _members(_export(integration_db_url, "configuration"))
    assert not {f"{t}.json" for t in LOAN_TABLES} & set(config)


@pytest.mark.parametrize("export_type", ["financial", "data", "complete"])
def test_loans_changes_and_reconciliations_round_trip(
    integration_db_url: str, api, seeded, export_type: str,
) -> None:
    before = _state(integration_db_url)
    assert [len(before[t]) for t in LOAN_TABLES] == [2, 2, 2, 0]
    archive = _export(integration_db_url, export_type)

    _import(integration_db_url, archive, "overwrite" if export_type == "financial" else "erase-reload")

    assert _state(integration_db_url) == before
    assert api.get(f"/loans/{seeded['oak']['id']}").json() == seeded["oak"]


def test_new_loans_after_a_restore_get_fresh_ids(integration_db_url: str, api, chart, seeded) -> None:
    _import(integration_db_url, _export(integration_db_url, "data"))
    created = api.post("/loans", json=loan_body(
        chart, name="Later", start_date="2031-01-15", maturity_date="2036-01-15",
        first_payment_date="2031-02-15", adjustment_account_id=chart["equity"],
    ))
    assert created.status_code == 201, created.text
    assert created.json()["id"] > seeded["oak"]["id"]
    assert created.json()["changes"][0]["id"] > 2 and created.json()["reconciliations"][0]["id"] > 2


def _without_loan_entry_columns(archive: bytes) -> bytes:
    """An archive whose journal entries predate ``loan_id`` and ``loan_entry_kind`` (#381)."""
    members = _members(archive)
    meta = json.loads(members.pop("metadata.json"))
    envelope = json.loads(members["journal_entries.json"])
    for row in envelope["rows"]:
        row.pop("loan_id", None)
        row.pop("loan_entry_kind", None)
    members["journal_entries.json"] = json.dumps(envelope).encode()
    return _pack({i["path"]: members[i["path"]] for i in meta["member_manifest"]}, meta)


def test_loan_rows_without_an_odd_days_method_import_as_simple(integration_db_url: str, api, seeded) -> None:
    # A 2.4.0 archive exported before migration 045 added the column.
    archive = _export(integration_db_url, "data")
    members = _members(archive)
    meta = json.loads(members.pop("metadata.json"))
    envelope = json.loads(members["loans.json"])
    for row in envelope["rows"]:
        row.pop("odd_days_method")
    members["loans.json"] = json.dumps(envelope).encode()

    _import(integration_db_url, _pack({i["path"]: members[i["path"]] for i in meta["member_manifest"]}, meta))

    assert {r["name"]: r["odd_days_method"] for r in _table(integration_db_url, "loans")} == {
        "Elm St mortgage": "simple", "Oak Ave mortgage": "simple",
    }


def test_an_archive_from_before_loans_still_imports(integration_db_url: str, seeded) -> None:
    archive = _export(integration_db_url, "data")
    old = _without_loan_entry_columns(
        _older(archive, drop={f"{t}.json" for t in LOAN_TABLES}, format_version="2.3.0"),
    )

    result = _import(integration_db_url, old)

    assert result.format_deprecation_warning is not None
    assert _state(integration_db_url) == {t: [] for t in LOAN_TABLES}


def test_a_reconciliation_pointing_at_a_missing_entry_is_refused(integration_db_url: str, seeded) -> None:
    archive = _export(integration_db_url, "data")
    members = _members(archive)
    meta = json.loads(members.pop("metadata.json"))
    envelope = json.loads(members["loan_reconciliations.json"])
    next(r for r in envelope["rows"] if r["adjustment_entry_id"])["adjustment_entry_id"] = 99999
    members["loan_reconciliations.json"] = json.dumps(envelope).encode()
    bodies = {i["path"]: members[i["path"]] for i in meta["member_manifest"]}

    with pytest.raises(SnapshotValidationError, match="adjustment_entry_id=99999"):
        _import(integration_db_url, _pack(bodies, meta))


def test_a_loan_pointing_at_a_missing_account_is_refused(integration_db_url: str, seeded) -> None:
    archive = _export(integration_db_url, "financial")
    members = _members(archive)
    meta = json.loads(members.pop("metadata.json"))
    envelope = json.loads(members["loans.json"])
    envelope["rows"][0]["liability_account_id"] = 99999
    members["loans.json"] = json.dumps(envelope).encode()
    bodies = {i["path"]: members[i["path"]] for i in meta["member_manifest"]}

    with pytest.raises(SnapshotValidationError, match="liability_account_id=99999"):
        _import(integration_db_url, _pack(bodies, meta), "overwrite")


def test_loan_rows_keep_their_dates_and_amounts_as_text(integration_db_url: str, seeded) -> None:
    rows = {r["name"]: r for r in _rows(_export(integration_db_url, "financial"), "loans.json")}
    oak = rows["Oak Ave mortgage"]
    assert (oak["maturity_date"], oak["second_payment_day"], oak["payment_frequency"]) == (
        "2028-06-01", 30, "semi_monthly",
    )


# --- Loan-owned journal entries (#381) -------------------------------------------------------


def _owned(db_url: str) -> list[tuple]:
    with connect(db_url) as conn:
        return conn.execute(
            "SELECT id, entry_date, loan_id, loan_entry_kind FROM journal_entries WHERE loan_id IS NOT NULL ORDER BY id"
        ).fetchall()


@pytest.fixture
def charged(api, chart, seeded) -> None:
    """``seeded`` plus a payment on the Elm St Loan, which posts its first Interest charge."""
    r = api.post("/journal-entries", json={
        "entry_date": "2026-02-15", "summary": "Mortgage payment",
        "lines": [
            {"account_id": chart["mortgage"], "amount": "639.81"},
            {"account_id": chart["bank"], "amount": "-639.81"},
        ],
    })
    assert r.status_code == 201, r.text


@pytest.mark.parametrize("export_type", ["financial", "data", "complete"])
def test_loan_owned_entry_columns_round_trip(integration_db_url: str, charged, seeded, export_type: str) -> None:
    before = _owned(integration_db_url)
    kinds = sorted(kind for *_, kind in before)
    assert kinds == ["interest_charge", "reconciliation_adjustment"]
    archive = _export(integration_db_url, export_type)

    _import(integration_db_url, archive, "overwrite" if export_type == "financial" else "erase-reload")

    assert _owned(integration_db_url) == before


def test_an_entry_owned_by_a_missing_loan_is_refused(integration_db_url: str, charged) -> None:
    archive = _export(integration_db_url, "data")
    members = _members(archive)
    meta = json.loads(members.pop("metadata.json"))
    envelope = json.loads(members["journal_entries.json"])
    next(r for r in envelope["rows"] if r["loan_id"])["loan_id"] = 99999
    members["journal_entries.json"] = json.dumps(envelope).encode()
    bodies = {i["path"]: members[i["path"]] for i in meta["member_manifest"]}

    with pytest.raises(SnapshotValidationError, match="loan_id=99999"):
        _import(integration_db_url, _pack(bodies, meta))


# --- Loan warning acknowledgements (#386) ----------------------------------------------------


@pytest.fixture
def acknowledged(api, seeded) -> dict:
    """``seeded`` with Oak Ave's first live warning acknowledged (it has had no payments)."""
    oak = seeded["oak"]
    key = oak["warnings"][0]["key"]
    r = api.post(f"/loans/{oak['id']}/warnings/{key}/acknowledge")
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("export_type", ["financial", "data", "complete"])
def test_warning_acknowledgements_round_trip(
    integration_db_url: str, api, acknowledged, export_type: str,
) -> None:
    before = _table(integration_db_url, "loan_warning_acknowledgements")
    assert len(before) == 1
    archive = _export(integration_db_url, export_type)
    assert "loan_warning_acknowledgements.json" in _members(archive)

    _import(integration_db_url, archive, "overwrite" if export_type == "financial" else "erase-reload")

    assert _table(integration_db_url, "loan_warning_acknowledgements") == before
    after = api.get(f"/loans/{acknowledged['id']}").json()
    assert after["warnings"][0]["acknowledged"] is True
    assert after["warning_count"] == acknowledged["warning_count"]


def test_an_acknowledgement_of_a_missing_loan_is_refused(integration_db_url: str, acknowledged) -> None:
    archive = _export(integration_db_url, "data")
    members = _members(archive)
    meta = json.loads(members.pop("metadata.json"))
    envelope = json.loads(members["loan_warning_acknowledgements.json"])
    envelope["rows"][0]["loan_id"] = 99999
    members["loan_warning_acknowledgements.json"] = json.dumps(envelope).encode()
    bodies = {i["path"]: members[i["path"]] for i in meta["member_manifest"]}

    with pytest.raises(SnapshotValidationError, match="loan_id=99999"):
        _import(integration_db_url, _pack(bodies, meta))
