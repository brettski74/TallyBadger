"""Loan warnings (#386): live on every Loan read, acknowledged by key, never blocking a journal write.

The Elm St mortgage: $100,000 at 6% compounded semi-annually from 2026-01-15, $639.81 a month on
the 15th from 2026-02-15, grace period 5 days.
"""

from __future__ import annotations

from datetime import date

import pytest
from psycopg import connect
from psycopg.rows import dict_row

from test_loan_interest_integration import pay
from test_loan_schedule_integration import elm_st, today  # noqa: F401  (fixture)
from test_loans_integration import (  # noqa: F401  (fixtures)
    api,
    chart,
    clean_database,
    ledger,
    loan_body,
    migrated_database,
)

pytestmark = pytest.mark.integration

MISSED_APRIL = "missed_payment:2026-04-15"


def get(api, loan_id: int) -> dict:
    r = api.get(f"/loans/{loan_id}")
    assert r.status_code == 200, r.text
    return r.json()


def register(api, **params) -> dict:
    r = api.get("/loans", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def acknowledge(api, loan_id: int, key: str, expect: int = 200):
    r = api.post(f"/loans/{loan_id}/warnings/{key}/acknowledge")
    assert r.status_code == expect, r.text
    return r.json()


def test_a_missed_payment_shows_on_the_loan_and_counts_on_its_row_and_the_badge(api, chart, today) -> None:
    loan = elm_st(api, chart)
    today(date(2026, 4, 25))

    detail = get(api, loan["id"])
    listed = register(api)

    assert [(w["key"], w["kind"], w["date"], w["acknowledged"]) for w in detail["warnings"]] == [
        (MISSED_APRIL, "missed_payment", "2026-04-15", False),
    ]
    assert "639.81" in detail["warnings"][0]["message"]
    assert detail["warning_count"] == 1
    assert listed["loans"][0]["warning_count"] == 1
    assert listed["loans_with_warnings"] == 1


def test_within_the_grace_period_nothing_is_missed_yet(api, chart, today) -> None:
    loan = elm_st(api, chart)
    today(date(2026, 4, 20))

    assert get(api, loan["id"])["warnings"] == []


def test_acknowledging_a_warning_persists_and_stops_it_counting(api, chart, today, integration_db_url) -> None:
    loan = elm_st(api, chart)
    today(date(2026, 4, 25))

    acknowledged = acknowledge(api, loan["id"], MISSED_APRIL)

    assert acknowledged["warning_count"] == 0
    reread = get(api, loan["id"])
    assert [(w["key"], w["acknowledged"]) for w in reread["warnings"]] == [(MISSED_APRIL, True)]
    assert reread["warnings"][0]["acknowledged_by"] and reread["warnings"][0]["acknowledged_at"]
    assert reread["warning_count"] == 0
    listed = register(api)
    assert listed["loans"][0]["warning_count"] == 0 and listed["loans_with_warnings"] == 0
    with connect(integration_db_url, row_factory=dict_row) as conn:
        row = conn.execute("SELECT * FROM loan_warning_acknowledgements").fetchone()
    assert (row["loan_id"], row["warning_kind"], row["warning_date"]) == (
        loan["id"], "missed_payment", date(2026, 4, 15),
    )
    assert row["created_by"] and row["created_at"] is not None


def test_acknowledging_twice_is_harmless(api, chart, today) -> None:
    loan = elm_st(api, chart)
    today(date(2026, 4, 25))
    acknowledge(api, loan["id"], MISSED_APRIL)

    assert acknowledge(api, loan["id"], MISSED_APRIL)["warning_count"] == 0


def test_only_a_live_warning_with_a_well_formed_key_can_be_acknowledged(api, chart, today) -> None:
    loan = elm_st(api, chart)
    today(date(2026, 4, 25))

    missing = acknowledge(api, loan["id"], "missed_payment:2026-03-15", expect=404)
    assert "Elm St mortgage" in missing["detail"] and "missed_payment:2026-03-15" in missing["detail"]
    assert "kind" in acknowledge(api, loan["id"], "late:2026-04-15", expect=422)["detail"]
    assert "date" in acknowledge(api, loan["id"], "missed_payment:April", expect=422)["detail"]
    acknowledge(api, 9999, MISSED_APRIL, expect=404)


def test_a_missed_payment_clears_itself_when_the_payment_is_posted(api, chart, today) -> None:
    loan = elm_st(api, chart)
    today(date(2026, 4, 25))
    assert get(api, loan["id"])["warning_count"] == 1

    pay(api, chart, "2026-04-17")

    assert get(api, loan["id"])["warnings"] == []


def test_warnings_never_block_a_journal_write(api, chart, today) -> None:
    loan = elm_st(api, chart)
    today(date(2026, 6, 1))
    assert get(api, loan["id"])["warning_count"] == 2  # April and May missed

    pay(api, chart, "2026-04-15", "100.00")  # short: still posts
    pay(api, chart, "2026-04-30", "5000.00")  # prepayment: still posts

    keys = [w["key"] for w in get(api, loan["id"])["warnings"]]
    assert keys == [
        "short_payment:2026-04-15", "payment_below_interest:2026-04-15", "prepayment:2026-04-30",
        "missed_payment:2026-05-15",
    ]


def test_the_badge_total_counts_every_loan_whatever_the_register_filter(api, chart, today) -> None:
    loan = elm_st(api, chart)
    today(date(2026, 4, 25))

    paid_out_only = register(api, status="paid_out")

    assert paid_out_only["loans"] == []
    assert paid_out_only["loans_with_warnings"] == 1
    assert register(api)["loans"][0]["id"] == loan["id"]


def test_a_matured_loan_with_a_balance_warns_until_it_has_a_renewal(
    api, chart, today, integration_db_url,
) -> None:
    short = api.post("/loans", json=loan_body(
        chart, maturity_date="2026-03-15", adjustment_account_id=chart["equity"],
    ))
    assert short.status_code == 201, short.text
    loan = short.json()
    pay(api, chart, "2026-02-15")
    pay(api, chart, "2026-03-15")
    today(date(2026, 3, 25))

    assert [w["key"] for w in get(api, loan["id"])["warnings"]] == ["matured_with_balance:2026-03-15"]

    renewal = api.post("/loans", json=loan_body(
        chart, name="Elm St renewal", start_date="2026-03-15", maturity_date="2031-03-15",
        first_payment_date="2026-04-15", opening_balance="99707.38", adjustment_account_id=chart["equity"],
    ))
    assert renewal.status_code == 201, renewal.text
    with connect(integration_db_url) as conn:  # Renew (#387) sets this; stand in for it here.
        conn.execute("UPDATE loans SET predecessor_loan_id = %s WHERE id = %s", (loan["id"], renewal.json()["id"]))

    assert get(api, loan["id"])["warnings"] == []


def test_a_posted_payment_below_its_periods_interest_charge_warns_and_its_acknowledgement_sticks(
    api, chart, today,
) -> None:
    r = api.post("/loans", json=loan_body(chart, payment="400.00", adjustment_account_id=chart["equity"]))
    assert r.status_code == 201, r.text
    loan = r.json()
    pay(api, chart, "2026-02-15", "400.00")
    pay(api, chart, "2026-03-15", "400.00")
    today(date(2026, 3, 20))

    below = {w["key"]: w for w in get(api, loan["id"])["warnings"] if w["kind"] == "payment_below_interest"}

    assert {"payment_below_interest:2026-02-15", "payment_below_interest:2026-03-15"} <= below.keys()
    assert "493.86" in below["payment_below_interest:2026-02-15"]["message"]
    acknowledge(api, loan["id"], "payment_below_interest:2026-02-15")
    pay(api, chart, "2026-04-15", "400.00")
    today(date(2026, 4, 20))
    after = {w["key"]: w["acknowledged"] for w in get(api, loan["id"])["warnings"]}
    assert after["payment_below_interest:2026-02-15"] is True
    assert after["payment_below_interest:2026-04-15"] is False
