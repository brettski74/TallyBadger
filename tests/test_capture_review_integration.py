"""Capture review API (#366): list, edit, post, merge and discard Captures waiting in Capture review."""

from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from tallybadger.auth.permissions import ALL_PERMISSIONS
from tallybadger.auth.service import AuthService, SignedInUser
from tallybadger.ledger.models import AccountUpdate, JournalEntryWrite, JournalLineIn
from test_captures_integration import (  # noqa: F401  (fixtures)
    PDF, chart, clean_database, details, ledger, migrated_database, phone, plans_of, upload,
)
from conftest import KEY_TESTER

pytestmark = pytest.mark.integration

REVIEWER = "reviewer"
REVIEWER_PERMS = [
    "captures:read", "captures:review", "accrual-plans:create", "attachments:create",
    "accounts:read", "parties:read", "journal-entries:read", "accrual-plans:read",
    "obligations:read", "attachments:read",
]


@pytest.fixture
def user_client(api_key_auth: AuthService, new_client):
    """``user_client(username, permissions, key_name)``: a client for a new User whose Role and key grant ``permissions``."""

    def make(username: str, permissions: list[str], key_name: str = "desk key") -> TestClient:
        role = api_key_auth.create_role(f"Role of {username}", permissions)
        api_key_auth.create_user(username, "correct horse battery staple", role_id=role["id"])
        owner = SignedInUser(
            api_key_auth.get_user_id(username), username, False, permissions=frozenset(ALL_PERMISSIONS),
        )
        secret = api_key_auth.create_api_key(owner, key_name, permissions)["secret"]
        return new_client(headers={"Authorization": f"Bearer {secret}"})

    return make


@pytest.fixture
def reviewer(user_client) -> TestClient:
    return user_client(REVIEWER, REVIEWER_PERMS)


def pending(c: TestClient, chart, **overrides) -> dict:
    """A Capture left in review because its party is only a typed name."""
    body = details(chart, party_id=None, party_name="Acme Plumbing", **overrides)
    r = upload(c, body)
    assert r.status_code == 201 and r.json()["status"] == "pending_review", r.text
    return r.json()


def codes(capture: dict) -> list[str]:
    return [r["code"] for r in capture["review_reasons"]]


def existing_entry(ledger, chart) -> int:
    entry = ledger.create_entry(JournalEntryWrite(
        entry_date="2026-05-31", summary="Paid by card already",
        lines=[
            JournalLineIn(account_id=chart["expense"], amount=Decimal("125.50"), party_id=chart["party"]),
            JournalLineIn(account_id=chart["cash"], amount=Decimal("-125.50")),
        ],
    ))
    return entry.id


# --- list and read -------------------------------------------------------------------------


def test_list_filters_by_status_newest_first_with_the_pending_count(client_with_api_key, reviewer, chart) -> None:
    c = phone(client_with_api_key)
    first = pending(c, chart, summary="First")
    posted = upload(c, details(chart, summary="Posted one", amount="10.00")).json()
    second = pending(c, chart, summary="Second")

    everything = reviewer.get("/captures").json()
    assert [x["id"] for x in everything["captures"]] == [second["id"], posted["id"], first["id"]]
    assert everything["pending_count"] == 2

    only_pending = reviewer.get("/captures", params={"status": "pending_review"}).json()
    assert [x["id"] for x in only_pending["captures"]] == [second["id"], first["id"]]
    assert only_pending["pending_count"] == 2
    only_posted = reviewer.get("/captures", params={"status": "posted"}).json()
    assert [x["id"] for x in only_posted["captures"]] == [posted["id"]]
    assert only_posted["pending_count"] == 2
    assert reviewer.get("/captures", params={"status": "bogus"}).status_code == 422
    assert reviewer.get("/captures", params={"limit": 1}).json()["captures"][0]["id"] == second["id"]


