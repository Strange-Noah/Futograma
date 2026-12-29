# Database handoff for the website

This is the interface implemented on this development line. The installed pins and the public manifest determine what is live.

## Ownership

The database is the sole source of football facts. The producer owns identity, coverage,
membership, acquisition, reconciliation and settlement. The export adapter reads the
selected database and publishes a versioned, read-only view. The website owns analysis,
interaction and rendering. A new chart or metric over available fields needs only a
frontend release. A new provider or parser needs only a producer release if the
export contract stays compatible.

The browser reads only two files under the site's data directory. It never reads
the private database, job reports or credentials. Links to source reports are
optional references for users. Analytics must not fetch or parse those reports.

| Public file | Contract |
| --- | --- |
| `manifest.json` | Schema, reference date, export time, data version and SHA-256 of the exact browser file. |
| `browser.json` | Same version and reference date, clubs, players, player-match facts, scoped management intervals, coverage and workload projections. |

The version identifies the commit that changed the pointer, database version,
database hash and snapshot writer commit. Pages validates these against the
private pointer at build time. Its own reviewed frontend commit is independent.
On newer snapshots the database metadata binds the club IDs, names and local
time zones. Earlier v3 pointers retain their exact original six-club scope.
An extension of the roster needs a database and producer update. It does not
need a new numeric limit in the UI. Altering temporal or workload semantics
requires a versioned migration.

## Reading the data

* Keep IDs as strings. A player's presence on a match sheet does not by itself
  establish club management. Use the dated interval and the effective scope
  for the selected club. A national appearance does not change management.
* Preserve confirmed zero, unknown minutes, pending membership and uncovered
  fixtures separately. A known subtotal has a coverage status. Do not treat
  missing evidence as an absence.
* Use the projected match day. Club matches use the club's local time zone,
  national matches use Europe/Madrid. The 7, 14 and 28 day windows include the
  reference day and can reach into the preceding half-season.
* The latest selected period advances automatically. Explicit older period
  selections and valid player links survive refresh. The browser checks a
  small manifest when visible and fetches the payload only if its digest
  changes. A failed read keeps the previous verified snapshot on screen.
* Historical delivery is separate. Only periods actually present in the
  selected export are available to the UI.

See [player match minutes](PLAYER_LOAD.md) for the proposed pre-match analysis windows.

## Daily publication

A changed snapshot follows preflight, promotion and verified transport.
The opening of a new half-season is a calendar change. An unchanged daily
settlement reuses the already restored published database and the day's
business cutoff. It advances the projection without publishing a duplicate
database release. A duplicate settled window does not collect or deliver twice.

The site writer checks the settlement head, the data commit, the database
hash and the prior site head. An ambiguous write needs readback. A failed
transport after settlement needs only transport recovery. A successful
transport still needs Pages readback. Keep these states distinct.

Pages checks the public target on its own schedule. A changed manifest or
frontend triggers the build. An identical target skips deployment. Delivery
is eventual, subject to scheduled runs and gate success. Never use the
collector's completion event, run ID or private evidence as UI input.

## Verification and release

Run the portable tests from the repository root with Python 3.14 and Node.

```sh
python3.14 -B -m unittest discover -s tests/cloud -p 'test_snapshot_boundary.py' -v
python3.14 -B -m unittest discover -s tests/cloud
node --input-type=module --check < web/app.js
```

The interface tests cover offline loading without collector modules, snapshot
replacement, stale responses, unchanged days, half-season boundaries, expanded
club catalogs and stale writers. Synthetic clubs exercise the contract only.
Follow [ordinary release review](ORDINARY_UPDATES.md) before changing any
installed version. Verify the compatible reader against the existing export
before expanding the club set. Keep the previous compatible pair available
for rollback. Do not change either schedule for an interface release.
