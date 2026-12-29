# Player minutes and club rotation

Frontend design and exploratory checks · 2026-12-30. Read the [player load specification](PLAYER_LOAD.md) for competition identities, windows and units. The offline implementation has been tested against both deliveries. It has no effect on the deployed site or collection.

## Run the analysis

The [timeline](../web/rotation.mjs) and [statistics](../web/rotation-report.mjs) modules use plain JavaScript. The [offline command](../analysis/run.mjs) reads a directory containing a matched manifest.json and browser.json, the separate historical workload delivery (SQLite user version 1), or both. Test environment was Node 24 and Python 3.14. SQLite input uses the built-in node:sqlite module. Run from the repository root with already authorized local inputs.

```sh
node analysis/run.mjs --data DATA_DIR
node analysis/run.mjs --history HISTORY.sqlite --data DATA_DIR --from 2026-01-01 --through 2026-06-30 --details
python3.14 -B -m unittest discover -s tests/cloud -p test_rotation.py -v
```

The command prints JSON to stdout. Keep output derived from private history private. Use `--club ID` to restrict targets after history has been built. Pass one current export per coverage range and all available earlier periods. The reader checks the browser digest and matching version fields, opens the historical product read-only and records its hash. Verify the product against its authorized delivery before use. It never requests raw source reports.

A browser caller can run the same functions on a verified snapshot in memory. Build the timeline once per verified data change and issue date-filtered reports from that instance. This change leaves the existing Pages entry point and release contract untouched.

```js
import {fromBrowser, timeline} from './rotation.mjs';
import {report} from './rotation-report.mjs';

const series = timeline([fromBrowser(snapshot)]);
const result = report(series, {club: selectedClubId, from, through, details: true});
```

### Time and attribution

- The half-season determines applicable membership. Join consecutive first-team intervals per player and club. Keep the personal timeline across clubs, loans, January, July and any reporting cutoff. Use only known exposure when the previous club is unobserved. A new signing immediately qualifies for observations during the new management interval.
- The same player and canonical fixture in multiple units contributes once. Reject conflicting facts. A historical national appearance can have a second supplementary ID at a transfer. Ignore that copy only when its allocated counterpart agrees on player, projected date, kickoff, ordered teams, levels, competition and minutes. Other ambiguous overlaps raise an error.
- Personal history retains recorded player minutes regardless of target affiliation. Only eligible first-team dates create targets. Preserve missing match participation, missing duration and pending scope separately. No opponent feature or strength adjustment enters the metrics.
- In `--details`, each club has `rows`, `changes` and `depthSeries`. Target dates are inclusive. A transition and a depth window belong to their final fixture. A triple belongs to its middle fixture. All can use adjacent dates from another period. The only use of a later fixture is the explicit paired comparison.
- A window shows known minutes D, I, N and U (unclassified), total, known and unresolved record counts, minutes with other clubs and whether the window starts before the current management spell. No observed history yields a zero known subtotal with known count 0. It does not establish zero exposure. Missing previous-club coverage does not exclude a new arrival. Screen the associations for unresolved prior club opportunities in the current spell and unclassified history.
- For each player, report total prior minutes versus current minutes using descriptive Pearson correlations by target group. Club and combined estimates control for national minutes separately. Rates and shares use fractions. A null coefficient means insufficient variation or failed convergence. Unknown availability never establishes player fitness. A caller with verified evidence can supply the optional second argument to `timeline`, an array of `{club, player, match, status}` with string IDs. Status is one of available, injured, cautions, suspended, ineligible, other_forced or unknown.
- Match calendars are limited to observed sides. A team's share metrics skip a side if a recorded recipient has unknown minutes or the total is zero. Missing player-grid entries remain unknown for player statistics. Individual games with incomplete participation evidence and gaps between supplied datasets still limit interpretation of the observed shares.

### Offline verification on 2026-12-30

The current export reproduced the six-club pilot below. The 24 historical units plus that current export produced 858 club sides and 24,166 dated first-team opportunities. An independent sum over dated player facts agreed for 72,498 windows. Prior periods supplied positive minutes in 140 seven-day, 428 fourteen-day and 1,291 twenty-eight-day windows. Four single-half reports matched the corresponding slices of the full report for player rows, changes and rolling depth. Synthetic cases cover signings with and without prior coverage, date endpoints, omissions, forced absences, separate domains, conflicting facts, degenerate fits and digest mismatch.

