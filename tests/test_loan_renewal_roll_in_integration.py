"""Rolling another balance (a HELOC) into a renewal: the workflow the Renew form's guide describes (#378).

The owner posts a journal entry on the maturity date that moves the HELOC's whole balance onto the
mortgage's liability account, then renews with the lender's new balance. Only the small remainder
reaches the closing adjustment, and the transfer is not the old Loan's business.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from test_loan_interest_integration import charges, pay
from test_loan_renew_integration import get, matured_elm_st, renew, today  # noqa: F401  (fixture)
from test_loans_integration import (  # noqa: F401  (fixtures)
    api,
    chart,
    clean_database,
    ledger,
    migrated_database,
    post_entry,
)
from tallybadger.ledger.models import AccountCreate

pytestmark = pytest.mark.integration

HELOC_BALANCE = "50000.00"


def balance(ledger, account_id: int) -> Decimal:
    with ledger.connection_factory() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) AS total FROM journal_lines WHERE account_id = %s", (account_id,)
        ).fetchone()
    return Decimal(row["total"])


def test_a_heloc_rolled_in_before_renewing_leaves_only_the_small_remainder_as_the_closing_adjustment(
    api, chart, ledger, today,
) -> None:
    loan = matured_elm_st(api, chart, ledger)  # 99000.00-ish owed on the mortgage account at 2026-04-15
    heloc = ledger.create_account(AccountCreate(name="HELOC", type="liability")).id
    post_entry(ledger, "2026-02-01", chart["bank"], HELOC_BALANCE, heloc)  # drawn: 50000.00 owed
    assert balance(ledger, heloc) == Decimal("-50000.00")
    charges_before = charges(api, chart)
    owed = Decimal(get(api, loan["id"])["current_balance"])

    # The transfer: debit the HELOC its whole balance, credit the mortgage account.
    post_entry(ledger, "2026-04-15", heloc, HELOC_BALANCE, chart["mortgage"])
    # The transfer raises nothing: the only warning is the usual one for a matured Loan awaiting renewal.
    assert [w["kind"] for w in get(api, loan["id"])["warnings"]] == ["matured_with_balance"]

    lender_balance = owed + Decimal(HELOC_BALANCE) + Decimal("12.34")  # a little above mortgage + HELOC
    today(date(2026, 5, 1))
    renewal = renew(api, loan, account="reuse", lender_balance=str(lender_balance))

    old = get(api, loan["id"])
    closing = old["reconciliations"][-1]
    assert (closing["reconciled_on"], closing["lender_balance"]) == ("2026-04-15", str(lender_balance))
    assert Decimal(closing["adjustment_amount"]) == Decimal("12.34")
    assert closing["adjustment_account_id"] == chart["interest"]
    assert old["warnings"] == []

    assert balance(ledger, heloc) == Decimal("0.00")
    assert (renewal["start_date"], renewal["current_balance"]) == ("2026-04-15", str(lender_balance))
    assert [r["lender_balance"] for r in renewal["reconciliations"]] == [str(lender_balance)]

    # The old Loan's interest up to maturity is what it was without the transfer; the only
    # addition on the interest account is the closing adjustment.
    after = charges(api, chart)
    assert sorted(after) == sorted([*charges_before, ("2026-04-15", "12.34")])
