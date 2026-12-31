# Club explorer · offline verification

Use the single authorized private database archive from Futograma-data main at `database/Futograma.sqlite.gz`. Resolve its revision and digest first. No earlier delivery, evidence directory, collector or network call is required. The builder reads the archive in memory with Python 3.12+ and SQLite deserialize support. It rejects a mismatch with the supplied digest and refuses to replace existing output.

```sh
python3 -B analysis/club_explorer.py "$ARCHIVE" "$NEW_PRIVATE_HTML" --sha256 "$ARCHIVE_SHA256" --keepers "$PRIVATE_TAGS"
python3 -B -m unittest discover -s tests/cloud -p test_club_explorer.py -v
```

Keep the generated page and plots private. The page contains a calendar projection and data version. It opens offline. Rebuild from a new verified archive to refresh it. The files under `web/explore` are source templates. Pages, production pins and daily jobs are unchanged.

## Reading the page

- All tables and plots show outfield players only. The opening gallery uses the latest season with data on both sides of January and defaults to its first half. Select one half at a time. Team positions are fixed in alphabetical order.
- In the rotation grid one column corresponds to the later game. Its color shows whether either game was a domestic cup match. A dot identifies a Champions League match on that date. Counts refer to adjacent pairs. Successive pairs share a game and cannot be treated as independent observations.
- The minutes grid ranks all field players with minutes by their share of the club's total. The colored contributions separate league, domestic cups, Champions League and other international club matches. The top ten are selected again for each period. A smaller concentration is evidence of broader use within that period.
- The player grid takes the player with the highest total minutes in each of the two league starting roles, separately by half-season. Read each column vertically. The upper bar covers the previous 14 days by club and national minutes. The lower bar shows the match on that day, with 90 minutes used as the scale and extra time preserved. In the single club sheet, select a player to read the match status and exact amounts. Hover for details.
- Open the club table. Select two players with A and B or the selectors in the comparison tab. The initial pair maximizes the contrast in league versus Champions League use among players with sufficient observations. This is exploratory selection. Click a name or a point to see match records.
- Each report covers one July–June season or a single half. Multi-club views use the same selection for every team and all figures. Never pool seasons. In season mode, the sandwich comparison can display both halves of the selected season. Seasons follow match dates including the Club World Cup.
- Use en_complete_player_calendar for the complete population where available, with en_player_calendar for earlier deliveries. Require consistent names for shared player keys. Use en_first_team_calendar for individual opportunities. Preserve MATCHDAY_ONLY call-ups on the confirmed date only. Development and pending review do not create extra opportunities. All observed recipients are retained for audit. Displayed team share metrics use the outfield denominator. Retain recorded zeros. Distinguish direct constraints, inferred injuries and unresolved omissions. An unexplained absence or a loss of minutes does not establish intentional rest.
- Pre-match minutes sum eligible records on [date − window, date), including known national and previous-club minutes. Preserve player history across transfers, year boundaries and filters. Unknown previous exposure remains unobserved. No opponent adjustment or weighting is applied.
- Descriptive role uses eligible league starts in the selected period. The three-match comparison uses up to ten prior league opportunities in the season before the three fixtures. Both exclude direct constraints and require six observations. Cutoffs at a quarter and two thirds are exploratory.
- Assign transitions and six-game depth to their final match and triples to their middle match. Preserve context across halves within a season. Depth uses the inverse sum of squared minute shares. Rotation is half the L1 distance between consecutive team share vectors. Decompose share decreases by player and next-match status. Rank outfield players by minutes and identify the top ten.
- Sandwiches require league games within one to six days on each side. The contrast is middle minutes minus the mean of the surrounding minutes. Charts average player observations. With both halves selected, compare paired club means with equal club weights, exact two-sided sign flips for up to 16 clubs and Holm correction across six role and competition comparisons. Interpretation requires symmetry and independent club signs. Results are exploratory, especially after repeated filtering.
- Each load chart is a sequence of decisions. Select a player and competition to compare dates or a fixture to compare players. Show prior club and national minutes, appearances, calendar days since the last known appearance and the current minutes and status. A window without a known record is flagged. No causal interpretation is intended. Competition means in the overview remain descriptive.

## Goalkeeper labels

Keep the reviewed GK map with the private frontend preview. The database remains the sole backend handoff. The local frontend metadata records a regular position per canonical player key, shared across teams and seasons. It does not modify membership or match facts.

Use a JSON object with schema `futograma-gk-v1`, a `reviewed` date and a `players` object keyed by the exact player key as a string. Each entry supplies `name`, `position` equal to `GK` and an HTTPS `source` profile. Verify new goalkeeper identities and changed names against the profile before refreshing the file. Retain non-senior and unused goalkeepers in the private review file. The generated preview omits source links. Review new identities, including non-starters, before each refresh.

Renormalize outfield minutes within each game. Exclude players by their regular position throughout their career. A starting XI without exactly one identified GK or with an incomplete starter count creates a gap in team share metrics. Do not reconnect across a gap. Preserve recorded player minutes.

## Verification

Synthetic tests cover archive integrity and safe embedding, missing and zero durations, transfers, national minutes, half-season slicing, prevention of mixed seasons, roles, paired statistics, goalkeeper tags, identity mismatch, coverage gaps separate minute denominators, late additions to the calendar and gallery coverage. The local private snapshot was checked independently for window totals, transition equality, period slicing and navigation in a DOM simulation. This is a local preview and has no production release authority.
