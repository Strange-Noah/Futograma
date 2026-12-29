# Player match minutes · v1 analysis design

Agreed scope, 2026-12-30. This is a frontend analysis specification. It uses the [read-only snapshot](SNAPSHOT_INTERFACE.md) and leaves the existing published totals and rolling-window contract unchanged.

## Questions and scope

Start with the player, then compare players under the same club. Each fixture supplies an observation time. The comparison asks how much a player had already played before the club made use of them in each competition.

Keep the original competition and team identity alongside each reporting group. Apply the agreed Super Cup rule to all Super Cups, including the UEFA Super Cup, as a reporting convention. Keep a separate Champions League filter within international club fixtures.

| Reporting group | Components |
|---|---|
| Domestic club | League plus domestic cups, including Super Cups and equivalent shields |
| International club | Champions League and Intercontinental Cup |
| National team | Separate history component wherever it applies |

Preserve unclassified competitions for review and include their known minutes in total exposure once. Never infer a competition from the player's nationality. National matches contribute to previous workload but do not become club selection decisions.

## Two independent dimensions

1. Group the upcoming club fixture by its competition. Include each player within the dated management scope, including confirmed zero minutes. Derive the opportunity set from covered club fixtures and membership, not just positive appearances. Preserve unknowns and flag uncovered fixtures.
2. Within each observation, split previous player minutes by the competitions in which they were earned. Count each player and canonical match once. Keep the player's full known exposure distinct from the part attributable to this club. Preserve links to prior clubs across transfers and identify missing history.
3. Store minutes in the target game as the outcome. Aggregate previous load and outcomes by player and target competition before pooling players. Report sample sizes and coverage. Never sum overlapping historical windows as season minutes.

## First-pass calculation

Use the preceding 7, 14 and 28 complete calendar days, with the projected match dates from the snapshot. For target day d and length w, include dates from d − w through d − 1. Exclude the target and any later kickoffs. Show known subtotals with coverage and distinguish a confirmed zero from missing evidence. Cross half-season boundaries when the data permits. The ordinary as-of display still includes its reference day.

Carry the same unweighted measures across domestic and international views. Retain accumulated minutes and equivalents per 90, competition splits, minutes per team fixture, share of verified available match time, rolling and peak minutes, short-rest exposure and consecutive heavy use. Only report exact shares or recovery intervals when the required duration or timing data is verified. Keep thresholds explicit. Time decay and composite weighting are deferred.

Compare the same player's minutes in similar prior-load situations. Report the distribution of minutes including zeros and the number of observations. Separately examine confirmed non-use among named substitutes. A recorded zero can also describe a player omitted from a squad or a brief substitute appearance. Minute patterns alone cannot identify voluntary rest, medical availability or the quality of alternatives.
