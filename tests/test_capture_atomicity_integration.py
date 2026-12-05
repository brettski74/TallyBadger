"""A Capture's resolution is one transaction (#114): the Bill, its settlement and the Capture update land together or not at all."""

from __future__ import annotations

import pytest
from psycopg import connect

from tallybadger.captures.service import CaptureService
from tallybadger.ledger.service import LedgerService
from test_capture_review_integration import (  # noqa: F401  (fixtures)
    chart, clean_database, codes, details, existing_entry, ledger, migrated_database,
    pending, phone, plans_of, reviewer, upload, user_client,
)

pytestmark = pytest.mark.integration

EMPTY = {"captures": 0, "journal_entries": 0, "accrual_plans": 0, "accrual_obligations": 0, "attachments": 0}


def counts(url: str) -> dict[str, int]:
    with connect(url) as conn:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in EMPTY}


def break_settlement(monkeypatch) -> None:
    def boom(self, payload):
        raise RuntimeError("settlement exploded")

    monkeypatch.setattr(LedgerService, "record_settlement", boom)


def break_final_update(monkeypatch) -> None:
    def boom(self, *args, **kwargs):
        raise RuntimeError("final update exploded")

    monkeypatch.setattr(CaptureService, "_finish", boom)


def test_a_failed_cash_settlement_on_upload_leaves_no_bill_and_a_clean_pending_capture(
    client_with_api_key, chart, integration_db_url, monkeypatch,
) -> None:
    break_settlement(monkeypatch)
    c = phone(client_with_api_key)
    r = upload(c, details(chart, payment_kind="cash", cash_account_id=chart["cash"]))
    assert r.status_code == 201, r.text
    capture = r.json()
    assert capture["status"] == "pending_review" and codes(capture) == ["post_failed"]
    assert capture["accrual_plan_id"] is None and capture["journal_entry_id"] is None
    assert capture["has_document"] is True
    assert counts(integration_db_url) == {**EMPTY, "captures": 1}


def test_a_failed_settlement_can_be_posted_later_without_a_second_bill(
    client_with_api_key, reviewer, chart, monkeypatch,
) -> None:
    with monkeypatch.context() as m:
        break_settlement(m)
        c = phone(client_with_api_key)
        capture = upload(c, details(chart, payment_kind="cash", cash_account_id=chart["cash"])).json()
    done = reviewer.post(f"/captures/{capture['id']}/post")
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "posted" and done.json()["settlement_entry_id"] is not None
    assert len(plans_of(reviewer)) == 1


def test_a_crash_on_the_final_update_of_an_upload_leaves_nothing_and_the_retry_posts_once(
    client_with_api_key, chart, integration_db_url, monkeypatch,
) -> None:
    body = details(chart)
    c = phone(client_with_api_key)
    with monkeypatch.context() as m:
        break_final_update(m)
        with pytest.raises(RuntimeError, match="final update exploded"):
            upload(c, body)
    assert counts(integration_db_url) == EMPTY
    retry = upload(c, body)
    assert retry.status_code == 201 and retry.json()["status"] == "posted"
    assert len(plans_of(c)) == 1


def test_an_upload_is_not_visible_to_reviewers_while_it_is_posting(
    client_with_api_key, chart, integration_db_url, monkeypatch,
) -> None:
    seen: list[int] = []
    real = LedgerService.create_accrual_plan_from_document

    def spying(self, *args, **kwargs):
        with connect(integration_db_url) as other:
            seen.append(other.execute("SELECT COUNT(*) FROM captures").fetchone()[0])
        return real(self, *args, **kwargs)

    monkeypatch.setattr(LedgerService, "create_accrual_plan_from_document", spying)
    c = phone(client_with_api_key)
    assert upload(c, details(chart)).json()["status"] == "posted"
    assert seen == [0]


def test_a_failed_settlement_on_reviewer_post_rolls_the_bill_back(
    client_with_api_key, reviewer, chart, integration_db_url, monkeypatch,
) -> None:
    capture = pending(phone(client_with_api_key), chart, payment_kind="cash", cash_account_id=chart["cash"])
    reviewer.patch(f"/captures/{capture['id']}", json={"party_id": chart["party"]})
    before = counts(integration_db_url)
    break_settlement(monkeypatch)
    r = reviewer.post(f"/captures/{capture['id']}/post")
    assert r.status_code == 422 and "settlement exploded" in r.json()["detail"]
    assert counts(integration_db_url) == before
    again = reviewer.get(f"/captures/{capture['id']}").json()
    assert again["status"] == "pending_review" and codes(again) == ["post_failed"]
    assert again["journal_entry_id"] is None and again["has_document"] is True


def test_a_crash_on_the_final_update_of_a_reviewer_post_leaves_no_bill(
    client_with_api_key, reviewer, chart, integration_db_url, monkeypatch,
) -> None:
    capture = pending(phone(client_with_api_key), chart)
    reviewer.patch(f"/captures/{capture['id']}", json={"party_id": chart["party"]})
    before = counts(integration_db_url)
    break_final_update(monkeypatch)
    with pytest.raises(RuntimeError):
        reviewer.post(f"/captures/{capture['id']}/post")
    assert counts(integration_db_url) == before


def test_a_crash_on_the_final_update_of_a_merge_leaves_no_attachment(
    client_with_api_key, reviewer, chart, ledger, integration_db_url, monkeypatch,
) -> None:
    entry_id = existing_entry(ledger, chart)
    capture = pending(phone(client_with_api_key), chart)
    before = counts(integration_db_url)
    break_final_update(monkeypatch)
    with pytest.raises(RuntimeError):
        reviewer.post(f"/captures/{capture['id']}/merge", json={"journal_entry_id": entry_id})
    assert counts(integration_db_url) == before
    assert reviewer.get(f"/captures/{capture['id']}").json()["status"] == "pending_review"