def test_detail_shows_reasons_uploader_key_and_the_possible_duplicates(client_with_api_key, reviewer, chart) -> None:
    c = phone(client_with_api_key)
    prior = upload(c, details(chart, summary="Earlier bill")).json()
    capture = upload(c, details(chart, summary="Same again", bill_date="2026-06-02")).json()
    assert codes(capture) == ["possible_duplicate"]

    r = reviewer.get(f"/captures/{capture['id']}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["uploaded_by"], body["uploaded_via"]) == (KEY_TESTER, "test key")
    assert codes(body) == ["possible_duplicate"] and body["has_document"] is True
    assert [m["journal_entry_id"] for m in body["duplicate_matches"]] == [prior["journal_entry_id"]]
    assert body["duplicate_matches"][0]["obligation_id"] is not None
    assert reviewer.get("/captures/99999").status_code == 404


def test_document_is_served_to_readers(client_with_api_key, reviewer, chart) -> None:
    capture = pending(phone(client_with_api_key), chart)
    r = reviewer.get(f"/captures/{capture['id']}/document")
    assert r.status_code == 200 and r.content == PDF
    assert r.headers["content-type"] == "application/pdf"
    assert reviewer.get("/captures/99999/document").status_code == 404


# --- edit ----------------------------------------------------------------------------------


def test_patch_recomputes_reasons_so_fixing_the_cause_clears_it(client_with_api_key, reviewer, chart, ledger) -> None:
    capture = pending(phone(client_with_api_key), chart, payment_kind="cash")
    assert set(codes(capture)) == {"unknown_party", "invalid_cash_account"}

    r = reviewer.patch(f"/captures/{capture['id']}", json={"party_id": chart["party"]})
    assert r.status_code == 200, r.text
    assert codes(r.json()) == ["invalid_cash_account"] and r.json()["party_id"] == chart["party"]
    r = reviewer.patch(
        f"/captures/{capture['id']}", json={"cash_account_id": chart["cash"], "summary": " Fixed ", "amount": "99.00"},
    )
    assert r.json()["review_reasons"] == []
    assert (r.json()["summary"], r.json()["amount"], r.json()["status"]) == ("Fixed", "99.00", "pending_review")
    assert reviewer.get(f"/captures/{capture['id']}").json()["review_reasons"] == []

    # A new problem appears when an edit introduces it.
    ledger.update_account(chart["cash"], AccountUpdate(is_active=False))
    r = reviewer.patch(f"/captures/{capture['id']}", json={"due_date": "2026-07-01"})
    assert codes(r.json()) == ["inactive_account"] and r.json()["due_date"] == "2026-07-01"
    cleared = reviewer.patch(f"/captures/{capture['id']}", json={"due_date": None, "payment_kind": "unpaid"})
    assert cleared.json()["due_date"] is None and cleared.json()["review_reasons"] == []


def test_patch_rejects_bad_edits_and_changes_nothing(client_with_api_key, reviewer, chart) -> None:
    capture = pending(phone(client_with_api_key), chart)
    url = f"/captures/{capture['id']}"
    assert reviewer.patch(url, json={"amount": "0"}).status_code == 422
    assert reviewer.patch(url, json={"summary": "  "}).status_code == 422
    assert reviewer.patch(url, json={"amount": None}).status_code == 422
    assert reviewer.patch(url, json={"party_id": 99999}).status_code == 422
    assert reviewer.patch(url, json={"expense_account_id": 99999}).status_code == 422
    assert reviewer.patch(url, json={"cash_account_id": 99999}).status_code == 422
    assert reviewer.patch("/captures/99999", json={"summary": "x"}).status_code == 404
    after = reviewer.get(url).json()
    assert (after["amount"], after["summary"], after["party_id"]) == ("125.50", "Invoice May", None)


# --- post ----------------------------------------------------------------------------------


def test_post_from_review_creates_the_same_bill_attributed_to_the_reviewer(client_with_api_key, reviewer, chart) -> None:
    c = phone(client_with_api_key)
    capture = pending(c, chart)
    reviewer.patch(f"/captures/{capture['id']}", json={"party_id": chart["party"]})

    r = reviewer.post(f"/captures/{capture['id']}/post")
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["status"] == "posted" and done["has_document"] is False and done["review_reasons"] == []
    assert (done["uploaded_by"], done["uploaded_via"]) == (KEY_TESTER, "test key")
    assert (done["reviewed_by"], done["reviewed_via"]) == (REVIEWER, "desk key")

    assert [p["name"] for p in plans_of(reviewer)] == ["20260530 Acme Plumbing Invoice May"]
    plan = plans_of(reviewer)[0]
    assert (plan["created_by"], plan["created_via"]) == (REVIEWER, "desk key")
    obligation = reviewer.get(f"/obligations/{chart['party']}").json()[0]
    assert (obligation["created_by"], obligation["due_date"], Decimal(obligation["open_amount"])) == (
        REVIEWER, "2026-06-15", Decimal("125.50"),
    )
    assert obligation["source_entry_id"] == done["journal_entry_id"]
    attachments = reviewer.get(f"/journal-entries/{done['journal_entry_id']}/attachments").json()
    assert [(a["original_filename"], a["summary"], a["external_reference"]) for a in attachments] == [
        ("20260530.acme-plumbing.invoice-may.pdf", "Invoice May", "INV-77"),
    ]


def test_post_from_review_settles_a_cash_bill(client_with_api_key, reviewer, chart) -> None:
    capture = pending(phone(client_with_api_key), chart, payment_kind="cash", cash_account_id=chart["cash"])
    reviewer.patch(f"/captures/{capture['id']}", json={"party_id": chart["party"]})
    done = reviewer.post(f"/captures/{capture['id']}/post").json()
    assert done["status"] == "posted" and done["settlement_entry_id"] is not None
    assert reviewer.get(f"/obligations/{chart['party']}").json() == []


def test_post_is_blocked_by_anything_still_wrong_and_posts_nothing(client_with_api_key, reviewer, chart) -> None:
    capture = pending(phone(client_with_api_key), chart, payment_kind="cash")
    r = reviewer.post(f"/captures/{capture['id']}/post", json={"duplicates_seen": True})
    assert r.status_code == 422, r.text
    assert "unknown_party" in r.json()["detail"] and "invalid_cash_account" in r.json()["detail"]
    assert plans_of(reviewer) == []
    still = reviewer.get(f"/captures/{capture['id']}").json()
    assert still["status"] == "pending_review" and still["has_document"] is True


def test_post_re_runs_validation_against_the_books_as_they_are_now(client_with_api_key, reviewer, chart, ledger) -> None:
    capture = pending(phone(client_with_api_key), chart)
    reviewer.patch(f"/captures/{capture['id']}", json={"party_id": chart["party"]})
    ledger.update_account(chart["expense"], AccountUpdate(is_active=False))
    r = reviewer.post(f"/captures/{capture['id']}/post")
    assert r.status_code == 422 and "inactive_account" in r.json()["detail"]
    assert codes(reviewer.get(f"/captures/{capture['id']}").json()) == ["inactive_account"]


def test_a_possible_duplicate_blocks_until_the_reviewer_has_seen_it(client_with_api_key, reviewer, chart) -> None:
    c = phone(client_with_api_key)
    upload(c, details(chart, summary="Earlier bill"))
    capture = upload(c, details(chart, summary="Same again", bill_date="2026-06-02")).json()
    assert codes(capture) == ["possible_duplicate"]

    blocked = reviewer.post(f"/captures/{capture['id']}/post")
    assert blocked.status_code == 422 and "possible_duplicate" in blocked.json()["detail"]
    assert len(plans_of(reviewer)) == 1
    allowed = reviewer.post(f"/captures/{capture['id']}/post", json={"duplicates_seen": True})
    assert allowed.status_code == 200 and allowed.json()["status"] == "posted"
    assert len(plans_of(reviewer)) == 2


def test_the_reviewers_own_permissions_decide_whether_they_can_post(client_with_api_key, user_client, chart) -> None:
    capture = pending(phone(client_with_api_key), chart)
    weak = user_client("weakreviewer", ["captures:read", "captures:review", "parties:read"])
    weak.patch(f"/captures/{capture['id']}", json={"party_id": chart["party"]})
    r = weak.post(f"/captures/{capture['id']}/post")
    assert r.status_code == 422 and "not_permitted" in r.json()["detail"]
    assert "the reviewer lacks accrual-plans:create" in r.json()["detail"]
    assert "API key" not in r.json()["detail"]
    reasons = weak.patch(f"/captures/{capture['id']}", json={"summary": "x"}).json()["review_reasons"]
    assert "the reviewer lacks" in reasons[0]["message"]
    assert weak.get(f"/captures/{capture['id']}").json()["status"] == "pending_review"


def test_a_capture_held_for_the_uploaders_role_posts_once_a_capable_reviewer_does_it(
    client_with_api_key, reviewer, chart,
) -> None:
    c = client_with_api_key(["captures:create", "accounts:read", "parties:read"], ["captures:create"])
    capture = upload(c, details(chart)).json()
    assert codes(capture) == ["not_permitted"]
    done = reviewer.post(f"/captures/{capture['id']}/post")
    assert done.status_code == 200 and done.json()["status"] == "posted"


def test_a_double_post_cannot_create_two_bills(client_with_api_key, reviewer, chart) -> None:
    capture = pending(phone(client_with_api_key), chart)
    reviewer.patch(f"/captures/{capture['id']}", json={"party_id": chart["party"]})
    assert reviewer.post(f"/captures/{capture['id']}/post").status_code == 200
    assert reviewer.post(f"/captures/{capture['id']}/post").status_code == 409
    assert len(plans_of(reviewer)) == 1


# --- merge ---------------------------------------------------------------------------------


def test_merge_attaches_the_document_and_leaves_the_entry_lines_alone(client_with_api_key, reviewer, chart, ledger) -> None:
    capture = pending(phone(client_with_api_key), chart)
    entry_id = existing_entry(ledger, chart)
    before = reviewer.get(f"/journal-entries/{entry_id}").json()

    r = reviewer.post(f"/captures/{capture['id']}/merge", json={"journal_entry_id": entry_id})
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["merged_entry_id"] == entry_id and done["has_document"] is False
    assert done["status"] == "posted" and done["journal_entry_id"] is None
    assert (done["reviewed_by"], done["reviewed_via"]) == (REVIEWER, "desk key")

    attachments = reviewer.get(f"/journal-entries/{entry_id}/attachments").json()
    assert [(a["original_filename"], a["mime_type"], a["summary"], a["external_reference"]) for a in attachments] == [
        ("20260530.acme-plumbing.invoice-may.pdf", "application/pdf", "Invoice May", "INV-77"),
    ]
    dl = reviewer.get(f"/journal-entries/{entry_id}/attachments/{attachments[0]['id']}")
    assert dl.content == PDF
    after = reviewer.get(f"/journal-entries/{entry_id}").json()
    assert after["lines"] == before["lines"] and after["summary"] == before["summary"]
    assert plans_of(reviewer) == []


def test_merge_into_a_missing_entry_is_refused_and_the_capture_stays_pending(client_with_api_key, reviewer, chart) -> None:
    capture = pending(phone(client_with_api_key), chart)
    r = reviewer.post(f"/captures/{capture['id']}/merge", json={"journal_entry_id": 99999})
    assert r.status_code == 404 and "99999" in r.json()["detail"]
    assert reviewer.get(f"/captures/{capture['id']}").json()["status"] == "pending_review"
    assert reviewer.post(f"/captures/{capture['id']}/merge", json={}).status_code == 422


# --- discard -------------------------------------------------------------------------------


def test_discard_stores_the_reason_and_drops_the_document(client_with_api_key, reviewer, chart) -> None:
    c = phone(client_with_api_key)
    capture = pending(c, chart)
    r = reviewer.post(f"/captures/{capture['id']}/discard", json={"reason": " duplicate of paper copy "})
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["discard_reason"], r.json()["has_document"]) == (
        "discarded", "duplicate of paper copy", False,
    )
    assert (r.json()["reviewed_by"], r.json()["reviewed_via"]) == (REVIEWER, "desk key")
    assert reviewer.get(f"/captures/{capture['id']}/document").status_code == 404
    status = c.get("/captures/status", params={"client_ids": capture["client_id"]}).json()
    assert [s["status"] for s in status] == ["discarded"]
    bare = pending(c, chart, summary="Another")
    assert reviewer.post(f"/captures/{bare['id']}/discard").json()["discard_reason"] is None


