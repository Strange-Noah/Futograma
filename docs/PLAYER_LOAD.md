# Player match minutes · v1 analysis design

Agreed scope, 2026-12-30. This is a frontend analysis specification. It uses the [read-only snapshot](SNAPSHOT_INTERFACE.md) and leaves the existing published totals and rolling-window contract unchanged.

## Questions and scope

Start with the player, then compare players under the same club. Each fixture supplies an observation time. The comparison asks how much a player had already played before the club made use of them in each competition.

Keep original competition identities and separate league, domestic cup, Champions League and other international club filters. Aggregate them consistently for the target fixture and for the sources of preceding minutes.

| Reporting group | Components |
|---|---|
| Domestic club | Domestic league plus the association's national cup competitions and domestic super cup |
| International club | UEFA Champions League, UEFA Super Cup, FIFA Intercontinental Cup and FIFA Club World Cup (distinct subgroups) |
| National team | Separate history component wherever it applies |

England's domestic cups include the FA Cup, EFL Cup and Community Shield. Include the national cup and domestic super cup of Germany, France, Spain and Italy under their respective associations. Use competition identity to distinguish the UEFA Super Cup from domestic super cups.

Preserve unclassified competitions for review and include their known minutes in total exposure once. Never infer a competition from the player's nationality. National matches contribute to previous workload but do not become club selection decisions.

## Target fixture and prior exposure

1. Group the upcoming club fixture by its competition. Include each player within the dated management scope, including confirmed zero minutes. Derive the opportunity set from covered club fixtures and membership, not just positive appearances. Preserve unknowns and flag uncovered fixtures.
2. Within each observation, split previous player minutes by the competitions in which they were earned. Count each player and canonical match once. Keep the player's full known exposure distinct from the part attributable to this club. Preserve links to prior clubs across transfers and identify missing history.
3. Store minutes in the target game as the outcome. Aggregate previous load and outcomes by player and target competition before pooling players. Report sample sizes and coverage. Never sum overlapping historical windows as season minutes.

## First-pass calculation

Use the preceding 7, 14 and 28 complete calendar days, with the projected match dates from the snapshot. For target day d and length w, include dates from d − w through d − 1. Exclude the target and any later kickoffs. Show known subtotals with coverage and distinguish a confirmed zero from missing evidence. Use all available earlier matches across half-season and season boundaries, including known exposure with former clubs. A half-season determines membership only. Apply reporting filters after building the timeline. If an incoming player's previous minutes are unavailable, retain the observation with known exposure and mark limited coverage. Do not impute minutes or require a waiting period. The existing reference-day totals use a different cutoff. Do not use those totals for the target day or add a post-match load measure. Today's minutes enter the history of subsequent fixtures only.

Carry the same unweighted measures across domestic and international views. Retain accumulated minutes and equivalents per 90, competition splits, minutes per team fixture, share of verified available match time, rolling and peak minutes, short-rest exposure and consecutive heavy use. Only report exact shares or recovery intervals when the required duration or timing data is verified. Keep thresholds explicit. Time decay and composite weighting are deferred.

## Association with minutes in the target fixture

Within a player, club, selected reporting range and target competition group, relate preceding minutes X for each window separately to minutes Y played in the target fixture. Every observation pairs a strictly prior X with its own Y. Use the same summaries in both competition groups. Count verified zeros, report missing cases separately and check variation in both quantities before interpreting a correlation. Defer appearance-minute weighting. The previously considered difference between a Y-weighted and unweighted mean of X equals population covariance(X,Y) divided by mean(Y) on identical observations with positive mean(Y). It measures a rescaled association. Drawing conclusions about rotation intent or capacity requires additional evidence.

Compare the same player's minutes in similar prior-load situations. Report the distribution of minutes including zeros and the number of observations. Matchday selection never determines inclusion. A verified omission, unused substitute or appearance credited with zero minutes each contributes 0. Preserve the factual distinction for auditing. An unresolved appearance or unresolved duration stays unknown. No matchday list is required if independent evidence establishes that the player did not play.

Keep availability separate from minutes. Include injury and suspension zeros in exposure and actual usage. For a tactical interpretation, separate verified unavailability for that fixture, including injury, yellow-card accumulation, other suspension and competition ineligibility. An unexplained absence alone cannot establish voluntary rest. See [rotation analysis](ROTATION_ANALYSIS.md) for the comparison design and coverage checks.
