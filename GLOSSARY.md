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