def test_posted_and_merged_captures_drop_their_document(client_with_api_key, reviewer, chart, ledger) -> None:
    c = phone(client_with_api_key)
    one, two = pending(c, chart), pending(c, chart, summary="Second")
    reviewer.patch(f"/captures/{one['id']}", json={"party_id": chart["party"]})
    reviewer.post(f"/captures/{one['id']}/post", json={"duplicates_seen": True})
    reviewer.post(f"/captures/{two['id']}/merge", json={"journal_entry_id": existing_entry(ledger, chart)})
    for capture in (one, two):
        assert reviewer.get(f"/captures/{capture['id']}/document").status_code == 404
        assert reviewer.get(f"/captures/{capture['id']}").json()["has_document"] is False
    assert reviewer.get("/captures").json()["pending_count"] == 0


# --- state rules ---------------------------------------------------------------------------


def test_nothing_but_a_pending_capture_can_be_edited_posted_merged_or_discarded(
    client_with_api_key, reviewer, chart, ledger,
) -> None:
    c = phone(client_with_api_key)
    posted = upload(c, details(chart)).json()
    discarded = pending(c, chart, summary="To drop")
    reviewer.post(f"/captures/{discarded['id']}/discard")
    entry_id = existing_entry(ledger, chart)
    for capture in (posted, discarded):
        base = f"/captures/{capture['id']}"
        assert reviewer.patch(base, json={"summary": "new"}).status_code == 409
        assert reviewer.post(f"{base}/post").status_code == 409
        assert reviewer.post(f"{base}/merge", json={"journal_entry_id": entry_id}).status_code == 409
        assert reviewer.post(f"{base}/discard").status_code == 409
    assert reviewer.get(f"/journal-entries/{entry_id}/attachments").json() == []
    assert reviewer.get(f"/captures/{discarded['id']}").json()["status"] == "discarded"


