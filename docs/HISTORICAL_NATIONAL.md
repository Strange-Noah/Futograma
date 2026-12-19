# Historical national evidence policy

## national-graded-v4

Applies only to newly evaluated historical units. Preserve previous acceptances, retained evidence, frozen club populations and original static bundles. Recompute preflight, review dependencies, independent verdict and projection with the same version. Record coverage separately from workload.

* For senior friendlies prefer verified official evidence. Where it is unavailable, one reliable reviewed final matchday report may support partial coverage. Reconcile the fixture, represented side, score, provider identity, complete starter and bench lists and aliases. Never derive a zero, non-selection or unused status from this exception. Uncertain participation, a possible name hit, conflicting facts and missing required minutes remain open. Competitive fixtures retain their full requirements.
* Youth-only history gaps, missing youth calendars and incomplete youth selection evidence are supplementary. A verified age-level scope does not require a complete career or a new external identity mapping. Retain uncertainty and known positive facts. No automatic downgrade based on age alone, no effect on senior signals, verified first-team workload, conflicts or the frozen club population.
* Attribute loans to the effective playing club. Treat incoming loans as ordinary players and exclude the nominal owner over the same interval. Require verified dated playing registration or equivalent evidence. A match proves representation for that date. A scheduled end alone does not prove return. Preserve conflicts between receiving clubs. Recompute on early return and do not duplicate workload.

### Private review input

Use the existing historical-reviewed-reports.json national.extract_folder and optional national.scope_reviews list of SHA-256 tokens. Each token names a private UTF-8 JSON extract with the existing PUBLIC_RENDERED_FACT_LINES_V1 method, unit (club:YYYY/YY-Hn), observed ISO day, source URL and kind. Player reviews also require the exact decimal player string and canonical display name. Preserve original source lines and citations privately. Never round player IDs through floating point.

* TEAM_LEVEL is per unit and provider team, reusable across players. Store provider FotMob, team_id as a positive decimal string, source https://www.fotmob.com/teams/{team_id}/overview (optional team slug), display as the exact team heading ending in U15 through U23, level as that age label and excerpt including the heading on its own line. Supply evidence-backed valid_from and end_exclusive ISO days. Keep dated corroboration in the private archive. An observation date alone does not establish retroactive validity. Use one reviewed binding per team per unit. Leave ambiguous periods open.
* Replay the verified player's FotMob career alongside this extract. Clip each inclusive career span to the unit and require coverage of every overlapping day. Record both digests in coverage.team_levels. Age-only signals are supplementary even when an alternate survey found nothing. Unknown, mixed senior/youth and contradictory signals still require review. No appearance, affiliation, absence or minute value follows from a team heading.
* YOUTH_SCOPE includes the unit start and end_exclusive, representative level and source excerpt identifying the player and level. Use an applicable federation or team record. The extract bounds missing coverage only.
* FRIENDLY_MATCHDAY uses a reviewed WorldFootball match report. Include target_match, team_key, side, date, home, away, score, provider, native FotMob player ID, aliases, official_gap, scope FINAL_MATCHDAY, xi and bench. Preserve the name and one-based source_position within each group. Keep secondary corroboration when available. An announcement or a list of used substitutes cannot stand in for the final roster.

## Archived national-graded-v3

Effective on new isolated historical candidates and future acceptances only. The six earlier acceptances and static snapshots retain their own rules. Never use a coverage grade to establish a football fact.

Use one reliable, identity-bound official report, federation record or provider history when internally consistent. Check ambiguous names, transfers, loans, real selection leads, peers, extra-window matches and contradictions separately. A verified match date does not establish continuous affiliation. Review known opportunities inside the management window. Investigate absent senior activity through dated history and targeted follow-up. A successful investigation with full coverage yields COMPLETE. Reliable facts with bounded coverage yield VERIFIED_FACTS_PARTIAL_COVERAGE. A documented search without an applicable record can yield NO_RECORD_FOUND. Verified exclusions yield NOT_APPLICABLE. Failed, missing, malformed and deferred requests cannot close a search.

An identity-bound youth appearance can stand alone. Missing youth minutes remain null. SUPPLEMENTARY_OBSERVATION retains youth facts without demonstrated first-team management or with missing minutes. Exclude supplemental and non-applicable facts from formal international, total and rolling workload. Preserve all original facts in static evidence and use formal_national_keys for workload. Retain bench, unused, omitted and played statuses separately.

UNINVESTIGATED, MATERIAL_FACT_MISSING and UNRESOLVED_CONFLICT block acceptance. The same proof is recomputed in the read-only verdict. An empty disposition set needs a real executed audit, exact population, fixtures and opportunities, closed mandatory paths, unchanged dependency and review digests. A changed audit candidate must be reconciled by adjudicated row and evidence, then recompiled. Preserve deferred requests for replay. Ordinary export, independent acceptance, static publication and readback are separate gates.

## Archived predecessor rules

# Historical national evidence v2

The graded policy applies to new historical candidates only. Preserve the six previous independent snapshots, receipts and static releases. Production collection is out of scope.

The frozen player, verified external link and applicable club management are separate from national selection. A verified national appearance alone never extends a club interval. Check effective dates, loans and early returns before a club unit can pass. A match-date affiliation has no force on any other day.

A complete official match report can establish several roles in one replay. Verify ordered sides, competition, date, local clock, duration, result and provider identity before use. Distinguish starts, used substitutes, explicitly unused substitutes and complete-sheet absence. A call-up decision is separate. Contradictions and missing positive minutes remain open. The timeline excludes shootouts and added time.

An official youth career history can prove a dated fact with level, competition, ordered sides, score, reliable minutes and a verified player link. The internal observation digest is not a federation match ID. Date-only profiles have an empty legacy UTC field and no canonical time claim. Retain the federation date and precision. Check the profile again during independent review. An age-level partial investigation cannot excuse an uninvestigated senior window.

COMPLETE requires scoped coverage. VERIFIED_FACTS_PARTIAL_COVERAGE and NO_RECORD_FOUND describe limited youth investigation only. A missing document, malformed page or unexecuted search cannot establish either. NOT_APPLICABLE needs evidence for the actual interval. UNRESOLVED_CONFLICT and missing facts block acceptance. Source calendars with unverified local times remain discovery inputs. Keep independent review, original R1–R6 ordering, stability, manifest checks and static readback.

Discovery can follow a season results hub to match IDs and generated report paths. A hub or schedule alone cannot establish a workload. A bracketed annual directory can be used only after ordered sides, status, result, year, pagination and the complete bidirectional match difference have been checked. An unverified timezone remains a hold.

An independently captured set of public factual lines is identified as PUBLIC_RENDERED_FACT_LINES_V1. Its SHA-256 covers the private extract, never the original HTML. The replay checks the origin, exact date of birth against an ID-bound second player page, club spell for youth, the role and the event ledger. Preserve these extracts with the evidence manifest. The group qualifier adapter accepts explicit starts and substitution intervals only. Never assume an unlisted player was unused.

A bounded job may stream already delivered and previously reviewed snapshots through SHA-256 without retaining another disk copy. All archive layers remain checked. The next manifest carries those exact members forward. Full restore remains the default outside autonomous delivery.
