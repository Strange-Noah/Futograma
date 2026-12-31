# Club explorer · offline verification

Use the single authorized private database archive from Futograma-data main at `database/Futograma.sqlite.gz`. Resolve its revision and digest first. No earlier delivery, evidence directory, collector or network call is required. The builder reads the archive in memory with Python 3.12+ and SQLite deserialize support. It rejects a mismatch with the supplied digest and refuses to replace existing output.

```sh
python3 -B analysis/club_explorer.py "$ARCHIVE" "$NEW_PRIVATE_HTML" --sha256 "$ARCHIVE_SHA256" --keepers "$PRIVATE_TAGS"
python3 -B -m unittest discover -s tests/cloud -p test_club_explorer.py -v
```

Keep the generated page and plots private. The page contains a calendar projection and data version. It opens offline. Rebuild from a new verified archive to refresh it. The files under `web/explore` are source templates. Pages, production pins and daily jobs are unchanged.

## Reading the page

- Start with a club. Select two players with A and B or the selectors in the comparison tab. The initial pair maximizes the contrast in league versus Champions League use among players with sufficient observations. This is exploratory selection. Click a name or a point to see match records.
- Each report covers one July–June season or a single half. Multi-club views use the same selection for every team and all figures. Never pool seasons. In season mode, the sandwich comparison can display both halves of the selected season. Seasons follow match dates including the Club World Cup.
- Use en_first_team_calendar for individual opportunities. Preserve MATCHDAY_ONLY call-ups on the confirmed date only. Development and pending review do not create extra opportunities. All observed recipients are retained for audit. Displayed team share metrics use the outfield denominator. Retain recorded zeros. Distinguish direct constraints, inferred injuries and unresolved omissions. An unexplained absence or a loss of minutes does not establish intentional rest.
- Pre-match minutes sum eligible records on [date − window, date), including known national and previous-club minutes. Preserve player history across transfers, year boundaries and filters. Unknown previous exposure remains unobserved. No opponent adjustment or weighting is applied.
- Descriptive role uses eligible league starts in the selected period. The three-match comparison uses up to ten prior league opportunities in the season before the three fixtures. Both exclude direct constraints and require six observations. Cutoffs at a quarter and two thirds are exploratory.
- Assign transitions and six-game depth to their final match and triples to their middle match. Preserve context across halves within a season. Depth uses the inverse sum of squared minute shares. Rotation is half the L1 distance between consecutive team share vectors. Decompose share decreases by player and next-match status. Rank outfield players by minutes and identify the top ten.
- Sandwiches require league games within one to six days on each side. The contrast is middle minutes minus the mean of the surrounding minutes. Charts average player observations. With both halves selected, compare paired club means with equal club weights, exact two-sided sign flips for up to 16 clubs and Holm correction across six role and competition comparisons. Interpretation requires symmetry and independent club signs. Results are exploratory, especially after repeated filtering.
- Each load chart is a sequence of decisions. Select a player and competition to compare dates or a fixture to compare players. Show prior club and national minutes, appearances, calendar days since the last known appearance and the current minutes and status. A window without a known record is flagged. No causal interpretation is intended. Competition means in the overview remain descriptive.

## Goalkeeper labels

Keep the reviewed GK map with the private frontend preview. The database remains the sole backend handoff. The local frontend metadata records a regular position per canonical player key, shared across teams and seasons. It does not modify membership or match facts.

Use a JSON object with schema `futograma-gk-v1`, a `reviewed` date and a `players` object keyed by the exact player key as a string. Each entry supplies `name`, `position` equal to `GK` and an HTTPS `source` profile. Verify new goalkeeper identities and changed names against the profile before refreshing the file. The index includes non-senior and unused goalkeepers with their sources. The period view follows only senior eligibility. Use actual starts in the club calendar for keeper changes, including a named call-up outside the period view.

Renormalize field minutes within each game. The GK switch rate only compares starters. Do not infer emergency role changes or require goalkeeper minutes to sum to a specific match length. A starting XI without exactly one GK, or with incomplete starter count, creates a gap in both adjacent measures. The player table preserves recorded minutes. A new, untagged backup with no starts still needs manual profile review.

## Verification

Synthetic tests cover archive integrity and safe embedding, missing and zero durations, transfers, national minutes, half-season slicing, prevention of mixed seasons, roles, paired statistics, goalkeeper tags, identity mismatch, coverage gaps and separate minute denominators. The local private snapshot was checked independently for window totals, transition equality, period slicing and navigation in a DOM simulation. This is a local preview and has no production release authority.