## One player per club fixture

Build the grid from the dated first-team management intervals (including injured and loaned-in players) and the club calendar. Exclude dates before entry and after departure or loan out. Keep competition ineligibility as a reason during an active management interval. Attach the canonical player-match fact independently of matchday inclusion.

| Field | Definition |
|---|---|
| Key | Club, player, canonical club fixture |
| Context | Date, dated club management, specific competition, target group D or I |
| Y | Actual minutes, including every confirmed zero. Null while participation or minutes remain unresolved |
| Availability | Verified available, injured, suspended for cautions, other suspension, ineligible, other verified constraint or unknown. Retain reason evidence, applicable dates and competition |
| History | Previous 7, 14 and 28 complete calendar days. For each window keep domestic club, international club and national minutes, their sum, and coverage separately |
| Coverage | Expected grid size, known outcomes, known zero, unknown outcomes, incomplete history and unavailable reason counts by player and competition |

A confirmed absence contributes 0 even when the reason is unknown. A complete, identity-resolved record of all participants may establish nonparticipation. A missing join cannot. Keep a recorded zero-minute appearance distinct from a confirmed nonappearance in the evidence. Do not infer match-specific injury from a management interval. An injury or dismissal during play leaves the minutes unchanged and merits a separate event flag if verified. Apply suspensions only to fixtures where they took effect.

Use three views of the same grid.

1. **Actual use.** All known minutes including forced zeros. Per player and target group show mean minutes per covered fixture, fraction at zero, mean positive minutes, prior exposure and sample sizes. Mean minutes equals the positive fraction times the positive mean when any positive observations exist. Keep all-zero groups at 0 with undefined positive mean.
2. **Potentially discretionary use.** Exclude verified pre-match unavailability from the target sample only. Keep all earlier exposure intact. Show unknown availability separately. Repeat on verified available cases when coverage permits. Do not attribute an unknown absence to a coaching decision.
3. **Uncertainty.** Report missing outcomes and missing prior history separately. Report the effect of plausible alternative assumptions separately from facts. Never store substitute values in the input snapshot.

## Domestic and international comparisons

Use D and I as the two club outcomes. National minutes enter prior exposure and contextual controls only. Report league and national cups separately underneath D, and Champions League and other international club matches underneath I.

For each player compare the distributions of prior load and current minutes. Compare within similar ranges of prior club load and national minutes where both groups have observations. Show how often a player goes to zero and how much they play when positive. Separate a typical competition difference from the association with recent use.

- For adjacent D–I–D fixtures, require both gaps to be 1–6 calendar days and all three Y values to be known for the same managed player. Keep every zero. Show the two differences separately and average B = Y(I) − [Y(D before) + Y(D after)] / 2 over complete triples. The following fixture supplies its own outcome only. Its minutes never enter a prior-load variable for I. Show the league–Champions League–league subset for comparability. A difference may reflect persistent competition roles. Compare with ordinary league fixtures under similar workloads before attributing a dip to preparation or recovery.
- For each window and target group separately, estimate Y in minutes using player-within-club and club-fixture fixed effects, prior club minutes / 90 and prior national minutes / 90. Fit over the selected target dates without automatic half-season splits. The club coefficient is the change in Y associated with an additional 90 recorded club minutes. Keep national minutes separate without adding the same exposure twice. The club-fixture effects absorb common match circumstances. Competition-level intercept differences are not identified in this model. Look for common support and variation. Report sparse groups as descriptive only.
- Repeated players, shared fixtures and overlapping windows limit independent information. Use time-block and leave-one-club-out checks before drawing conclusions. Short panels with lagged minutes can produce negative coefficients even in shuffled data. No coefficient by itself measures intention.

