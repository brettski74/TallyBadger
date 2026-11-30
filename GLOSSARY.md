# TallyBadger

Double-entry bookkeeping for a small rental-property portfolio, run by its owner on their own hardware.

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
The app's own `.tar.gz` backup archive (`complete`, `configuration` or `financial`), made and loaded through the app. The only form of backup.
_Avoid_: Database dump, DB backup

**Release**:
A build of `main` that the owner chooses to ship, named by the UTC timestamp it was cut at. The only thing a **Prod instance** runs.
_Avoid_: Version bump, semver release
