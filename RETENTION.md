# Branch recovery · 2 January 2027

[Full branch names and commits](BRANCHES.json)

All listed tips are parents of this archive commit. Keep the tag. Before restoring a retired name, verify that the name is free, the owner has authorized restoration, and the recorded object is available. Create the branch at the exact stored commit without moving any other ref. Check the old dependencies before running any archived utility.

| Name | Decision | Reason |
|---|---|---|
| codex/calendar-review-20270101 | Retire | The tested delivery is installed. Retain the full review history by commit. |
| codex/current-host-20261229 | Retire | The temporary Mac fallback has expired. The cloud collector settled generation 46. |
| codex/current-nine-20261231 | Retire | The nine-club collector is integrated into main. |
| codex/current-workload-20261221 | Retire | Old Mac fallback dependency. Restore the matching retired refs together if this controller is needed. |
| codex/frontend-boundary-20261230 | Retire | Integrated into main. The site uses an immutable commit pin. |
| codex/historical-continuation-20261216 | Keep | The historical handoff still names this software branch. |
| communication | Keep | Task status, decisions and acknowledgement history. |
| main | Keep | Current integration and live delivery. |

The production collector uses an exact commit. The frontend and schedule are unchanged. No private database or evidence files belong in this repository.
