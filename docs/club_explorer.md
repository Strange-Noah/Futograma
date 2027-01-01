# Club explorer

## Pages delivery

Pages uses the exact approved code checkout. The existing transport manifest, pointer and browser contract are verified before upload. The UI only consumes a projection of the English calendar in the same private main checkout as the production pointer. Check the generation, source and archive digests, database metadata, integrity and base row count. The check date also participates in the rendered target when there is no new fixture. Comparison with fresh checkouts before and after delivery covers all three rendered assets as well as the transport.

The production builder packages the club view in index.html, links versioned local JavaScript and CSS, and keeps the existing public manifest and browser endpoint intact. No database, source URLs, credentials, raw observations, private editorial files or full offline HTML are copied to the site. The public projection omits unused development records and national match details. National dates and minutes are kept for pre-match context.

The reviewed outfield exclusions and optional example pairs are a small frontend index at web/explore/positions.json. Generate the keys with ops.cloud.club_pages.position_key using the canonical string player ID. Review a new goalkeeper before adding their key. A match without one recognized starting goalkeeper is excluded from team shares and adjacent comparisons. Verify the coverage notices after roster changes. A missing example should leave both selectors usable.

To revert, restore the previous reviewed Pages pin and its exact matching approval, then verify the pinned frontend against the current transport before the next deployment. No collector change is required.

## Offline verification

Use the single authorized private database archive from Futograma-data main at `database/Futograma.sqlite.gz`. Resolve its revision and digest first. No earlier delivery, evidence directory, collector or network call is required. The builder reads the archive in memory with Python 3.12+ and SQLite deserialize support. It rejects a mismatch with the supplied digest and refuses to replace existing output.

```sh
python3 -B analysis/club_explorer.py "$ARCHIVE" "$NEW_PRIVATE_HTML" --sha256 "$ARCHIVE_SHA256" --keepers "$PRIVATE_TAGS" --pairs "$PRIVATE_PAIRS"
python3 -B -m unittest discover -s tests/cloud -p test_club_explorer.py -v
```

Keep the generated page and plots private. The page contains a calendar projection and data version. It opens offline. Rebuild from a new verified archive to refresh it. The files under `web/explore` are source templates. Pages, production pins and daily jobs are unchanged.

## Club-first interface

All clubs use the same HTML, CSS and JavaScript. The only per-club inputs are database records and optional reviewed frontend annotations. Do not branch on club names or player identities. The page embeds native tables, buttons and labelled inline SVG elements. It needs no images, external scripts, fonts or runtime requests. Keep the HTML with its owner. It is not an approved public data transport.

- The first visit opens the first club in alphabetical order and the most recent half with games. If browser storage is available, later visits recall the last club and reporting period. An explicit URL fragment takes priority. For a local file, a copied link works only with the same file path and version.
- Choose a July–June season, one of its half-seasons, or the entire season when both halves have data. Compute full-season shares and ranks from the fixtures, never by averaging two halves. Preserve context across January for pre-match history, adjacent pairs and triples.
- **Club overview** shows player workload, league versus Champions League allocation and the active comparison. Filter names, sort individual columns and switch the competition columns between minutes, shares, starts and start rates. The table and scatter share the same player keys. Select players by name or marker. Use the comparison controls to override a suggested pairing.
- **Player profile** separates minutes, rank, starts, substitute appearances and recorded zeros by competition. Select a rank to return to the roster. Peaks use the highest observed minutes before a positive-minute appearance in the selected period for each of 7, 14 and 28 days. They exclude the upcoming fixture, empty and incomplete windows. Break ties by earliest date. Include known national and previous-club exposure. Unobserved history can bias exposure downwards. Peak dates open the matching row. Match records and the exploratory start-rate bins start collapsed.
- **Player comparison** supports two different outfield players from the selected team. Each side has its own denominators for the overall summary. Joint starts use only games with both managed records and known minutes. The optional restriction also removes documented constraints and inferred injury for either player. The four mutually exclusive cells total the joint sample. Unknown reasons with a recorded zero remain in that sample. The match log retains the other matches for context. Two players can start together regardless of their usual position.
- **Rotation** leads with three consecutive games. Count outfield players starting both outside games but not the middle game. Require all lineups, one to six days on each side, no domestic cup and the same season. Assign to the middle date. Retain zeros, including triples with no common starters. Select a point for the players, statuses and minutes. Long absences prevent a third start. The observed distribution cannot measure the full effect of injuries or establish coaching intent. The adjacent two-game distribution is collapsed and colors domestic cup pairs separately. It has no interval cutoff.
- **Compare clubs** shares axes across the selected teams in each small-multiple view. Click club names, players, preset lines and match windows for details. The optional half-to-half scatter draws a line between separate estimates for each club, from a hollow first-half point to a solid second-half point. Never join seasons. Selecting a point opens that club and half. The Back button restores previous filters, scroll position, search and selection when the browser supports history state.

