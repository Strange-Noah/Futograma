# Current workload engine

The hosted driver selects cloud.incremental.run. That adapter calls workload.production.process
inside the supplementary audit wrapper. A single writer owns promotion and a single
run(scope, db, evidence, clock) handles backfill, daily refresh and replay.
No sheet validator runs before writing individual observations or appearances.
The reconstruction engine runs after the final stage in R1, R2, R5, R3/R4, R6 order.

## Reuse boundaries

| Reused operation | Prior evidence | Boundary |
| --- | --- | --- |
| live_sources.Client, source_redirects.fetch_fixture_discovery | Hosted directory and player history requests | Safe public HTTP, throttling, same-entity redirects |
| live_parse.Tree, canon, uk_datetime, sky_competition | Sky header and catalog replay | DOM, labels, timestamps and directory links |
| six_player_extract.take, text, players, clock and multi_source_dataset.norm | Retained Torlytics details | Field extraction and normalization only |
| international_discovery.payload | Verified SSR profile and representative fixture records | Read page fields, never conclude nonappearance |
| identity_registry.lookup and managed_roster.decision | Verified source identities and dated events | Read only. Exact identity and prior exclusions |
| cloud.quality, GitHubStore, existing publication guards | Current and previous snapshot restoration | Digest, SQLite, parent and publication checks |
| production_entry.run_audits and reconstruction | Existing six-club audit reports | Supplementary evidence and coverage after fact writes |

The workload tests exercise disputed clocks, duplicate roles, ambiguous identities,
unused substitutes, interval boundaries, late appearances, interrupted writes,
zero changes, stale responses, archive integrity and parent binding. Private
replay additionally disables the previous business entries and compares effective
fields only after processing the earlier generation.

## Recovery and acceptance

The existing two appearance tables own the effective values. wl_claim stores parsed
observations with response locators. wl_support binds accepted claims by person.
wl_link associates legacy source tasks without resetting ages or human restrictions.
A verified association does not certify a complete squad. A profile without a
role can establish APPEARED. An unknown minute remains null.

The only approved catch-up requires a reviewed plan bound to the actual application,
manual event and parent. Its verified private checkpoint contains its raw captures
and a working copy. Resume on the same run checks every digest and parent before
reading the phase receipt. The checkpoint cannot select production. If delivery
fails after promotion, recover transport or Pages from that selected snapshot.
Do not repeat the writer. Preserve both prior releases and independent frontend pins.

Regular-player reporting uses two starts or 180 known minutes over 28 days.
The roster covers all applicable players. Half-open terms, known sums, missing
minutes and windows are projected from the same snapshot. Catalog totals remain
unverified until independently reconciled. A green build alone cannot certify
coverage or deployed data.