# --- permissions ---------------------------------------------------------------------------


def test_every_route_checks_its_permission_including_a_read_only_viewer(
    client_with_api_key, user_client, reviewer, chart, ledger,
) -> None:
    phone_client = phone(client_with_api_key)
    capture = pending(phone_client, chart)
    base = f"/captures/{capture['id']}"
    viewer = user_client("viewer", ["captures:read", "journal-entries:read"], "viewer key")
    assert viewer.get("/captures").status_code == 200
    assert viewer.get(base).status_code == 200
    assert viewer.get(f"{base}/document").status_code == 200
    for r in [
        viewer.patch(base, json={"summary": "x"}),
        viewer.post(f"{base}/post"),
        viewer.post(f"{base}/discard"),
    ]:
        assert r.status_code == 403 and r.json()["detail"] == "Missing permission captures:review.", r.text
    r = viewer.post(f"{base}/merge", json={"journal_entry_id": 1})
    assert r.status_code == 403 and "captures:review" in r.json()["detail"], r.text

    nobody = user_client("nobody", ["accounts:read"], "nobody key")
    for r in (nobody.get("/captures"), nobody.get(base), nobody.get(f"{base}/document")):
        assert r.status_code == 403 and r.json()["detail"] == "Missing permission captures:read."

    reviewer_only = user_client("reviewonly", ["captures:review"], "review key")
    for r in (reviewer_only.get("/captures"), reviewer_only.get(base)):
        assert r.status_code == 403 and r.json()["detail"] == "Missing permission captures:read."
    # The phone's key can neither list nor review.
    assert phone_client.get("/captures").status_code == 403
    assert phone_client.post(f"{base}/discard").status_code == 403
    assert reviewer.get(base).json()["status"] == "pending_review"


def test_merge_needs_only_captures_review(client_with_api_key, user_client, chart, ledger) -> None:
    capture = pending(phone(client_with_api_key), chart)
    merger = user_client("mergeonly", ["captures:review", "captures:read"], "merge key")
    r = merger.post(
        f"/captures/{capture['id']}/merge", json={"journal_entry_id": existing_entry(ledger, chart)},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "posted"
