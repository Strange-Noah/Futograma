# Ordinary software updates

The application, data pointer and Pages workflow can advance at different times. Always read the exact Git refs and run receipts. An approved software update uses the independent collection and Pages schedules. It does not require a database promotion or any new service.

## 1. Establish the baseline

- Resolve both main branches, the production report branch and site transport. Record the last commit that touched `current.json`. A workflow-only commit may be newer. Check that the pointer's current and previous Releases can be restored and validated.
- Check open workflows by path, branch, event and concurrency group. Drain existing production writers before changing shared queue settings. Keep historical writers separate.
- Compare the public manifest, the SHA-256 of the exact browser bytes, their version fields and all roster indexes in the selected catalog. Preserve the working application, workflow and delivery commits for recovery.

## 2. Review and install the application

1. Test on an isolated branch. Record the application SHA and tree. Exercise ordinary ingestion against a disposable copy for changes that could affect facts. Verify accepted rows, repeat execution, conflict handling, retry ages, export and site build.
2. Obtain explicit owner approval for the exact change. Check ancestry and use a non-forced update against the expected public main head. Keep the existing website pin during collection cutover.
3. Run `python3.14 -B -m ops.repository.local_ci` in the clean checkout of the exact proposed revision before integration. Save stdout outside the checkout. Inspect counts, skips, Node checks and the commit, tree and runtime. A successful local result is proposed. Approval must cover this exact evidence and revision. Recheck the integrated SHA and tree. No push, PR or manual Actions event is required.
4. Use [software_pins.render](../ops/cloud/software_pins.py) with the independently approved receipt. Retain the original evidence, digest and decision privately. Never substitute a run ID for local tests. An existing installed pin may keep its original reviewed main-push result for that revision only. Preserve the pinned application and frontend when changing scheduling alone.
5. Review the rendered data-platform.yml against private main. Keep the shared writer group, queue max, cancellation disabled, exclusive ledger, unchanged parent, atomic publication, Release verification and previous recovery. Re-read the heads and queue. Install the one reviewed collector without changing data, scheduling or credentials. Verify the Git blob and approval by readback.

## 3. Verify natural publication

Check for the 08:17 Asia/Shanghai collection. Record the actual event, attempt, workflow head, application checkout, receipt, before/after database metadata and evidence. Inspect prior and new task keys, facts, minutes, rolling windows and roster scope. Separate manual operations, reruns, delayed schedules and duplicates. A day with no new fixtures can still be valid.

The daily controller reserves eligible paired quarantines before single-source revalidation. Ordinary new fixtures and due retained cross-checks have priority. Inspect `live_runs.payload_json` under `club_recovery.paired` for attempts, outcomes, skipped inputs, budget units, time and accepted proof. A due CLUB_CROSSCHECK group prevents an additional archive read for that run. Fewer than three available request units can also defer it. Track consecutive deferrals and time remaining from match completion, falling back to first observation. Do not reset the retry clock. Keep the 72-hour alternative policy and the 168-hour human review gate. A missing match in a directory alone proves neither absence nor recovery.

## 4. Switch Pages independently

The frontend and export software have independent full Git pins. Keep the reviewed frontend unchanged after a compatible backend upgrade. Production Pages accepts interface 3 only. Review a new interface and its frontend before changing field types, nullability, team membership, match references, participation or window semantics. The Madrid calendar includes the reference day in 7, 14 and 28 day windows. Club totals include the represented club only. Total includes national appearances once. Unknown minutes remain separate from confirmed zero.

Check the frontend tree and approval with software_pins.pages using the reviewed SHA, tree and local receipt or the existing live result for a legacy pin. The workflow checks the pinned checkout and matching evidence before loading private data. The database pointer selects the export SHA only for comparison. The last change to current.json selects the data commit. The staged manifest, payload, SQLite fingerprint and browser hash must agree with these bindings. Stage only the verified pair. Reject failures before artifact upload and retain the deployed site. Verify the three static files and both data files after deployment. Repeat staging against any newer pair before changing the pin.

1. Require an accepted publication and a restored database. Use the latest pointer-changing commit, version, SQLite SHA-256 and application SHA. Verify the exact private site manifest and browser payload. Run [stage_data](../ops/cloud/build_pages.py) from the target checkout against those bytes and confirm the version gate.
2. Re-read both refs and check for a deployment in flight. In a separate reviewed Git commit, set the Pages workflow's `env.APPROVED_PAGES_SHA` to the full frontend SHA and bind FRONTEND_REVIEW to its corresponding approval. [software_pins.pages](../ops/cloud/software_pins.py) verifies delivery inputs and a shared checkout reference. Do not derive executable code from the transport alone. The configuration commit has its own SHA.
3. Both publish and health must check out the same approved frontend and verify HEAD. The Git pin supersedes the previous release-code Variable. Leave unrelated enablement and data-ref controls in place. Only publish needs Actions read access for artifact visibility. Diagnose HTTP status, throttling and retry delays. Do not repeat a deployment of uncertain outcome.
4. Verify the configuration CI. Review the natural Pages opportunities at 08:47, 09:47 and 10:47 Asia/Shanghai, including delayed runs after monitoring. Verify both checkouts, build and artifact gates, delivery logs and independent public readback. Compare the public manifest, browser hash, team and player links and changed records against the verified transport. Record unresolved steps separately.

## 5. Recovery

Before a new database publication, a failed installation can be reverted by a reviewed forward commit restoring the prior reviewed pin with the current schedule-only controls. If delivery alone failed, keep a valid database and repair the matching transport or frontend. Never bind an old frontend to a newer incompatible export. A database rollback requires separate authorization, verified recovery assets, a current parent check and the existing locked recovery operation. Do not force-push, overwrite SQLite, reset queue ages or publish a superseded candidate.

Use the [local release procedure](RECOVERY.md) for an authorized snapshot migration, reconstruction or disaster recovery. Ordinary software changes do not grant that authority.

## Schedule migration and late arrivals

Keep the dated [runtime plan](../ops/cloud/runtime.json), the first-run guard and persisted retry ages. From 2027-01-01 the effective UTC clocks remain `17 0 * * *` and `47 0,1,2 * * *`. Each workflow has disjoint schedules for January–November, December 1–30 and December 31. Only December 31 checks the workflow counter to skip the remaining 2026 slots before a runner starts (collector through 324, Pages through 79). January 1 has no counter dependency. A UTC date check also precedes execution. Recheck the December guard if workflow identity changes. The collector records the equivalent daily clock for the pinned retry planner. Keep the actual triggering expression separately. A change in the clock alone never resolves a task.

Manual updates require authorization and the local production procedure. Check both repositories for late or active runs and verify the current pointer, write authority and window ledger. Leave deployment independent. Repair transport alone when delivery is late. Keep old workflows and dispatch tickets as historical evidence only.

At 16:00 Asia/Shanghai the independent read-only review includes late runs since the previous review. Track creation lag, runner wait, execution, verified deployment time and the share completed before review for seven plan dates after migration. Treat a nearest prior slot as an estimate. A single multi-hour cron expression cannot disambiguate the individual Pages slot. Track missing visible records separately from confirmed cancellations. Manual runs, retries and ambiguous duplicates cannot extend a natural success streak.
