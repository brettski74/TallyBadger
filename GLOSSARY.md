# TallyBadger

Double-entry bookkeeping for a small rental-property portfolio, run by its owner on their own hardware.

## Development

**Smart Zone**:
The first 40% of the total context window available to a model. Assume 400k tokens for common models available today with a 1M token context window.

## Operations

**Instance**:
One running TallyBadger with its own books, reachable at its own address.
_Avoid_: Environment, deployment, server

**Prod instance**:
The **Instance** that holds the owner's real books.
_Avoid_: Live, production server

**UAT instance**:
An **Instance** used to try unmerged or unreleased work before it reaches the **Prod instance**.
_Avoid_: Test server, staging

**Snapshot**:
The app's own `.tar.gz` backup archive, made and loaded through the app, and the only form of backup. Scopes: `configuration`, `financial`, `data` (both) and `complete` (`data` plus **User** data).
_Avoid_: Database dump, DB backup

**Release**:
A build of `main` that the owner chooses to ship, named by the UTC timestamp it was cut at. The only thing a **Prod instance** runs.
_Avoid_: Version bump, semver release

## Access

**User**:
A named person who signs in to an **Instance** with a username and password, and to whom changes are attributed.
_Avoid_: Account, login, operator

**System user**:
The built-in **User** that automated backend processes act as. It can never sign in.
_Avoid_: Service account, root

**Role**:
A named set of **Permissions**. Every **User** has exactly one.
_Avoid_: Group, profile

**Permission**:
The right to perform one action on one kind of record (e.g. create journal entries, export a **Snapshot**).
_Avoid_: Privilege, scope, grant

**API key**:
A secret that lets a program act for one **User** without signing in. It is allowed only what both its own **Permissions** and its **User**'s **Role** allow.
_Avoid_: Token, app password

## Ledger

**Bill**:
A request for payment that a supplier of goods or services gives the owner, recorded as an amount the owner owes that supplier, with the document attached.
_Avoid_: Payable, supplier invoice, expense claim

**Invoice**:
A request for payment that the owner issues to someone else, such as a tenant, recorded as an amount owed to the owner.
_Avoid_: Bill, receivable, sales invoice

## Loans

**Loan**:
Money the owner owes a lender under one agreed set of terms, from its advance (or opening balance) until its maturity date. A mortgage is a **Loan** secured on a property.
_Avoid_: Term, debt, mortgage (as a separate concept)

**Renewal**:
A new **Loan**, with the same lender or a different one, that takes over the balance of a **Loan** reaching maturity.
_Avoid_: Rollover, new term, switch, transfer

**Amortization period**:
The total time a **Loan**'s payments are calculated to repay the debt over, which carries across **Renewals** and is usually longer than one **Loan**.
_Avoid_: Term, loan life

**Amortization schedule**:
The projected future payments of a **Loan**, each split into interest and principal, worked out from its latest actual balance.
_Avoid_: Payment schedule, repayment plan

**Interest charge**:
Interest added to a **Loan**'s balance as interest expense on a given date, recorded separately from the payments that pay the **Loan** down.
_Avoid_: Interest accrual, interest split, interest portion

**Odd-days interest**:
Interest for an interval that isn't exactly one scheduled payment period (a partial first period, or a period with a late payment or lump sum), charged by the **Loan**'s odd-days method: *simple* (the effective annual rate pro rata over a 365-day year, the default) or *compound* (the effective annual rate compounded over the days).
_Avoid_: Per diem, stub interest

**Loan reconciliation**:
The lender's stated balance of a **Loan** on a date, accepted as the truth: TallyBadger's balance is adjusted to match it, and nothing on or before that date changes afterwards.
_Avoid_: Statement match, true-up, balance correction

**Interest adjustment date**:
The date a **Loan**'s regular payment cycle starts from, one payment period before the first payment; interest from the advance to this date is charged separately as an interest adjustment.
_Avoid_: IAD, first payment date

## Capture

**Companion app** (TallyBadger Companion):
The Android app that pairs with the owner's **Instance**. Today it photographs **Bills** away from home as **Captures** and holds them until it can reach the **Instance**; later phone features belong in it too.
_Avoid_: Capture app, mobile app, phone app, Android client

**Capture**:
One **Bill** photographed in the **Companion app**, together with the details entered for it, from the moment it is taken until it is posted or discarded.
_Avoid_: Scan, upload, submission

**Capture review**:
The queue of **Captures** an **Instance** could not post unattended, waiting for a **User** to post, merge or discard them.
_Avoid_: Inbox, staging, pending queue
