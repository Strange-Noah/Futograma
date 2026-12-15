# Runtime map

## Resume

Read [AGENTS](../AGENTS.md) first. Authorized operators read the private data repository at these paths in order. Resolve each branch to a commit before reading related files.

1. `main/current.json` selects the production Release and predecessor. Check the deployed workflow pins, `production-reports:reports/production/latest.json` and the public [manifest](https://strange-noah.github.io/Futograma/data/manifest.json).
2. `codex/historical-cloud-handoff-20261125:historical-handoff.json` selects the separate historical snapshot, code and checkpoint. Follow its matrix, acceptance and static delivery references for the requested scope. Compare the latest request and receipt to any older next-action text. Check running writers before resuming.
3. Read older reports only to resolve a specific discrepancy. Keep permanent policy in AGENTS, implementation here, active state in private pointers and dated evidence with its original version.

## Execution boundaries

```mermaid
flowchart LR
  Code[Public source + CI] -->|pinned| Daily[Private data Actions]
  Sources --> Daily --> Candidate --> Gate --> Release[Private Release]
  Release --> Pointer[current + previous]
  Pointer --> Export --> Transport[Private site branch]
  Transport --> Pages[Public Pages build]
  Pointer --> Pages
  Pages --> Web[Static browser]
  Code -->|separate pin| Historical[Historical Actions]
  Sources --> Historical --> Snapshots[Isolated snapshots and evidence]
  Snapshots --> Handoff --> Historical
  Snapshots --> Accepted --> Static[Private compact delivery]
```

Production follows the deployed private workflow, not the public template. This [production implementation](https://github.com/Strange-Noah/Futograma/tree/043bcd6c46cd48a3c3d5bb106c82fff92b8fba72/ops/cloud) illustrates the path. Check pins before use.

| Entry | Transformation and boundary |
|---|---|
| phase3_ci_gate → production_entry → platform | Require successful exact-source CI. Apply roster and audit hooks before invoking the cloud driver. |
| squad_pipeline/cloud/driver → incremental | Restore verified SQLite to a disposable working copy. Resume from provider checkpoints and due retries. Validate the candidate and preserve evidence. |
| live_ingest, international_incremental, managed_roster | Convert provider records into scoped, identity-bound club and international observations. Preserve unknowns and unresolved tasks. |
| cloud/github_store | Pack, hash, upload, download and inspect before publishing against the expected parent. Keep the previous version. |
| cloud/all_match_export → build_pages → verify_pages | Project public fields, verify payload and source binding, deploy independently and compare the live manifest. |

## Model

```mermaid
erDiagram
    CLUB ||--o{ MANAGEMENT_INTERVAL : manages
    PLAYER ||--o{ MANAGEMENT_INTERVAL : belongs
    PLAYER ||--o{ PROVIDER_IDENTITY : maps
    COMPETITION ||--o{ MATCH : includes
    MATCH ||--o{ PLAYER_MATCH_MINUTES : records
    PLAYER ||--o{ PLAYER_MATCH_MINUTES : participates
    PLAYER ||--o{ INTERNATIONAL_APPEARANCE : represents
    INTERNATIONAL_MATCH ||--o{ INTERNATIONAL_APPEARANCE : records
    SOURCE_ARTIFACT ||--o{ OBSERVATION : supports
    OBSERVATION }o--o{ MATCH : corroborates
```

Logical relationships span multiple migrations. Start with `squad_pipeline/schema.sql`, then inspect the migrations in the selected code and the restored schema. Separate provider IDs, canonical fixture IDs and player IDs. Preserve historical affiliations when the current roster changes. Club dates and international Madrid dates are scoped separately. See [roster rules](MANAGED_ROSTER_AND_RETRY.md).

## Historical pipeline

Follow the handoff pin. [Reference implementation](https://github.com/Strange-Noah/Futograma/tree/d9a0297fcf9f944cb7170fc581217bf838f3a8fb/ops/cloud) and [engine](https://github.com/Strange-Noah/Futograma/blob/d9a0297fcf9f944cb7170fc581217bf838f3a8fb/squad_pipeline/reconstruction/engine.py).

- verify_historical_handoff restores manifest-bound inputs. historical_delivery checks parent, request and hashes. historical_batch discovers gaps and consumes batches. foundation_hops uses verified entities to find alternatives. foundation_acceptance independently replays competition scope and squads.
- R1/R2 use the retained adapter for the eligible population and canonical fixture/status baseline. R5 establishes international context. R4 identifies qualified peer opportunities. R3 checks gaps using those opportunities. R6 resolves targeted doubts and retains conflicts. Recompute affected findings after recovery. A STABLE fact requires independent review and an unchanged fingerprint.
- SOURCE-READY still needs frozen population, national scope, complete audit disposition and an approved whole-unit plan. Accepted snapshots feed historical_static. Compare scoped counts, preserve fact hashes and verify remote bytes. Retry pending projections separately. A branch request starts a bounded run. Check the next checkpoint before assuming unattended continuation.

## Production release contract

Public main owns software. Isolate changes on personal codex branches. Review the merged tree, preserve original parents and keep dated recovery branches available. Private main owns production pointers and installed workflows. Keep acceptance branches isolated from main, reports and site transport. Historical requests remain separate.

Use Python 3.14, the version exercised by Actions. The Sky directory parser supplies a leap-capable reference year before applying the existing season rule. Python 3.15 is outside the production contract until reviewed independently.

Render both private workflow templates from the same reviewed commit after successful exact-source CI. Replace __APPROVED_SHA__ and __SOFTWARE_RECEIPT__ with the approved SHA and serialized review record (state, sha, tree, python, workflow, run, conclusion). The review record is trusted only as part of an approved private main workflow. Preserve the original CI evidence in the private review. Do not accept dispatch inputs as approval records. Live failing or incomplete CI still blocks. If the exact record is no longer listed, only a matching approved tree, runtime and review can proceed. API errors fail closed. Revoke by marking the installed record revoked in both workflows. Reapprove after code, dependency, CI contract or runtime changes. Recovery needs an approved working tool pin and the reviewed prior snapshot. Roll back the Pages source binding with the matching site version.

The independent finalizer retains failure steps and publication age even when collection never starts. Pages checks for artifact visibility before deployment. Investigate stale production separately from stale transport and do not automatically repeat ambiguous publication attempts.