The six-day comparison draws on the [MathSport 2019 proceedings](https://mathsportinternational.com/MathSport2019Proceedings.pdf#page=127). The minute contrasts and calculations here are specific to Futograma.

## Club view

For each club fixture, divide each recipient's recorded minutes by the team's actual recorded total to obtain p. Include minutes outside the first-team grid so that the distribution accounts for all observed recipients. Verify the allocation, report coverage and flag incomplete matches. An absent share in an observed distribution does not turn an unresolved player fixture into a confirmed zero. Never assume a fixed 990 minutes.

- **Change between games.** R = half the sum across players of absolute changes in p between consecutive fixtures. Average over transitions. Split by competition pair. For the non-cup diagnostic drop transitions touching a domestic cup, preserving original adjacency.
- **Realised depth.** Pool minutes over six consecutive fixtures, convert to player shares q and calculate 1 / sum(q²). Average over rolling windows. Also show minutes outside the 11 most used players over the reporting period. Depth describes observed participation. Replacement quality cannot be inferred from minutes.
- **Persistent competition roles.** For each league–Champions League–league triple form the vector d = p(middle) − [p(before) + p(after)] / 2. Compare mean half-sum of absolute d with the half-sum of absolute mean d across triples. The latter is smaller when changes cancel across players over time. These are descriptive differences sensitive to the number of triples.
- **Response to load.** Inspect the within-player associations, changes in zero frequency and positive minutes under both availability screens. Compare which teammates take on minutes and their own prior exposure. A large R may reflect unavailable players, roles or tactics. Keep amount, observed depth and evidence of load-sensitive use separate. Do not publish an overall intent or quality ranking from these data.

## Current-only pilot

The 2026-12-29 [public snapshot](https://strange-noah.github.io/Futograma/data/manifest.json) used for this in-memory pilot had browser SHA-256 `cf6a9d1b9bba0b4417e7540558a8f71e595f8336b47a98d3f36fcd6d7b2a9cc3`. The live link advances. The snapshot does not certify complete first-team or national coverage. No reliable match-by-match availability series was available for a discretionary estimate.

- 150 club fixtures across six teams, including 96 league, 16 domestic cup and 38 international club fixtures. Matches between tracked clubs contribute one observation per side.
- 3,617 dated first-team player fixtures, 3,332 known and 285 unresolved. The 1,053 confirmed zeros include 334 omissions, 709 unused substitutes and 10 used substitutes credited with 0. The known means are 44.06 minutes in D (2,486 of 2,703) and 44.18 in I (846 of 914).
- 36 league–Champions League–league triples, six per team. Arsenal's Viktor Gyökeres averaged 16.3, 69.2, 26.5 minutes (B +47.8). Kai Havertz averaged 73.7, 18.3, 68.8 (B −52.9). Differences use unrounded values.

The pilot kept known Y when every earlier observed fixture of that club in the window had recorded minutes for the player. It used the national minutes on record. This screen cannot certify the completeness of the calendar, prior clubs or national exposure. It retained all forced zeros without an availability filter.

| Days | D observations | D adjusted minutes per +90 | I observations | I adjusted minutes per +90 |
|---|---:|---:|---:|---:|
| 7 | 2,438 | −2.35 | 823 | −2.43 |
| 14 | 2,396 | +0.29 | 815 | +0.68 |
| 28 | 2,334 | −0.54 | 784 | −1.70 |

For seven days the raw slopes were +17.65 and +25.21. Under an illustrative assumption that all 285 unresolved outcomes were zero, including them in both the grid and past exposure changed adjusted slopes to +5.51 and +8.23. This is a sensitivity check only. A second diagnostic shuffled known minutes, including zeros, within player, club and exact competition, then rebuilt preceding club exposure for the same screened rows (300 draws, seed 20261230). The median slopes were −6.00 and −1.33. Shuffling breaks team minute totals and time patterns. These values illustrate instability and do not provide a causal baseline or significance test.

| Club | Games | Mean R | R excluding domestic cup transitions | Six-game depth | Share outside top 11 | Mean triple change | Persistent triple difference |
|---|---:|---:|---:|---:|---:|---:|---:|
| Arsenal | 26 | 37.2% | 31.1% | 17.29 | 31.9% | 33.3% | 19.4% |
| Bayern München | 24 | 34.4% | 33.1% | 16.79 | 33.6% | 30.2% | 15.3% |
| Barcelona | 25 | 32.6% | 31.1% | 16.67 | 31.2% | 27.4% | 10.6% |
| Inter Milan | 24 | 34.3% | 32.5% | 17.23 | 34.2% | 29.1% | 11.3% |
| Manchester City | 27 | 38.9% | 25.6% | 17.16 | 30.6% | 28.1% | 14.2% |
| Paris Saint-Germain | 24 | 37.1% | 35.5% | 17.04 | 33.4% | 35.9% | 20.0% |

Manchester City's seven transitions touching domestic cups averaged 75.1% versus 25.6% for its other 19 transitions. The split illustrates why a single average may mask different competition policies. Recheck coverage, fixture-specific eligibility and stability across more periods before interpreting voluntary rest.
