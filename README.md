# Branch inventory · 2026-12-30

This immutable inventory records every branch tip before consolidation. It is a recovery index, not an application or a data release. Each recorded tip is a parent of this archive commit or reachable through one of its parents. The first parent is the original main. No branch contents were merged into production.

To inspect a branch, open its commit below. To restore it, check that the name is free and the target is still appropriate, then create a new branch at the recorded commit under owner authority. Never reset a live branch.

| Original branch | Commit | Relation to original main | Files |
|---|---|---|---:|
| `codex/automatic-verified-sides-20261220` | [5d5291ae6791](https://github.com/Strange-Noah/Futograma/commit/5d5291ae67917de3543a06d1f1d23baa36c7f7d2) | ancestor | 284 |
| `codex/club-backfill-006-20261219` | [4885722ba522](https://github.com/Strange-Noah/Futograma/commit/4885722ba5223ecac758bb7917bf3af1bf0a79e9) | ancestor | 277 |
| `codex/club-coverage-005-20261219` | [c2698f4b8d92](https://github.com/Strange-Noah/Futograma/commit/c2698f4b8d92cc2a5fe23301b99b020dcf94a5bf) | ancestor | 272 |
| `codex/club-coverage-20261219` | [0c43ae07a5b3](https://github.com/Strange-Noah/Futograma/commit/0c43ae07a5b386971c187da520f3166dbfac9949) | ancestor | 267 |
| `codex/communication-20261104` | [4067a095c6ad](https://github.com/Strange-Noah/Futograma/commit/4067a095c6ada56621abcdfb79a741643996e746) | diverged | 312 |
| `codex/controlled-release-20261217` | [a4488cf6a4a2](https://github.com/Strange-Noah/Futograma/commit/a4488cf6a4a273563dae949f3f39fd97130b952e) | diverged | 261 |
| `codex/current-clock-20261218` | [ddee92cd0196](https://github.com/Strange-Noah/Futograma/commit/ddee92cd0196198153456ad790ff9c726b13a524) | ancestor | 264 |
| `codex/current-clock-20261229` | [755c1696427b](https://github.com/Strange-Noah/Futograma/commit/755c1696427b22c1eee1420dc9fff520745419ce) | same tip | 353 |
| `codex/current-clock-pages-20261218` | [b0679517f086](https://github.com/Strange-Noah/Futograma/commit/b0679517f08676624d046e8bb859aaeecd232582) | ancestor | 264 |
| `codex/current-coverage-20261226` | [32814b9267bb](https://github.com/Strange-Noah/Futograma/commit/32814b9267bb42fc9c1d92dfbc311ca179e43332) | ancestor | 332 |
| `codex/current-coverage-control-20261226` | [011f10756238](https://github.com/Strange-Noah/Futograma/commit/011f10756238f3c36be4e52a3a55f5847ccc1471) | diverged | 347 |
| `codex/current-cup-replay-20261217` | [9e6c9c372a34](https://github.com/Strange-Noah/Futograma/commit/9e6c9c372a346c0332de9b1089ec81da1baec161) | ancestor | 256 |
| `codex/current-duty-20261226-004` | [5c69224cbcf4](https://github.com/Strange-Noah/Futograma/commit/5c69224cbcf449f032438b0f1cc75e35c108022f) | diverged | 347 |
| `codex/current-evidence-loop-20261226-005` | [20fdc35b5bc4](https://github.com/Strange-Noah/Futograma/commit/20fdc35b5bc4c30bbc1b3ceb702ce5a15ad43769) | ancestor | 351 |
| `codex/current-evidence-review-20261226-005` | [db577a08d7a6](https://github.com/Strange-Noah/Futograma/commit/db577a08d7a65196fbc4ce4b9a68e55c8c18b2ed) | diverged | 345 |
| `codex/current-host-20261229` | [d4e220dc27d4](https://github.com/Strange-Noah/Futograma/commit/d4e220dc27d4adb6c8ea73b2a6d972ddbf8aa1e7) | diverged | 345 |
| `codex/current-identity-20261221` | [d969bd94ae71](https://github.com/Strange-Noah/Futograma/commit/d969bd94ae71c2a62d5e9a59c205c2c712a8302f) | ancestor | 301 |
| `codex/current-season-backfill-20261220` | [df54150bf3a5](https://github.com/Strange-Noah/Futograma/commit/df54150bf3a5002c6b19cfcbf578e42459fa1bdf) | ancestor | 278 |
| `codex/current-season-discovery-20261219` | [266a6a67f988](https://github.com/Strange-Noah/Futograma/commit/266a6a67f988e97f3f85e055a5e6478ab9861f60) | ancestor | 273 |
| `codex/current-season-interface-20261220` | [f2310e1688c8](https://github.com/Strange-Noah/Futograma/commit/f2310e1688c86baee6aa396461bf646f5542ffe2) | ancestor | 298 |
| `codex/current-season-pages-path-20261220` | [d428b5e2db62](https://github.com/Strange-Noah/Futograma/commit/d428b5e2db62a0208f2acb7b28b02a338c362914) | ancestor | 301 |
| `codex/current-season-path-20261220` | [644fd46d53a2](https://github.com/Strange-Noah/Futograma/commit/644fd46d53a223ceeaa12beb0e1cad6f0c47365c) | ancestor | 301 |
| `codex/current-season-side-audit-20261219` | [3e9afe1657e1](https://github.com/Strange-Noah/Futograma/commit/3e9afe1657e18ec423800bac94c8b5e4b1484c8f) | ancestor | 269 |
| `codex/current-workload-20261221` | [893bb3b7863c](https://github.com/Strange-Noah/Futograma/commit/893bb3b7863c3b15cbe105edd226965ecf65bf4b) | diverged | 345 |
| `codex/current-workload-20261226-004` | [adbcd4567c94](https://github.com/Strange-Noah/Futograma/commit/adbcd4567c94386427b4fd9b54e2a6e769902859) | ancestor | 335 |
| `codex/daily-coverage-20261216` | [bea6ed19f1e6](https://github.com/Strange-Noah/Futograma/commit/bea6ed19f1e68670c42881c4f6416c62810aab89) | ancestor | 254 |
| `codex/daily-paired-recovery-20261218` | [5482a57f6840](https://github.com/Strange-Noah/Futograma/commit/5482a57f6840250cf1c3197565f5911f74bf2cad) | diverged | 261 |
| `codex/frontend-boundary-20261230` | [50c343405cb9](https://github.com/Strange-Noah/Futograma/commit/50c343405cb9c523c98e28c67df95aa894167629) | ahead | 356 |
| `codex/historical-cloud-handoff-20261125` | [f18308e9e8d1](https://github.com/Strange-Noah/Futograma/commit/f18308e9e8d11ef11405740301c10b293d361cf6) | diverged | 288 |
| `codex/historical-continuation-20261216` | [38a07e3d419f](https://github.com/Strange-Noah/Futograma/commit/38a07e3d419f1c8e25bdab1eef7f59ad57f807a8) | diverged | 449 |
| `codex/historical-restore-20261216` | [d9a0297fcf9f](https://github.com/Strange-Noah/Futograma/commit/d9a0297fcf9f944cb7170fc581217bf838f3a8fb) | diverged | 288 |
| `codex/historical-six-club-20261106` | [7d50d4ce2590](https://github.com/Strange-Noah/Futograma/commit/7d50d4ce2590a86572193af4578187c99991ee90) | diverged | 257 |
| `codex/ordinary-update-guide-20261218` | [9d7dfbed1fd1](https://github.com/Strange-Noah/Futograma/commit/9d7dfbed1fd1d18cd66bc9f4251efb82d53f0354) | diverged | 262 |
| `codex/pages-pointer-recovery-20261127` | [bbadd9deab1e](https://github.com/Strange-Noah/Futograma/commit/bbadd9deab1ebb8c785ac40ba484690e9c813c66) | ancestor | 185 |
| `codex/production-coverage-review-20261215` | [9de51bedf81e](https://github.com/Strange-Noah/Futograma/commit/9de51bedf81ed71d4dbcf2a8f3f9072f1a21f78b) | ancestor | 253 |
| `codex/production-go-live-20261109` | [997538603644](https://github.com/Strange-Noah/Futograma/commit/997538603644bb13feec2aa73e7566332a951d0f) | ancestor | 243 |
| `codex/production-recovery-20261126` | [043bcd6c46cd](https://github.com/Strange-Noah/Futograma/commit/043bcd6c46cd48a3c3d5bb106c82fff92b8fba72) | ancestor | 244 |
| `codex/production-release-tools-20261031` | [1fbdf1f445c9](https://github.com/Strange-Noah/Futograma/commit/1fbdf1f445c9f07e3ab3ca6e528d71073fb1137f) | diverged | 175 |
| `codex/production-unified-20261215` | [9de51bedf81e](https://github.com/Strange-Noah/Futograma/commit/9de51bedf81ed71d4dbcf2a8f3f9072f1a21f78b) | ancestor | 253 |
| `codex/repository-audit-20261031` | [0dd742569a93](https://github.com/Strange-Noah/Futograma/commit/0dd742569a93ef6a090a79688538074b2efc0bec) | diverged | 171 |
| `codex/roster-date-scope-review-20261110` | [8473176dfcff](https://github.com/Strange-Noah/Futograma/commit/8473176dfcff80c6176b58192f974f01712a8849) | diverged | 244 |
| `codex/verified-season-sides-20261220` | [53fcede40b02](https://github.com/Strange-Noah/Futograma/commit/53fcede40b0206ee863386a62b8934eb8b32b323) | ancestor | 280 |
| `communication` | [ced52d97c378](https://github.com/Strange-Noah/Futograma/commit/ced52d97c3780b900b6cd15ca4ddbc29f1ab53a4) | diverged | 414 |
| `main` | [755c1696427b](https://github.com/Strange-Noah/Futograma/commit/755c1696427b22c1eee1420dc9fff520745419ce) | same tip | 353 |
| `noah/pipeline-coldstart-20261103` | [5a6e38868abf](https://github.com/Strange-Noah/Futograma/commit/5a6e38868abf03bc588907778f9e4dd879d9bcf0) | ancestor | 219 |
| `noah/reliability-identity-20261103` | [5e232d78fbe0](https://github.com/Strange-Noah/Futograma/commit/5e232d78fbe0804a7e5fb184b018b31478cccf27) | ancestor | 194 |
| `noah/workspace-recovery-20261104` | [381ace10a5d5](https://github.com/Strange-Noah/Futograma/commit/381ace10a5d572549fb0046fd93a0c0dfd1d1e23) | diverged | 220 |