## Reading the figures

- Exclude goalkeepers throughout. Personal totals use known observations. The share denominator is the sum of outfield minutes in complete team fixtures, including matchday call-ups. The roster and individual start rates exclude documented constraints and inferred injuries. The historical role classifier in the analysis model has its own definition and is not used for these displayed rates. Unknown minutes and missing membership are distinct from confirmed zeros.
- Separate league, domestic cups including domestic super cups, Champions League and other international club competitions. National appearances contribute to exposure only. The allocation scatter compares a player's league share L and Champions League share U against the respective team totals. Plot (L + U) / 2 and U − L in percentage points. Include players used in only one competition. The allocation distance is one half of the sum of absolute differences across players. Membership, injuries and small samples can all affect these shares.
- The club scatter excludes domestic cups from both axes. Recompute the ten players with most minutes after filtering. Plot the share outside the top ten against the mean number of starters in the second lineup who did not start in the first. Assign adjacent pairs to the second fixture, without bridging a cup or incomplete lineup. Other club tournaments remain in scope.
- The concentration curve removes domestic cups. At ranks one through 22, subtract the pointwise median of **all covered clubs for the period** from each cumulative minute share. Selecting different clubs must not alter this baseline. Click a point for its contributors. The all-competition distribution is shown separately.

## Optional local league comparison

```sh
node analysis/load_contrasts.js "$NEW_PRIVATE_HTML" "$SEASON_START_YEAR"
```

Compare two league appearances or opportunities for the same outfield player, club and half-season. Require the same number of club fixtures in the preceding 14 days (at least one) and the same interval since the last club fixture. Require complete managed minutes for those fixtures and both targets, with no documented constraint or inferred injury at either target. The stricter check also excludes these constraints in the prior club fixtures. Unexplained omissions with recorded zeros remain.

For observed 14-day minute gaps of at least 60, 90 and 120 minutes, report high minus low start rates in percentage points and high minus low current minutes. Average eligible pairs within each player and club, then weight those player-club means equally. A fixture may occur in multiple pairs. The resulting contrasts describe a selected sample. They cannot separate coaching decisions from changes in roles, health or other circumstances.

## Same-position examples

The optional private JSON file supplied via `--pairs` is an array. Each item has a `club` ID string, integer start year `season`, a common position label `role`, an HTTPS `source` and a `players` array of two objects with exact `id` and `name` strings. Review by regular position using published profiles or team coverage. Keep both player IDs in a fixed order across halves. The builder validates team and player identities, strips source links and omits unavailable pairings from the rendered comparison. No player or club IDs are encoded in the templates. This frontend annotation leaves the single database handoff unchanged.

## Goalkeeper labels

Keep the reviewed GK map with the private frontend preview. The database remains the sole backend handoff. The local frontend metadata records a regular position per canonical player key, shared across teams and seasons. It does not modify membership or match facts.

Use a JSON object with schema `futograma-gk-v1`, a `reviewed` date and a `players` object keyed by the exact player key as a string. Each entry supplies `name`, `position` equal to `GK` and an HTTPS `source` profile. Verify new goalkeeper identities and changed names against the profile before refreshing the file. Retain non-senior and unused goalkeepers in the private review file. The generated preview omits source links. Review new identities, including non-starters, before each refresh.

Renormalize outfield minutes within each game. Exclude players by their regular position throughout their career. A starting XI without exactly one identified GK or with an incomplete starter count creates a gap in team share metrics. Do not reconnect across a gap. Preserve recorded player minutes.

## Verification

Synthetic tests cover archive integrity, safe embedding, goalkeeper identities, incomplete games, transfers, national exposure, cross-half context, per-competition denominators and both joint-start samples. For a release review, exercise all covered teams and periods, including empty competition groups, duplicate selections, player links, match drilldowns, the half-season overlay and navigation back to a filtered roster. Check a narrow and a wide browser viewport separately. An offline preview does not grant production release authority.
