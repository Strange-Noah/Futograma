# Runtime map

## Resume

Read [AGENTS](../AGENTS.md) first. Authorized operators read the private data repository at these paths in order. Resolve each branch to a commit before reading related files.

1. `main/current.json` selects the production Release and predecessor. Check the deployed workflow pins, `production-reports:reports/production/latest.json` and the public [manifest](https://strange-noah.github.io/Futograma/data/manifest.json).
2. `codex/historical-cloud-handoff-20261125:historical-handoff.json` selects the separate historical snapshot, code and checkpoint. Follow its matrix, acceptance and static delivery references for the requested scope. Compare the latest request and receipt to any older next-action text. Check running writers before resuming.
3. Read older reports only to resolve a specific discrepancy. Keep permanent policy in AGENTS, implementation here, active state in private pointers and dated evidence with its original version.

The [production schedule](../ops/cloud/runtime.json) uses Asia/Shanghai plan dates. From 2027-01-02, collection runs on Mondays and Thursdays at 08:17 with independent Pages opportunities at 08:47, 09:47 and 10:47 on those days. The installed application and Pages pins stay unchanged. For runs using the earlier reporting pin, use the workflow schedule and event timestamps to verify plan dates. Its daily timing estimates can be absent or misleading. Check each installed workflow at the actual run head. See the [cutover procedure](ORDINARY_UPDATES.md) for the transition between the legacy Variable and the reviewed Git pin.

## Frontend database

Read the single gzip-compressed SQLite database at `Strange-Noah/Futograma-data` on
`main`, path `database/Futograma.sqlite.gz`. Fetch the private file through an
authenticated backend. For verification resolve main once and read
`database/manifest.json` at the same commit. Check both SHA-256 digests and
the production generation. The raw Release is the recovery input for writers.

Use `en_player_calendar` by (domain, match_id, player_key). The club and
national views split the two domains. Read `role_code`, `status_code`,
`reason_status`, `minutes`, and `issues` together. A null participation flag
means selection is pending. An open injury interval is unconfirmed after
the last positive report. An inferred absence starts at a dated injury and
stops before the first subsequent confirmed squad selection in either domain.
Keep direct reasons, conflicts and scope exceptions separate from inference.

The scheduled writer verifies the previous archive against the parent, rebuilds
current facts and checks the combined history before publishing. Its single
non-forced ledger commit includes the delivery and any changed production
pointer. No-change windows verify the archive and advance the check date.
See [the builder](../squad_pipeline/workload/calendar_delivery.py) and
[the transaction](../squad_pipeline/workload/authority.py). A recovery must
restore a matching pointer and delivery pair.

## Execution boundaries

```mermaid
flowchart LR
  Code[Locally tested public source] -->|pinned| Daily[Private data Actions]
  Sources --> Daily --> Candidate --> Gate --> Release[Private Release]
  Release --> Pointer[current + previous]
  Pointer --> Export --> Transport[Private site branch]
  Transport --> Pages[Public Pages build]
  Pointer --> Pages
  Pages --> Web[Static browser]
  Code -->|separate pin| Historical[Local historical builds]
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

Use Python 3.14, the runtime for both local checks and unattended collection. The Sky directory parser supplies a leap-capable reference year before applying the existing season rule. Python 3.15 is outside the production contract until reviewed independently.

Run [local checks](../ops/repository/local_ci.py) in a clean checkout. Approve the exact commit, tree, runtime and evidence independently. Render the single scheduled private collector from the reviewed template. Existing hosted evidence remains bound to its original revision. Retain the reviewed record in private main and the separate frontend approval in public Pages. Missing, revoked, inconsistent or failed evidence blocks a new installation. Reapprove after changes to code, dependencies, checks or runtime. Revoke an installed approval at the affected consumer and preserve recovery material. See [operations](ORDINARY_UPDATES.md) for checks and recovery.

The independent finalizer retains failure steps and publication age even when collection never starts. Pages checks for artifact visibility before deployment. Investigate stale production separately from stale transport and do not automatically repeat ambiguous publication attempts.

### Switching an approved production version

Follow the [ordinary software update procedure](ORDINARY_UPDATES.md). Keep the reviewed application commit separate from its Pages configuration commit. Both production writers use the same bounded queue and the existing publication lock.

1. Verify the signed-off software tree, exact local checks and current data parent. Merge approved source first. Install the matching reviewed software in the private daily workflow without changing the snapshot or schedule. Keep the existing Pages pin.
2. Wait for the new update to pass ingestion, validation and publication. Check the actual pointer-changing commit, database hash, software SHA, restored snapshot, operation receipt and the independent site transport. A workflow-only commit does not change the pointer version.
3. Before switching Pages, run the existing build gate against the new pinned checkout and the exact transport bytes. Check for an in-flight deploy and re-read both refs. A scheduled run during the transition can still publish a matching old pair or fail closed before upload. A failed build leaves the previous public site in place. Never edit manifest fields to make them match.
4. After matching data and transport are available, retain the independently reviewed frontend for compatible exports. For a frontend release, pin its tested SHA after exact local checks and interface validation. Use the shared Git pin in the Pages workflow for publish and health, then verify the next natural publish. Independently compare the public manifest and browser hash. If only transport failed, recover it from the published database and repeat the gate. Restore an old Pages pin only with its matching data and transport.

Count scheduled successes by the application SHA in update receipts. Check each data commit against transport and Pages readback. Keep coverage metrics separate. Manual runs and duplicate attempts never count as new scheduled slots.

### Supplemental club checks

[Paired replay](../ops/cloud/paired_recovery.py) uses the same competition proof, identity reconciliation and fact writer as isolated recovery. It runs after primary collection, reserves only eligible tasks and checks archived evidence before transactional closure. An ordinary due cross-check group takes priority. Record deferrals and remaining time to human review.

One due archive group shares the existing club request budget with the current window. Archive HTTP or transport failures keep the original evidence binding and use the existing due queue. A digest mismatch raises an Actions error annotation and quarantines affected work before parsing. Review the archive against its original binding before any authorized recovery. Integrity errors, contradictory identities and unsafe redirects remain blocking. Inspect the production receipt for deferred work, task errors and next retry times.
