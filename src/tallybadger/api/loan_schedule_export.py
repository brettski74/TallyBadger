"""CSV serialization of a Loan's schedule view (#384).

One table; ``section`` tells the rows apart: ``posted`` (actual journal entries on the Loan's
account), ``unposted_interest``, ``projected``, ``year_interest`` (``date`` is the year, ``kind``
``posted``, ``unposted`` (not yet posted) or ``projected`` (the expected total: posted plus unposted)) and ``balance_at_maturity``. Cells a section doesn't use are blank.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date

from tallybadger.loans.models import LoanScheduleOut

COLUMNS = ["section", "date", "kind", "description", "entry_id", "amount", "payment", "interest", "principal", "balance"]


def loan_schedule_filename(loan_name: str, as_of: date) -> str:
    stem = re.sub(r"[^\w.-]+", "-", loan_name).strip("-") or "loan"
    return f"{stem}_schedule_{as_of.isoformat()}.csv"


def loan_schedule_csv_bytes(view: LoanScheduleOut, *, maturity_date: date) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
    w.writeheader()
    for a in view.actual_rows:
        w.writerow({
            "section": "posted", "date": a.date.isoformat(), "kind": a.kind, "description": a.description,
            "entry_id": a.entry_id, "amount": a.amount, "balance": a.balance,
        })
    w.writerow({"section": "unposted_interest", "date": view.as_of.isoformat(), "interest": view.unposted_interest})
    for p in view.projected_rows:
        w.writerow({
            "section": "projected", "date": p.date.isoformat(), "kind": p.kind, "payment": p.payment,
            "interest": p.interest, "principal": p.principal, "balance": p.balance,
        })
    for y in view.interest_by_year:
        w.writerow({"section": "year_interest", "date": y.year, "kind": "posted", "interest": y.posted_interest})
        w.writerow({"section": "year_interest", "date": y.year, "kind": "unposted", "interest": y.projected_interest})
        w.writerow({
            "section": "year_interest", "date": y.year, "kind": "projected",
            "interest": y.posted_interest + y.projected_interest,
        })
    w.writerow({
        "section": "balance_at_maturity", "date": maturity_date.isoformat(), "balance": view.balance_at_maturity,
    })
    return buf.getvalue().encode("utf-8")
