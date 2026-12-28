- source_spec: none
  summary: Port the reconstructed scoring engine to Dart (mobile/lib/engine/scoring.dart, mobile/test/engine/scoring_test.dart) and rebuild mobile/lib/screens/race_config_screen.dart.
  evidence: Split from the corrupted-files reconstruction intent — backend (Python) and mobile (Dart) are independently shippable layers; the Dart port should follow once the Python engine is validated and stable, per cahier_des_charges_app_mobile.md section 5.2.

- source_spec: `_bmad-output/implementation-artifacts/spec-restore-backend-scoring-engine.md`
  summary: HIGH IMPACT — backend/app/api/routes_analyse.py line 49 (`resultats=[horse.__dict__ for horse in results]`) leaks virtual-outsider placeholders (`num_pmu=None`, `nom="Outsider virtuel"`) into the `/analyse` API response whenever `nb_partants_course` exceeds the number of horses submitted — the common case for that feature. It should filter to real horses only (e.g. `results[:len(horses)]` or `num_pmu is not None`), mirroring how the same file already slices correctly for `build_combinaisons` on the line just above.
  evidence: Verification-gap review of the scoring-engine restoration surfaced this. routes_analyse.py is intact/untouched by this story (pre-existing bug, not introduced by the reconstruction) but was unreachable while scoring.py was corrupted — now that scoring.py works, the bug is live and would show fabricated horses to real bettors via the mobile app.
  resolved: Fixed directly on user request (commit following spec-restore-backend-scoring-engine.md's completion) — routes_analyse.py now filters `resultats` to `horse.num_pmu is not None`, with a regression test in backend/tests/test_routes_analyse.py.

- source_spec: `_bmad-output/implementation-artifacts/spec-restore-backend-scoring-engine.md`
  summary: backend/app/engine/combinatoire.py has zero test coverage (no test file imports or calls it, directly or via the route).
  evidence: Verification-gap review noted this; combinatoire.py was intact before this story and untouched by it — pre-existing gap, not caused by the scoring-engine restoration.
  resolved: Fixed via spec-combinatoire-test-coverage.md — 17 tests added in backend/tests/test_combinatoire.py, reviewed and committed (a9a93c1), pushed.

- source_spec: `_bmad-output/implementation-artifacts/spec-restore-backend-scoring-engine.md`
  summary: `analyse_course`'s `params` dict is merged over `DEFAULT_PARAMETERS` with no key validation — a mistyped key is silently dropped, and hostile/malformed values (negative `shrink`, `age_min > age_max`) can crash the request or silently produce wrong scores.
  evidence: Blind-hunter and edge-case-hunter reviews both flagged this class of issue. Not in scope for a faithful port of the reference engine (neither the JS prototypes nor the cahier des charges validate params) — worth a dedicated input-validation pass (e.g. a Pydantic model for `params` at the API boundary) if it ever matters in practice.

- source_spec: `_bmad-output/planning-artifacts/architecture/architecture-prediction-hyppique-2026-09-04/ARCHITECTURE-SPINE.md`
  summary: HIGH IMPACT — backend/app/api/routes_analyse.py's `/analyse` endpoint ships `resultats=[horse.__dict__ for horse in results]` typed as a bare `List[Dict]`, bypassing the already-defined `HorseOut` Pydantic schema entirely (AnalyseOut.resultats never validates against it). Should construct `HorseOut(...)` (or `.model_validate()`) per horse instead of dumping the dataclass `__dict__` raw.
  evidence: Adversarial review of the architecture spine (AD-4) surfaced this as a live inconsistency, not hypothetical — two future spine-compliant stories could each "fix" this differently (one extends via `__dict__`, one enforces `HorseOut` strictly) and ship incompatible payloads. routes_analyse.py is intact/pre-existing, not touched by the scoring-engine restoration story.
  resolved: Fixed via spec-1-3-typed-analyse-response.md — AnalyseOut.resultats is now List[HorseOut], built via HorseOut.model_validate(horse) (from_attributes on the model itself per code review). Regression tests assert the exact field set, correct per-horse value mapping, the all-filtered-out edge case, and Optional-field-None propagation. 60/60 backend tests pass.

- source_spec: `_bmad-output/planning-artifacts/architecture/architecture-prediction-hyppique-2026-09-04/ARCHITECTURE-SPINE.md`
  summary: Mobile side is missing a `niveauCoefficient()`-equivalent lookup (it has `terrainCoefficient()` but nothing for niveau labels), and both backend and mobile currently collapse "genuinely missing" and "unrecognized label" into the same neutral coefficient with no distinguishing log/signal (AD-5).
  evidence: Adversarial review of the architecture spine surfaced this — the two cases are indistinguishable today in logs or the UI's "terrain inconnu" counter (cahier backend §7.5, PRD FR-5), which could hide real data-quality problems (a typo'd label silently treated as "unknown, that's fine" instead of flagged).

- source_spec: `_bmad-output/implementation-artifacts/spec-1-1-engine-cases-fixture.md`
  summary: `fixtures/engine_cases.json`'s assertion DSL has no tolerance-based float equality type (`field_equals` is only ever used with an integer field today) and no formal JSON schema/README documenting the case format — both real gaps for a file explicitly meant to be a cross-language (Python + future Dart) contract, but not needed by any of the 6 current cases.
  evidence: Blind-hunter review of Story 1.1. Deliberately out of scope for a mechanical extraction of already-passing tests — revisit when a future fixture case actually needs float-tolerance equality, or when the Dart consumer (blocked — see the mobile Dart-port entry above) is finally built and a schema becomes worth enforcing mechanically.

- source_spec: `_bmad-output/implementation-artifacts/spec-1-1-engine-cases-fixture.md`
  summary: The assertion DSL's `params`/`mode_recence` override plumbing in `_run_fixture_case` is unexercised — none of the 6 current fixture cases sets a non-default `params` or `mode_recence`, even though the schema supports both.
  evidence: Blind-hunter + edge-case-hunter review of Story 1.1. Not a bug (nothing currently relies on the untested path producing a specific result), just unused optional capability — worth a case exercising it once a future story's test actually needs a non-default parameter or récence mode.

- source_spec: `_bmad-output/implementation-artifacts/spec-1-2-engine-constants-fixture.md`
  summary: `fixtures/engine_cases.json`'s loader (Story 1.1) still raises a bare `KeyError`/crashes the whole test module on a missing/invalid fixture file or a fixture case missing a required key — the same class of fragility Story 1.2's review caught and fixed for `engine_constants.json`'s loader, but fixing it in `engine_cases.json`/its consuming tests would have meant touching Story 1.1's already-frozen code, out of bounds for this story.
  evidence: Blind-hunter + edge-case-hunter review of Story 1.2, generalized to the sibling fixture. Low real risk (a malformed fixture file is a local dev-time mistake, not a production path), but worth a small consistency pass once both fixtures are touched by the same future story.

- source_spec: `_bmad-output/implementation-artifacts/spec-1-2-engine-constants-fixture.md`
  summary: The "mobile engine is corrupted/blocked" fact is now duplicated independently across 3 files (`fixtures/engine_cases.json`'s `$comment`, `fixtures/engine_constants.json`'s `$comment`, and this file) — each will need separate updating once the mobile engine is actually reconstructed, which is itself a drift risk despite AD-2 existing specifically to prevent drift elsewhere.
  evidence: Blind-hunter review of Story 1.2. Minor documentation hygiene, not a functional gap — worth centralizing (e.g. both fixture `$comment`s referencing this file by path instead of repeating the claim) whenever either fixture is next touched.

- source_spec: `_bmad-output/implementation-artifacts/spec-1-2-engine-constants-fixture.md`
  summary: `constants.py`'s `terrain_coefficient(label)` function (the actual runtime consumer of `TERRAIN_COEFFICIENTS_GRASS`/`_PSF`) has no direct unit test anywhere in the backend suite — Story 1.2 only validates the raw tables match the fixture, never that the lookup function built on top of them still resolves a label correctly.
  evidence: Blind-hunter review of Story 1.2. Pre-existing gap (the function predates this story), not introduced by it — worth a small dedicated test once someone is next in this file.

- source_spec: `_bmad-output/implementation-artifacts/spec-1-3-typed-analyse-response.md`
  summary: `/analyse`'s `course_id` branch (the `repository.get_horses_for_course` path) is untested — all of test_routes_analyse.py's tests post a manual `chevaux` list, so the `HorseOut.model_validate(horse)` fix (and the response typing generally) is unverified for the DB-backed code path, which shares the exact same construction line.
  evidence: Blind-hunter review of Story 1.3. Requires standing up a course + participations in the temp-db (pattern already established in test_main.py) — more setup than this bugfix story's scope; worth a dedicated test once a story next touches the course_id path.
  resolved: Partially — Story 2.1 adds direct repository-level coverage of `get_horses_for_course`'s field mapping (the exact data that would flow through the `course_id` branch). Still open: no test posts `{"course_id": N}` to the live `/analyse` endpoint itself end-to-end.

- source_spec: `_bmad-output/implementation-artifacts/spec-1-3-typed-analyse-response.md`
  summary: No mechanical test ties `HorseOut`'s field set to `HorseAnalysis`'s field set (e.g. `dataclasses.fields(HorseAnalysis)` minus known-internal names vs. `HorseOut.model_fields`) — the exact class of bug just fixed (a schema silently drifting from the dataclass it mirrors) could recur with nothing catching it mechanically, only another manual code review.
  evidence: Blind-hunter review of Story 1.3. A real hardening opportunity but adds meaningful complexity (deciding which HorseAnalysis fields are "intentionally internal" vs. "forgot to expose") — worth it once HorseAnalysis gains a field for the first time post-fix, as a concrete trigger to build the check against.

- source_spec: `_bmad-output/implementation-artifacts/spec-1-3-typed-analyse-response.md`
  summary: `/analyse` has no error handling around `HorseOut.model_validate(horse)` — if a `HorseAnalysis` ever violated `HorseOut`'s types (a bug elsewhere), the route would now surface a raw, unhandled `pydantic.ValidationError` as a 500 rather than a controlled error response.
  evidence: Edge-case-hunter review of Story 1.3. A behavior change introduced by fixing AD-4 (the old `.__dict__` dump could never fail this way) — low likelihood since it requires an upstream engine bug, but worth a `try/except` -> clean `HTTPException(500, ...)` wrapper if `/analyse` ever gets broader hardening attention.

- source_spec: `_bmad-output/implementation-artifacts/spec-1-4-validate-engine-params.md`
  summary: `EngineParamsIn`'s bounds have no upper ceiling on `coef_inedit`, `bankroll`, `malus_incident`, or `sensibilite_poids` — an absurd but technically-valid value (e.g. `coef_inedit=1000`, `bankroll=1e12`) is accepted and silently produces an equally absurd score/mise, no guardrail. Also: `Field`s lack `description=` metadata for the auto-generated OpenAPI docs, and `AnalyseIn`/`HorseIn`/`PerformanceIn` still don't set `extra="forbid"` — a typo'd top-level field (e.g. `distence`) is silently ignored while the identical mistake inside `params` is now caught, an inconsistency in the fix's reach.
  evidence: Blind-hunter + edge-case-hunter review of Story 1.4. `contraste`'s ceiling was fixed now (real overflow risk, cheap fix) — the others are "implausible input produces implausible output," not a crash or silent corruption of a different field, so left for a future dedicated hardening pass rather than expanding this story's scope further.

- source_spec: `_bmad-output/implementation-artifacts/spec-1-4-validate-engine-params.md`
  summary: No test covers `params: {}` (explicit empty object) vs. omitting `params` entirely — both should behave identically (all defaults) but the equivalence isn't verified; no test covers a non-numeric value inside `params` (e.g. `{"shrink": "abc"}`) to lock in Pydantic's coercion/rejection behavior; no test asserts the actual error-message content of a 422 response (only the status code).
  evidence: Blind-hunter + verification-gap review of Story 1.4. None are false-pass risks (a real regression would still fail loudly, just without a test naming it precisely) — lower priority than the bound-coverage and partial-override gaps that were fixed directly.

- source_spec: `_bmad-output/implementation-artifacts/spec-2-1-repository-test-coverage.md`
  summary: PRODUCT-RELEVANT, not just a test gap — `terrain` and `niveau` are currently never written to a non-NULL/non-None value by ANY real ingestion path in the codebase. `repository.save_historique` hardcodes `terrain=None`; `repository.ajouter_performance_historique_backfill` hardcodes `terrain=None`; `pmu_client.PerformancePassee` (the daily-ingestion dataclass) has no `terrain` field at all — `get_historique` never extracts one from the PMU API response; `repository.get_horses_for_course` hardcodes `niveau=None` on every `Performance` it builds. Consequence: the terrain-coefficient and niveau-coefficient adjustments in `scoring.py`'s `compute_note` are currently INERT for any course sourced through real ingestion — `c_terr` and `c_niv` are always neutral (1.0) in production today, regardless of the actual terrain/niveau of a race.
  evidence: Verification-gap review of Story 2.1 — surfaced because the new `get_horses_for_course` test had to insert `PerformanceHistorique` rows directly via the ORM (bypassing `repository.py`'s own write methods entirely) to exercise a non-null `terrain` at all, since no code path produces one. This goes beyond the already-documented "terrain sometimes missing from PMU" limitation (cahier backend §10) — it's currently "terrain/niveau are ALWAYS missing via ingestion," a materially stronger statement. Niveau-from-allocation derivation (cahier backend §7.2, PRD Open Question 5) is the known plan to eventually populate niveau; terrain has no such plan yet (cahier backend §10 concluded no free/reliable backfill source exists). Not fixed here — this is a data-sourcing gap, not a `repository.py` bug, and touches the ingestion pipeline (Epic 2's own remaining stories) more than this test-coverage story.

- source_spec: `_bmad-output/implementation-artifacts/spec-2-1-repository-test-coverage.md`
  summary: Several `repository.py` branches remain untested after Story 2.1's core-behavior pass: `get_cheval_by_id` (never called by any test); `update_resultats`'s `arrivee_definitive=False` path and its "partant not present" skip branch; `save_historique`/`ajouter_performance_historique_backfill` called with multiple performances for one horse in a single call; `save_partants`/`ajouter_performance_historique_backfill` writing fields beyond the one or two asserted per test (driver, entraineur, poids, incident, discipline, distance, nb_participants); calling repository methods with a nonexistent course/course_id (would raise a bare AttributeError — currently only ever called after routes already validate existence, so low real risk).
  evidence: Blind-hunter + edge-case-hunter review of Story 2.1. The highest-value gaps (HorseAnalysis field mapping, cross-course horse identity, hippodrome scoping, empty/multi-result set coverage, upsert field completeness, `save_historique`'s orphaned-`num_pmu` skip branch) were fixed directly during this story's review; these remaining ones are lower-value/narrower branches worth a follow-up pass rather than expanding this story further.

- source_spec: `_bmad-output/implementation-artifacts/spec-2-2-ingest-daily-test-coverage.md`
  summary: PRODUCT-RELEVANT, not just a test gap — `pmu_client.get_programme` is called with NO try/except guard in both `ingest_programme_du_jour` (ingest_daily.py:13) and `ingest_resultats_veille` (ingest_daily.py:40), unlike every other PMU call in the same functions (`get_participants`/`get_historique`, both explicitly guarded). A single flaky/failed programme fetch for one date — e.g. a PMU API hiccup on `today+1` — propagates uncaught out of `ingest_programme_du_jour`, aborts `run()` entirely, and skips every later step including `ingest_resultats_veille` for yesterday. That means a single bad day can silently prevent the previous day's results from ever being finalized in that run, with only whatever cron-level error alerting exists (none observed in this codebase) as a safety net.
  evidence: Blind-hunter + edge-case-hunter review of Story 2.2, independently, both flagged the same asymmetry. Not fixed here — `ingest_daily.py` is read-only this story (pure test-coverage addition); this is a real resilience gap in the job itself, worth a dedicated fix (wrap both `get_programme` calls in their own try/except, matching the pattern already used for `get_participants`) in a follow-up story, not a test.

- source_spec: `_bmad-output/implementation-artifacts/spec-2-2-ingest-daily-test-coverage.md`
  summary: Lower-priority test gaps left open after Story 2.2's review: no test uses `caplog`/a patched logger to confirm the two swallowed-exception paths actually call `logger.exception` (only the swallow-and-continue side effect is verified); Test 2's failure scenario (course 1 fails, course 2 succeeds) is the mirror image of the frozen spec's I/O matrix wording (course 2 of 2 fails) — functionally equivalent, not literally matching; no test exercises `ingest_resultats_veille` with an unfinalized course dated exactly `today` (i.e. `veille + 1`) to directly prove the strict `<` cutoff at the job-call-site level (trusted via Story 2.1's repository-level coverage of `get_unfinalized_courses_before` instead); the temp-SQLite fixture's cleanup is best-effort or `Repository` never explicitly disposes its SQLAlchemy engine (same class of finding as Story 2.1, not new).
  evidence: Blind-hunter review of Story 2.2. None are false-pass risks for the behaviors this story targets — the higher-value gaps (numero_reunion-only match, multi-date programme caching, the numero_reunion/numero_course XOR-None branch, the get_historique-specific failure path, run()'s default days_ahead) were fixed directly during this story's review.

- source_spec: `_bmad-output/implementation-artifacts/spec-2-3-backfill-historique-test-coverage.md`
  summary: PRODUCT-RELEVANT, not just a test gap — same class of finding as Story 2.2's unguarded `get_programme`. In both `backfill_plage` (backfill_historique.py:44-64) and `backfill_cheval_par_hippodromes_connus` (backfill_historique.py:102-118), only the `open_pmu_client.get_arrivees` fetch is wrapped in try/except; the persistence loop that follows (iterating `arrivee.chevaux` and calling `repository.ajouter_performance_historique_backfill`) is NOT guarded. A single persistence-layer exception (DB error, unexpected type) on one day/hippodrome propagates uncaught out of the whole function, aborting a potentially multi-month/multi-year backfill run entirely instead of skipping just that day/hippodrome — the opposite of the documented "un jour/hippodrome en échec est avalé, la boucle continue" resilience the fetch-layer guard already provides.
  evidence: Edge-case-hunter review of Story 2.3, findings #6/#7. Not fixed here — `backfill_historique.py` is read-only this story; worth the same follow-up fix as Story 2.2's `get_programme` finding (wrap the persistence loop in its own try/except per iteration), ideally in the same follow-up pass since both are instances of the identical asymmetry pattern across Epic 2's three jobs/repository call sites.

- source_spec: `_bmad-output/implementation-artifacts/spec-2-3-backfill-historique-test-coverage.md`
  summary: PRODUCT-RELEVANT — `backfill_cheval_par_hippodromes_connus` persists `date_course=arrivee.date` (backfill_historique.py:108), the network-derived, parseable-as-`None` date (`open_pmu_client._parse_date_brute` returns `None` when the response's `date` field is missing or unparsable). Unlike `backfill_plage` (which always persists the loop's own guaranteed-non-null `jour`), a `None` `date_course` here defeats the deduplication this job relies on: SQLite's unique index on `(cheval_id, date_course, hippodrome)` treats every `NULL` as distinct from every other `NULL`, so `on_conflict_do_nothing` never fires — repeated calls for the same cheval/hippodrome combo where date parsing failed would insert duplicate `PerformanceHistorique` rows indefinitely instead of being deduplicated, inflating `total_ajoutees` and the stored history.
  evidence: Edge-case-hunter review of Story 2.3, finding #8, cross-referenced against `open_pmu_client._parse_date_brute` (returns `None` on missing/unparsable date) and the unique-index NULL-semantics comment already present in `repository.py`. Not fixed here (read-only story) — worth a dedicated fix (skip persisting a row when `arrivee.date is None`, with a log warning) in a follow-up story.

- source_spec: `_bmad-output/implementation-artifacts/spec-2-3-backfill-historique-test-coverage.md`
  summary: Lower-priority test gaps left open after Story 2.3's review: `main()`'s CLI validation (`--date-fin >= --date-debut`, argparse wiring) has zero test coverage, consistent with `ingest_daily.py`'s `main()` also being untested in Story 2.2; no test exercises an `Arrivee` with an empty `chevaux` list mixed into a non-empty response; no test covers a `cheval` filter matching zero horses across an entire multi-day range (only within a single day); no test covers the same cheval name appearing twice within one `Arrivee`'s `chevaux` (an intra-response duplicate, as opposed to the cross-call duplicate already covered); no test uses `caplog` to confirm `logger.exception` is actually called on the swallowed-exception paths (same class of gap as Story 2.2).
  evidence: Blind-hunter + edge-case-hunter review of Story 2.3. The highest-value gap (pass-through field mapping to the persisted row, confirmed as a genuine verification gap by all 3 lenses independently) plus two cheap-to-close edge cases (`date_fin < date_debut` called directly, empty `hippodromes` list) were fixed directly during this story's review; these remaining ones are lower-value/narrower branches.

- source_spec: `_bmad-output/implementation-artifacts/spec-3-3-transparency-indicators.md`
  summary: The régularité gradient ("Très régulier"/"Régulier"/"Moyen"/"Irrégulier", `EXPERIENCE.md`/`DESIGN.md` `regularity-indicator`) is still not implemented. Its formula is not defined anywhere available (cahier des charges, the two HTML prototypes, or the backend engine) — only the three FR-4 transparency labels ("🐎 Inédit"/"Données non saisies"/"Historique court (N)") have a defined source of truth, now centralized in `mobile/lib/widgets/transparency_label.dart`. `results_screen.dart`'s old private `_regularite()` fabricated a "Régulier" label for any horse with `nbPerfs >= 3` — that behavior was removed (not replaced) by this story per its explicit "Never" boundary; full-history horses now render no badge at all ("silence = signal", `EXPERIENCE.md` State Patterns).
  evidence: spec-3-3-transparency-indicators.md, "Never" boundary: "Do not implement the régularité gradient ... its formula is not defined anywhere ... log it to deferred-work.md instead of guessing." Needs the actual scoring formula (presumably derived from variance/consistency of past `rang` or `note` across `recenceStd` window) defined by a human or a future spec before implementation — worth a dedicated story once that formula exists in the cahier, backend, or is explicitly specified by a stakeholder.

- source_spec: `_bmad-output/implementation-artifacts/spec-3-3-mandatory-recalc-on-removal.md`
  summary: PRODUCT-RELEVANT — only horse-roster mutations (add/edit/remove) mark `resultsProvider` stale; changing the target race's terrain/niveau/distance (`race_config_screen.dart`) or any engine parameter (bankroll, Kelly fraction, récence mode, etc. in `settings_screen.dart`) after a calculation leaves `isStale` at `false`, so the results screen keeps showing a ranking computed against inputs that no longer match the current config, with no visual signal at all — the exact "silently obsolete" failure mode FR-6 exists to prevent, just on a different trigger than the one this story scoped.
  evidence: Blind-hunter review of spec-3-3-mandatory-recalc-on-removal.md. Deliberately out of this story's scope (title and Code Map are explicitly "when the horse roster changes"; `race_config_screen.dart`/`settings_screen.dart` aren't in its Code Map) — worth a follow-up story extending the same `markStale()` mechanism to `raceConfigProvider`/`engineParamsProvider` mutations.

- source_spec: `_bmad-output/implementation-artifacts/spec-3-3-mandatory-recalc-on-removal.md`
  summary: `AnalyseResult` (`mobile/lib/providers/results_provider.dart`) has no `copyWith` — both `calculer()` and `markStale()` reconstruct it via positional constructor args, repeating all fields by hand. Not a bug today (both call sites are correct and tested), but if a field is ever added or reordered, nothing forces `markStale()` to keep carrying it forward correctly — silent, easy-to-miss drift risk.
  evidence: Blind-hunter review of spec-3-3-mandatory-recalc-on-removal.md. Low priority (cosmetic today) — worth adding a `copyWith` the next time `AnalyseResult` gains a field, as a concrete trigger.

- source_spec: `_bmad-output/implementation-artifacts/spec-3-3-mandatory-recalc-on-removal.md`
  summary: The stale-result banner on `results_screen.dart` is purely visual (color + icon + text) with no `Semantics(liveRegion: true, ...)` or equivalent — a screen-reader user isn't proactively notified that the displayed ranking just became stale, only a sighted user scanning the screen would notice.
  evidence: Blind-hunter review of spec-3-3-mandatory-recalc-on-removal.md. Consistent with the epic's accessibility floor (EXPERIENCE.md/DESIGN.md: "no signal carried by color alone") but not explicitly required by FR-6 or this story's frozen intent — worth a dedicated accessibility pass across all of Résultats' state signals (also covers the FR-4 transparency badges), not just this one banner.
  resolved: Fixed via spec-3-8-stale-header-and-a11y.md — banner wrapped in `Semantics(liveRegion: true, container: true)`, regression test asserts `flagsCollection.isLiveRegion`. The broader pass across FR-4 transparency badges is still open.

- source_spec: `_bmad-output/implementation-artifacts/spec-3-3-mandatory-recalc-on-removal.md`
  summary: While a result is stale, the race-info summary card above the ranking (`'${result.resultats.length} partants...'` in `results_screen.dart`) still reports the pre-edit partant count from the frozen `AnalyseResult`, not the live `horsesProvider` roster size — only the banner signals staleness; the rest of the header looks normal/trustworthy.
  evidence: Blind-hunter review of spec-3-3-mandatory-recalc-on-removal.md. Not required by this story's acceptance criteria (banner + old ranking visible beneath it) — worth revisiting when Story 3.6 (Résultats screen polish) is tackled, to decide whether every stale-derived field should carry its own stale treatment or whether the single banner is sufficient.
  resolved: Fixed via spec-3-8-stale-header-and-a11y.md — while stale, the header now shows the live `horsesProvider` count, amber-styled with a "recalcul nécessaire" suffix, instead of the frozen calculation-time count.

- source_spec: `_bmad-output/planning-artifacts/architecture/architecture-prediction-hyppique-2026-09-04/ARCHITECTURE-SPINE.md`
  summary: Mobile side is missing a `niveauCoefficient()`-equivalent lookup (it has `terrainCoefficient()` but nothing for niveau labels), and both backend and mobile currently collapse "genuinely missing" and "unrecognized label" into the same neutral coefficient with no distinguishing log/signal (AD-5).
  evidence: Adversarial review of the architecture spine surfaced this — the two cases are indistinguishable today in logs or the UI's "terrain inconnu" counter (cahier backend §7.5, PRD FR-5), which could hide real data-quality problems (a typo'd label silently treated as "unknown, that's fine" instead of flagged).
  resolved: Already implemented on mobile (`mobile/lib/engine/constants.dart`'s `niveauCoefficient()`, wired into `race_config_screen.dart`) — landed as part of the corrupted-engine reconstruction (`bbfb2f0`), before this deferred-work entry was last reviewed. `terrainCoefficient()` still doesn't distinguish "missing" from "unrecognized label" via a log (mobile), and the backend has neither function's distinguishing log at all — still open on both counts.

- source_spec: `_bmad-output/implementation-artifacts/spec-4-1-vision-client-adapter.md`
  summary: NEEDS HUMAN VERIFICATION before production use — `max_tokens: 2000` (inherited unchanged from the JS prototype) is shared by both `extract_fiche_cheval` and `extract_programme`, but a programme extraction (potentially 15-20+ horses × up to 6 performances each) is structurally far larger than a single fiche, risking response truncation for busy race cards. Separately and unverified: a reviewing subagent claimed Claude Sonnet 5 may run extended/adaptive thinking by default (consuming tokens from the same `max_tokens` budget as the JSON answer) even when the `thinking` param is omitted — this claim was NOT independently confirmed against current Anthropic API documentation and should not be treated as fact, but is worth checking before Story 4.2 wires real traffic through this module, especially since AD-3 already flags the model string itself as something to re-verify rather than assume.
  evidence: Blind-hunter review of Story 4.1, findings #1 and #10. Not fixed here — raising `max_tokens` (and possibly setting `extract_programme`'s value higher than `extract_fiche_cheval`'s) is a one-line change once a human confirms the actual current API behavior; guessing a "safe" number without that confirmation risks either wasted cost or continued truncation risk.

- source_spec: `_bmad-output/implementation-artifacts/spec-4-1-vision-client-adapter.md`
  summary: Lower-priority gaps left open after Story 4.1's review, all in `vision_client.py`: `media_type` is never validated against a known-supported list before `_enforce_budget()` runs, so an unsupported/typo'd media type still consumes one budget unit before the Anthropic API itself rejects it; multiple `type: "text"` content blocks in a response are joined with `"\n"` before JSON-parsing (mirrors `docs/analyse_hippique_ia.jsx:339` exactly — inherited from the reference prototype, not a regression — but a model that splits its JSON output across two text blocks could theoretically corrupt it via an injected newline); the fence-stripping `.replace()` calls remove ALL occurrences rather than just the first pair, and the daily-counter date-reset check uses `!=` rather than `<` (both differ only in contrived/clock-skew scenarios, not realistic ones); there is no INFO-level logging on the success path (deliberate — avoids any risk of an API key or payload leaking into logs at any level — but means no per-call cost/audit trail for an operator tracking real spend on this first paid vendor integration); `VISION_DAILY_CALL_LIMIT` is re-read from `os.environ` on every call rather than cached, so a persistently misconfigured (non-integer) value logs a fresh ERROR on every single call rather than once; empty `file_bytes = b""` is not rejected locally before consuming a budget unit and making a network round-trip.
  evidence: Blind-hunter + edge-case-hunter review of Story 4.1. The higher-value findings from the same review (budget consumed before the API-key check; a TOCTOU race on the module-level counter under threadpool concurrency; no test on outgoing request headers; the daily-limit boundary only ever tested via direct global-state manipulation, never real sequential calls; a top-level JSON array response; a non-dict entry inside a `perfs` array) were fixed directly (2 source-code changes + 8 new tests) during this story's review.

- source_spec: `_bmad-output/implementation-artifacts/spec-4-2-extraction-endpoints.md`
  summary: NEEDS A HUMAN POLICY DECISION — neither `/extraction/fiche` nor `/extraction/programme` (nor `vision_client.py` upstream) caps the number of entries in a `perfs`/`horses` list, even though both ported prompts explicitly promise "maximum 6" performances per horse. A hallucinating or malicious-response scenario could produce an arbitrarily large JSON payload to mobile clients that assume the 6-item cap holds. Also, `_validate_extraction_content_type` trusts the client-supplied `Content-Type` header at face value with no magic-byte/content sniffing — a client can label arbitrary bytes `image/png` and they'll reach the Anthropic API unexamined.
  evidence: Edge-case-hunter + blind-hunter review of Story 4.2. Not fixed here because the right response isn't obvious without a decision: truncate silently to 6 (matches the prompt contract but hides a data-quality signal), reject the whole response with a 502 (safer but could fail extractions that are otherwise 99% usable), or leave as-is and rely on the prompt (current behavior). Content-type sniffing would need a library dependency (e.g. `python-magic`) not currently in the project — worth adding only if the header-trust risk is judged to matter for this bootstrap-stage feature.
  resolved: Partially — this same review closed the adjacent, unambiguous gap (upload size unbounded before the vision budget guard even runs: fixed with `MAX_EXTRACTION_FILE_SIZE_BYTES = 20 MiB`, `HTTPException(413)`) and the empty-body case (`HTTPException(400)`), both with tests. Only the list-length cap and content-sniffing questions above remain genuinely open.

- source_spec: `_bmad-output/implementation-artifacts/spec-4-2-extraction-endpoints.md`
  summary: Lower-priority gaps left open after Story 4.2's review: a multipart part with no filename at all (some upload clients omit it) makes FastAPI reject the request with its own default 422 before `_validate_extraction_content_type` ever runs, bypassing the endpoint's documented 400/429/502/413 taxonomy — untested; `await file.read()` itself isn't wrapped, so a client disconnecting mid-upload or a malformed multipart stream would surface as an unhandled 500 rather than a taxonomy code; `response_model=` on the route decorator plus an explicit `.model_validate()` inside the handler means FastAPI re-validates/serializes the already-validated model a second time (harmless, just redundant CPU).
  evidence: Blind-hunter + edge-case-hunter review of Story 4.2. All three are narrow, low-likelihood edge cases (client misbehavior at the transport layer, or a cosmetic performance note) rather than realistic gaps in documented behavior — the higher-value findings from the same review (unbounded upload size, non-normalized content-type matching, duplicated error-handling logic across both endpoints, `.model_validate()` unguarded against a malformed vision_client response, only 2 of 5 accepted content-types ever exercised by a test) were fixed directly (4 source-code changes consolidated into one shared `_run_extraction` helper + 6 new tests) during this story's review.

- source_spec: `_bmad-output/implementation-artifacts/spec-4-3-import-photo-screen.md`
  summary: Deliberately split from Story 4.3's scope at planning time (not a review finding): (1) wiring `import_photo_screen.dart`'s "confirm" action to actually populate `raceConfigProvider`/`horsesProvider` with the extracted-and-verified data — Story 4.3 only displays extraction results read-only; (2) `/extraction/fiche`'s single-horse import via the "Importer une photo ou un PDF" button on `horse_edit_screen.dart` (cahier mobile §7.4) — a separate screen/story entirely, not touched by 4.3.
  evidence: `race_provider.dart`/`params_provider.dart`/`horses_provider.dart` were mid-development in a concurrent Claude Code session sharing this same working directory at the time Story 4.3 was planned (see [[project-concurrent-sessions-shared-directory]]) — touching them risked a real collision, not a hypothetical one. Both items are natural follow-up stories once those providers' current shape has stabilized (they had, by the time 4.3 actually started — worth revisiting whether this split is still necessary before starting the follow-up).
  resolved: Item (1) fixed via spec-4-4-confirm-import-into-providers.md — `import_photo_screen.dart` now wires "Confirmer et configurer" into `raceConfigProvider`/`horsesProvider` via a new `HorsesNotifier.setAll`, then navigates to `RaceConfigScreen`. Item (2) (`/extraction/fiche` single-horse import on `horse_edit_screen.dart`) remains open — not touched by 4.4 either.

- source_spec: `_bmad-output/implementation-artifacts/spec-4-3-import-photo-screen.md`
  summary: NEEDS A HUMAN POLICY DECISION — `image_picker`'s `XFile.mimeType` is frequently `null` on iOS, and iOS cameras commonly capture HEIC by default; `import_photo_screen.dart`'s `_pickReal` falls back to `'image/jpeg'` when `mimeType` is null (`xfile.mimeType ?? 'image/jpeg'`), which can silently mislabel an actual HEIC file. The backend then either extracts garbage from a mislabeled file (confusing 502) or, if the type is honestly reported as `image/heic`, gets a clean 400 (HEIC isn't in `ACCEPTED_EXTRACTION_CONTENT_TYPES`). Fixing this properly means either adding `image/heic`/`image/heif` to the backend's accepted set (works but a real vision-model-support question, not just a wire-format one) or forcing `image_picker` to always output JPEG (a UX tradeoff — extra client-side conversion/compression). Not decided here.
  evidence: Blind-hunter review of Story 4.3, finding #7.

- source_spec: `_bmad-output/implementation-artifacts/spec-4-3-import-photo-screen.md`
  summary: Lower-priority gaps left open after Story 4.3's review: no client-side pre-upload validation of file size (20 MiB, matching the backend's `MAX_EXTRACTION_FILE_SIZE_BYTES`) or content-type before spending bandwidth/memory on an upload the backend will reject anyway (duplicating that constant cross-language creates its own drift risk, so deferred rather than guessed at); the empty-file 400 case is mapped to the generic "Type ou fichier invalide" message on mobile even though the backend's own `detail` string is the more precise "Fichier vide" (distinguishing them client-side would mean string-matching against a backend detail message, judged too fragile); `int`-typed fields (`rank`/`num`/`age`/`partants`) use a hard `as int?` cast while the `double`-typed fields use a lenient `_asDouble` coercion — an inconsistency in defensive-parsing symmetry, though low real risk since the backend's Pydantic schema already guarantees these serialize as JSON integers, not floats; `ApiClient.extractProgramme`'s multipart field name (`'file'`, must match `backend/app/api/routes_analyse.py`'s `UploadFile` parameter name) is never exercised by any Dart-side test — both test files use a fake `ExtractionApi` per this codebase's established "never mock Dio" convention (`CoursesApi`'s own doc comment), so this cross-language contract is verified only by reading both sides, the same gap that already exists for `getCourses`/`getPartants`/`backfillCheval`; no `Semantics`/live-region on the loading spinner (same class of accessibility gap already logged from Story 3.3's stale-banner finding, not a new pattern); a large PDF is fully materialized in memory via `file_picker`'s `withData: true` before any size check runs, with no user-facing progress indicator.
  evidence: Blind-hunter + edge-case-hunter + verification-gap review of Story 4.3. The higher-value findings from the same review — a missing `mounted` guard before the first `setState` in the pick handler, buttons staying enabled for the entire picker-open window (not just the upload), an unguarded picker-plugin exception causing a silent no-op, extracted `perfs`/musique never rendered despite being parsed, missing iOS `NSCameraUsageDescription`/`NSPhotoLibraryUsageDescription` (would hard-crash the app on first camera use) and Android `CAMERA` permission, and stale error/result state not cleared across sequential picks — were fixed directly (2 platform-config files + source-code changes + 7 new tests) during this story's review.

- source_spec: `_bmad-output/implementation-artifacts/spec-4-4-confirm-import-into-providers.md`
  summary: HIGH-PRIORITY, cross-cutting, NOT scoped to this story — the vision-extraction prompt's own documented coefficient table (`backend/app/data/vision_client.py:66,77`, ported verbatim from the JS prototype per NFR-6) disagrees with the mobile app's canonical lookup tables it's meant to round-trip through. Two confirmed mismatches: (1) the prompt instructs `niveau=2` for "Cond./handicap/lettre inconnue," but `mobile/lib/engine/constants.dart` maps `2.0` to `'Catégorie C'` and reserves a *different* value (`'Handicap': 2.001`) the model is never told to produce — so an imported Handicap race silently reverse-looks-up as "Catégorie C" on `RaceConfigScreen`, not a lookup failure but a wrong label with no error signal. (2) the prompt's PSF "rapide"=`1.001` matches no entry in `mobile/lib/engine/constants.dart`'s `terrainCoefficientsPsf` table (which has `'Rapide': 1.00`, a different literal), so that terrain silently reverse-looks-up as "Non renseigné" even though it was correctly read off the photo. Both failure modes are indistinguishable from "field genuinely absent from the photo" to the user, since `RaceConfigScreen`'s reverse-lookup (`_reverseLookup`/`_reverseLookupTerrain`) logs nothing on a miss (asymmetric with the forward direction, `niveauCoefficient()`, which does log an `niveau_label_unrecognized` anomaly per AD-5).
  evidence: Blind-hunter review of Story 4.4, findings #1, #2, #9 — confirmed by reading `vision_client.py`'s prompt text against `mobile/lib/engine/constants.dart`'s actual table values, not assumed. Not fixed in Story 4.4 — the mismatch originates in already-shipped Story 4.1 (the prompt, ported verbatim from the prototype under NFR-6) and pre-existing `constants.dart` (not touched by any Epic 4 story), and only became reachable/observable once Story 4.4 built the first code path that actually round-trips a vision-extracted terrain/niveau value through the reverse-lookup. Needs a dedicated reconciliation story: either the mobile tables gain the missing exact values (`2.001`/`1.001`) as recognized synonyms, or the backend prompt is amended to emit values that already match — a data-integrity decision, not a one-line fix.
  resolved: Partially, on explicit user request. **Mismatch (2) fixed**: traced to `docs/analyse_hippique_ia.jsx`'s own `TERRAINS` table (line 16) — the ORIGINAL prototype already used `"1.001"` for `"Rapide (PSF)"`, distinct from grass `"Bon"` (`1.00`) by design (same anti-collision idea `constants.dart` already applies to niveau's `Handicap`/`Maiden`/`Inédits`). The vision prompt (verbatim per NFR-6) was correct all along; `backend/app/engine/constants.py`'s `TERRAIN_COEFFICIENTS_PSF["Rapide"]` and `mobile/lib/engine/constants.dart`'s mirror were the actual divergence (both had `1.00`, silently dropping the prototype's own anti-collision offset). Fixed in both, plus `fixtures/engine_constants.json` (AD-2 mirror) — `backend/tests/test_fixture_constants_matches_constants_py` (158/158 backend tests, run in a throwaway `python:3.12-slim` Docker container since no local Python interpreter is available in this environment) and the mobile `scoring_test.dart` equivalent both re-verified green. Also fixes a second, previously-undocumented instance of the same divergence: `mobile/lib/widgets/option_lists.dart`'s own `terrainOptions` already had `1.001` for "Rapide (PSF)", meaning `race_config_screen.dart`'s manual dropdown (via `constants.dart`, `1.00`) and `results_screen.dart`'s display (via `option_lists.dart`, `1.001`) disagreed with EACH OTHER even without any vision import involved — a manually-selected "Rapide (PSF)" terrain displayed back as "Bon" (grass) on the results screen. Now consistent everywhere.
  Mismatch (1) (Handicap ↔ Catégorie C both reverse-looking-up to niveau=2) deliberately left open: the vision prompt's own documented convention (line 66/77) intentionally treats "Cond." (course à conditions), "handicap", and "lettre inconnue" as indistinguishable from Catégorie C — all niveau=2 — because a race photo genuinely doesn't let the model tell them apart. `constants.dart`'s separate `'Handicap': 2.001` entry exists for the MANUAL-entry dropdown (an explicit user choice), not as something the model is ever told to produce. "Fixing" this would mean either amending the verbatim-ported prompt text (blocked by NFR-6 without an explicit human decision to relax it) or inventing a disambiguation signal the source photo doesn't actually carry — not a code bug, a genuine data-ambiguity limit. Left for a human product decision (accept the ambiguity — the "à vérifier" review step already covers it — or extend the prompt's vocabulary on purpose, which needs explicit sign-off since it changes NFR-6-protected text).

- source_spec: `_bmad-output/implementation-artifacts/spec-4-4-confirm-import-into-providers.md`
  summary: Lower-priority gaps left open after Story 4.4's review: no confirmation dialog before `_confirmImport` overwrites whatever horses/config the user currently has (a user who manually entered several horses then imports a programme by mistake loses that work in one tap, no undo) — a genuine UX product decision, not built without an explicit ask; no dedup check on `extrait.horses[].num` (two identical dossard numbers from an OCR/vision misread import silently, both visible with the same badge downstream); an entirely-null extracted horse entry (no num/name/age/poids/cote, empty perfs) still becomes a real, visible "Cheval inconnu" ghost entry in `horsesProvider` — arguably correct per "never silently drop extracted data," but worth confirming that's the intended UX rather than filtering degenerate rows; extraction-sourced horses are indistinguishable downstream from genuinely-unfilled ones (`inedit: false` + `performances: []` is exactly the condition `results_screen.dart`/`scoring.dart` use for the `'Données non saisies'` label and the `base * 0.6` scoring fallback), even though age/poids/cote/musique were actually read off the photo; the per-horse "Musique" shown on the review screen (Story 4.3) is silently discarded on confirm (`performances: const []`, a deliberate mapping decision per this story's own frozen Intent, not a bug — but worth a UI note near the confirm button so the user isn't surprised); `RaceConfigScreen`'s own save button calls `raceConfigProvider.notifier.update()` a second time after `_confirmImport` already did, currently harmless only because `resultsProvider` is already `null` by then — fragile if either notifier's semantics change later.
  evidence: Blind-hunter + edge-case-hunter review of Story 4.4. The higher-value findings from the same review — a transient-inconsistent-state ordering bug between the two provider writes (`raceConfigProvider.update` was calling `markStale()` on a still-live result the instant before `horsesProvider.setAll` cleared it), no re-entrancy guard on the confirm button (double-tap risking a duplicate `Navigator.pushReplacement`), `nbPartantsCourse` never falling back to the actually-extracted horse count when the model didn't report a partants total, and two untested branches (`Horse.chevalId` staying `null`, `hippo == null` fallback) — were fixed directly (3 source-code changes + 5 new tests) during this story's retroactive review (the story had been committed once already without the usual 3-lens pass, due to a session interruption; this review ran after the fact, before pushing).

- source_spec: `_bmad-output/planning-artifacts/architecture/architecture-prediction-hyppique-2026-09-04/ARCHITECTURE-SPINE.md` (AD-12, update 2026-10-17)
  summary: HIGH IMPACT for the Multi module — `backend/app/data/pmu_client.py` (`_epoch_ms_to_datetime`, and the date helper above it) converts PMU epoch milliseconds with a naive `datetime.fromtimestamp`, i.e. in the container's local zone (UTC under Docker); the mobile app then reads the string as local time. Departure times are off by the Paris offset, which breaks the retained-play freeze, "logged before departure" and backtest cut-offs (AD-9, AD-10, AD-11). Should produce timezone-aware UTC instants and transmit ISO-8601 with offset.
  evidence: Adversarial and rubric reviews of the Multi spine update both found it in the existing code; AD-12 now fixes the convention.
  resolved: By `_bmad-output/implementation-artifacts/spec-7-2c-timestamptz.md` (2026-12-24). `_epoch_ms_to_datetime` and `_epoch_ms_to_utc_naive` now return aware UTC instants whatever the host zone (subprocess test under a Paris TZ), the 8 instant columns are `InstantUTC` (`timestamptz` on PostgreSQL, unchanged naive-UTC text on SQLite) and every instant read back is aware UTC; the wire already carried UTC with offset. The date helper `_epoch_ms_to_date` (a `Date`, out of that spec's scope) still uses the host zone.

- source_spec: none
  summary: Rebuild 5 years of French race history from the PMU turfinfo API (programme → participants for every day, all runners with arrival order, incident, reference and closing odds with their dateRapport timestamps), as a throttled, resumable CLI job (--date-debut/--date-fin) persisting into courses/participations, with post-race fields kept as labels or benchmark only and never as features.
  evidence: Split from the 2026-10-20 build intent (user chose [S]); independently shippable from the per-horse backfill redirect. Decided by the user on 2026-10-20 (5 years), see _bmad-output/planning-artifacts/briefs/brief-prediction-hyppique-backoffice-2026-10-18/brief.md and _bmad-output/planning-artifacts/research/api-field-inventory-2026-10-20/inventory.md.

- source_spec: `_bmad-output/implementation-artifacts/spec-backfill-cheval-turfinfo.md`
  summary: The mobile app ignores `rang_impute` returned by `POST /chevaux/{id}/backfill` (`HistoriquePerformance` model and local history cache neither parse nor store it), so an imputed NON_PLACE rank is shown to the user as a real finishing position.
  evidence: Verification-gap and blind-hunter reviews; no `rang_impute`/`rangImpute` match in `mobile/lib`. Mobile contract change was "Ask First" in the spec.

- source_spec: `_bmad-output/implementation-artifacts/spec-backfill-cheval-turfinfo.md`
  summary: `backend/app/data/open_pmu_client.py`, `backend/tests/test_open_pmu_client.py` and `backend/tests/fixtures/open_pmu/` have no caller any more; decide whether to keep the adapter (e.g. Quinté+ result checks) or delete it.
  evidence: Edge-case and blind-hunter reviews; its only consumer `backfill_historique.py` was deleted. Removing the adapter was "Ask First" in the spec.

- source_spec: `_bmad-output/implementation-artifacts/spec-rebuild-historique-turfinfo.md`
  summary: Derived history rows for PARTANT runners with neither `ordreArrivee` nor an incident (about 7 in 1,898 sampled runners) are stored with `rang=None, incident=None`, which the engine scores like a last place, the same bias the NON_PLACE fix removed.
  evidence: Edge-case review; inventory sample `('PARTANT', None, no ordreArrivee)` = 7. The frozen spec derives rows for every PARTANT runner, so skipping or imputing them needs a decision.

- source_spec: `_bmad-output/implementation-artifacts/spec-rebuild-historique-turfinfo.md`
  summary: Raw participant incidents not in `pmu_client.STATUS_TO_INCIDENT` (seen: `DEROBE`) are stored as `None` with a warning; the engine code for a run-out is not decided (`RO`?).
  evidence: Inventory sample (5 DEROBE in 1,898 runners) and blind-hunter review.

- source_spec: `_bmad-output/implementation-artifacts/spec-rebuild-historique-turfinfo.md`
  summary: `pmu_client.normaliser_terrain` does not recognise the race-day going label `PSF TRES RAPIDE` (warning logged, going left neutral).
  evidence: Seen in the live programme of 2026-10-01 during verification; pre-existing normaliser, not changed by this spec.

- source_spec: `_bmad-output/implementation-artifacts/spec-features-modele.md`
  summary: Harness (ATTELE) and mounted (MONTE) trot, and autostart vs standing starts, are mixed in the trot speed features because `courses.discipline` stores only "trot"; store `discipline_brute` (and the start type) on courses so `f_rk_*` can be keyed on them.
  evidence: Edge-case and blind-hunter reviews; reduction kilométrique differs strongly between these race types.

- source_spec: `_bmad-output/implementation-artifacts/spec-features-modele.md`
  summary: Training rows and `f_nb_partants` reflect the final runner list (late scratches removed), while a live prediction sees the declared list; serving must recompute field features on the live list, and the backtest should measure the gap.
  evidence: Blind-hunter review; documented in the registry note.

- source_spec: `_bmad-output/implementation-artifacts/spec-modele-fondamental.md`
  summary: CatBoost shuffles training rows for ordered boosting and categorical target statistics, so a train row can use labels from later train dates (never from validation or test). Try `has_time=True` (keeps the date-sorted order) and compare validation log-loss before stage 3.
  evidence: Verification-gap review; changing it needs a full retrain (about 19 h on the dev machine), so it was not done in the review loop.

- source_spec: `_bmad-output/implementation-artifacts/spec-modele-fondamental.md`
  summary: The stage-2 gate is an absolute log-loss (≤ 2.30), which depends on field size (log 10 = 2.303); a model that knows nothing can pass when fields are small. Future gates should be relative (model − uniform or model − market, CI excluding 0). The report now prints the model − uniform CI under the gate line.
  evidence: Blind-hunter review. The threshold is in the frozen spec and roadmap; the 2026-11-09 run passes on both counts (2.072, model − uniform −0.358 [−0.373, −0.346]).

- source_spec: `_bmad-output/implementation-artifacts/spec-modele-fondamental.md`
  summary: Training is slow (about 19 h for the 6-point grid on 330k rows) and silent (`verbose=0`). Log CatBoost progress every N iterations, fix `thread_count`, and consider running the grid points in parallel or narrowing the grid now that all six points land within 0.01 of each other.
  evidence: Full run of 2026-11-09; validation log-loss 2.064 to 2.073 across the grid.

- source_spec: `_bmad-output/implementation-artifacts/spec-modele-fondamental.md`
  summary: Small subsets get falsely precise bootstrap CIs (one race gives [x, x]); flag or omit CIs below about 30 races. Also pin the `hatchling` build backend in `ml/pyproject.toml`.
  evidence: Edge-case and verification-gap reviews; minor.

- source_spec: `_bmad-output/implementation-artifacts/spec-modele-fondamental.md`
  summary: Concurrent writers starve on SQLite's rollback journal: on 2026-11-09 a long-lived read lock held by the `api` container blocked every rebuild and scheduler write for about 17 h ("database is locked") until the container was restarted. Enable WAL mode (`PRAGMA journal_mode=WAL`) and a busy timeout in `Repository`.
  evidence: Rebuild log `/app/data/rebuild_2022-11-06_2023-10-19.log` (474 lock errors, 2023-02-27 → 2023-03-01 failed) and ingestion scheduler errors on 2026-11-10. Backend change, outside this spec.

- source_spec: `_bmad-output/implementation-artifacts/spec-modele-combine.md`
  summary: The stage-3 bootstrap resamples races independently, but races of the same day or meeting share going and market conditions, so the combined − market CI may be too narrow. Add a day-level (cluster) bootstrap and compare it before relying on the margin in stage 4.
  evidence: Blind-hunter review; the test margin is small (−0.016 [−0.020, −0.012]).

- source_spec: `_bmad-output/implementation-artifacts/spec-modele-combine.md`
  summary: One runner without H-30 odds removes the whole race from the stage-3 fit, evaluation and stage-4 output (1,967 of 11,465 test races, mostly trot). Measure whether those races differ (late scratches, small meetings), and decide whether to drop only the runner and renormalise.
  evidence: Blind-hunter review; trot loses 1,725 of 6,647 test races to this rule.

- source_spec: `_bmad-output/implementation-artifacts/spec-modele-combine.md`
  summary: The closing-odds market (`cote_direct`, 1.924 on test) still beats the combined model (1.983), so the edge exists only at H-30 information. Stage 4 must simulate bets at the odds actually paid (final pari-mutuel dividends), and live odds snapshots (H-60/H-30/H-10/H-2) are needed to fit the combination at the decision time.
  evidence: Full stage-3 run of 2026-11-10 (`ml/runs/2026-11-10-combine-r1/report.md`), closing races 10,962.

- source_spec: `_bmad-output/implementation-artifacts/spec-cotes-instantanees.md`
  summary: The `cotes` service has no Docker healthcheck, alerting or runbook (README entry for the service, `COTES_POLL_SECONDS`, WAL side files `-wal`/`-shm`, how to read the missed counts). Add them once the service has run for a few race days.
  evidence: Blind-hunter review; today the only signal is the per-pass log line.

- source_spec: `_bmad-output/implementation-artifacts/spec-cotes-instantanees.md`
  summary: `cotes_instantanees` foreign keys have no `ON DELETE` rule, so a purge of courses or participations (for example `purge_open_pmu`) will fail on rows that have snapshots; delete snapshots first in any purge, or add cascading deletes.
  evidence: Blind-hunter review; open-pmu courses never get snapshots today (source pmu only), so no current purge is affected.

- source_spec: none
  summary: Serve the per-horizon ML predictions (morning, H-60, H-30, H-15, H-10) through the API, dashboard and mobile app in place of the legacy scoring engine (`app.engine.scoring`), once a few days of live ML runs have been checked.
  evidence: Split from the "prédictions par horizon" intent on 2026-11-13 (Lazyd chose S); producing and storing the predictions ships independently and lets them be checked before customers see them.

- source_spec: `_bmad-output/implementation-artifacts/spec-predictions-horizon.md`
  summary: Retrain stages 2 and 3 on the rebuilt history before relying on live ML predictions; the live features no longer match the 2026-11-09 training table (`--verifier 2026-03-14` gives a max gap of 0.086 on the current DB, versus 5e-11 on the training-time DB copy).
  evidence: The `rebuild` service has added history since the training table was built, so history-based features (`f_nb_courses_connues`, `f_pere_nb_disc`, km reductions) differ for the same race.

- source_spec: `_bmad-output/implementation-artifacts/spec-predictions-horizon.md`
  summary: `catboost==1.2.10` is unverified on the SSE2-only VPS CPU (the reason numpy is pinned to 1.26.4), and adds about 300 MB to the shared backend image used by every service; check on the VPS, and consider a separate image for `pronostics`.
  evidence: Review of the `requirements.txt` change; the numpy pin comment documents the VPS CPU limit.

- source_spec: `_bmad-output/implementation-artifacts/spec-predictions-horizon.md`
  summary: The `pronostics` service has no healthcheck, and when the model mounts are missing it exits 1 and `restart: unless-stopped` loops forever; the model run folders are also hard-coded in `docker-compose.yml`.
  evidence: Edge-case and blind reviews; same gap as the `cotes` healthcheck entry.

- source_spec: `_bmad-output/implementation-artifacts/spec-predictions-horizon.md`
  summary: Races starting before `PRONOSTICS_HEURE` (7 h container time) get no ML prediction at all; none were seen in the current programme (first race around 09:40 UTC), but the gap is real.
  evidence: Edge-case review of `jour_programme`.

- source_spec: `_bmad-output/implementation-artifacts/spec-predictions-horizon.md`
  summary: The `backend/.venv` is Python 3.15, for which catboost 1.2.10 has no wheel, so the model-dependent tests only run in Python 3.12 or in the Docker image; align the dev venv with the image (Python 3.12).
  evidence: Verification-gap review: `pytest` in `backend/.venv` skips the module.
- source_spec: `_bmad-output/implementation-artifacts/spec-8-1-8-3-ecrans-connexion.md`
  summary: Hide paid content in the app switcher (FLAG_SECURE / blur overlay) when the app goes to the background.
  evidence: Review of the login screens: the auto-lock exists but the last screen stays visible in recent apps; belongs to the protected-screen wrapper (AD-15, Epic 9).
- source_spec: `_bmad-output/implementation-artifacts/spec-8-1-8-3-ecrans-connexion.md`
  summary: Revoke the refresh token server-side on « Code oublié ? » and after 5 wrong PINs, and wire token refresh into the HTTP client.
  evidence: Review of the login screens: local wipe only; AuthApi has no revoke/refresh yet (story 8.2).
- source_spec: `_bmad-output/implementation-artifacts/spec-8-1-8-3-ecrans-connexion.md`
  summary: Real SMS auto-fill on Android (SMS Retriever or User Consent API) and server retry-after on rate limits.
  evidence: Review of the login screens: AutofillHints.oneTimeCode alone is unreliable; TropDeDemandes carries no wait time (real story 8.1).
- source_spec: `_bmad-output/implementation-artifacts/spec-8-4-8-6-ecrans-profil-appareils.md`
  summary: CGU acceptance date comes from the server (fake shows its start time after a cold start); daily quota of device-management tokens (429) enforced server-side.
  evidence: Review of Profil/Mes appareils: the fake keeps no persistent account state and never returns TropDeTentativesAujourdhui (real stories 8.4, 8.6).
- source_spec: `_bmad-output/implementation-artifacts/spec-8-4-8-6-ecrans-profil-appareils.md`
  summary: A restricted removal of a device already gone should reload the list, not report « Délai dépassé ».
  evidence: Review of Mes appareils restricted mode: FauxCompteApi maps an unknown id to AccesRestreintExpire (needs a distinct server error in 8.6).
- source_spec: `_bmad-output/implementation-artifacts/spec-9-4-9-5-ecrans-offres-paiement.md`
  summary: Real payment server rules: idempotency key on POST /paiements, polling ceiling/backoff, entitlement stacking (extend same tier, upgrade, refuse lower), Mobile Money number from the account (not only after a fresh login).
  evidence: Review of Offres/Paiement: these rules live in FauxOffresApi for now (real stories 9.1, 9.5).
- source_spec: `_bmad-output/implementation-artifacts/spec-web-compagnon-8-7.md`
  summary: Gold focus outline inside the existing screens shown in the right column; web wording of the logout dialog; current nav entry when Réglages is open; unsaved form text lost when the window crosses the layout threshold.
  evidence: Review of the web companion: existing screens keep the Material focus highlight and rebuild from providers.
- source_spec: `_bmad-output/implementation-artifacts/spec-9-8-fonctions-verrouillees.md`
  summary: Engine parameters and bankroll stored per account; Réglages entry on phone; server time in the profile so the end date does not rely on the device clock; ComboBlock and a Results row overflow at 500 px width.
  evidence: Review of locked features: parameters are device-wide, the phone has no Réglages entry, the profile carries no server time.
- source_spec: `_bmad-output/implementation-artifacts/spec-reglages-par-compte.md`
  summary: Followed races (`course_suivie`) are shared by all accounts of a device.
  evidence: The local table has no account column, so the next account to log in sees the previous account's followed races.
- source_spec: `_bmad-output/implementation-artifacts/spec-reglages-par-compte.md`
  summary: No retention rule for stored per-account settings on a device (account deletion, ids changing with the real server).
  evidence: Keys `engine_params.<compteId>` are never purged and demo ids will not match the real server's ids.

- source_spec: `_bmad-output/implementation-artifacts/spec-pronostic-publie-visible.md`
  summary: A horse withdrawn after the latest published horizon is still ranked by GET /courses/{id}/pronostic-publie and shown in the app.
  evidence: the route returns every prediction_chevaux row of the run; non-runner removal and renormalisation belong to story 11.4 (« ajusté »).

- source_spec: `_bmad-output/implementation-artifacts/spec-11-1-pronostics-publies-ajout-seul.md`
  summary: PostgreSQL roles and RLS for published forecasts and snapshots (only role_pronostics inserts ml rows, only role_cotes inserts snapshots, role_api inserts app rows only, role_ingestion writes neither, no role has UPDATE or DELETE), with one test per role on a real PostgreSQL.
  evidence: Owner-approved scope for 11.1 (2026-11-29, "S puis A") delivered the SQLite part only; roles and RLS belong to stories 7.1/7.2. Insert-only is enforced today by the repository having no update/delete method (test), not by the database.
- source_spec: `_bmad-output/implementation-artifacts/spec-11-1-pronostics-publies-ajout-seul.md`
  summary: Alembic revision for the prediction_runs columns modele_version, donnees_le, en_evaluation, statut (CHECK), raison_indisponible and the partial unique index uq_prediction_runs_ml_version (course_id, horizon, modele_version) WHERE variante = 'ml', plus the models/migrations concordance test (empty autogenerate diff).
  evidence: 11.1 shipped them through Repository._migrate (SQLite ADD COLUMN, one-time modele_version backfill from parametres, old index uq_prediction_runs_ml_horizon dropped); story 7.1 replaces that mechanism with Alembic. The model already declares both sqlite_where and postgresql_where.
  resolved: Story 7.1 (spec-7-1-alembic.md) — the baseline revision `0001_baseline` declares these columns, the CHECK and the partial index (sqlite_where and postgresql_where); `tests/test_migration.py::test_modeles_et_migrations_concordent` asserts an empty autogenerate diff against `upgrade head`.

- source_spec: `_bmad-output/implementation-artifacts/spec-11-1-pronostics-publies-ajout-seul.md`
  summary: The daily bilan mixes model versions within one race (latest row per horizon regardless of `modele_version`) and never groups results by version.
  evidence: Review of 11.1 — once a corrected model is published, one race's lines can combine version A's h30 with version B's matin; harmless while a single version exists.
- source_spec: `_bmad-output/implementation-artifacts/spec-11-1-pronostics-publies-ajout-seul.md`
  summary: A new model version loaded mid-day publishes a `matin` forecast for every remaining race at that time, which the bilan then scores as a morning forecast.
  evidence: Review of 11.1 — `horizons_publies` is per version, so the morning slot is empty for the new version; needs a rule (skip `matin` after the morning hour) decided with the owner.
- source_spec: `_bmad-output/implementation-artifacts/spec-11-1-pronostics-publies-ajout-seul.md`
  summary: `courses_evaluables("ml")` and `pronostics_du_jour` do not filter `statut='publie'`; `pronostics_du_jour` would crash on an `indisponible` row if ever called with "ml".
  evidence: Review of 11.1 — no current caller uses them with "ml" (dashboard is limited to live/rejeu/app), but a future one would.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-1-alembic.md`
  summary: OWNER TASK, blocks stories 7.2 and 7.3 — check the production VPS: the PostgreSQL major version available, the driver (psycopg 3 or psycopg2) and its wheel on the SSE2-only CPU, Traefik v3 (version to pin), and `age` running on that CPU. Then pin them in the architecture Stack section.
  evidence: Owner decision 2026-11-30 ("L"): production is the local Docker for now; the VPS check waits for the owner's VPS access. Story 7.1 shipped without it (Alembic on SQLite only); 7.2 (PostgreSQL) and 7.3 (Traefik, HTTPS) cannot start until it is done.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-1-alembic.md`
  summary: The startup row-count check refuses any migration that removes rows; a future revision that legitimately deduplicates or purges needs a per-revision allowance.
  evidence: Review of 7.1 — `demarrer_api.py` compares counts before/after with no escape hatch.
- source_spec: `_bmad-output/implementation-artifacts/spec-7-1-alembic.md`
  summary: Deployment procedure for a migrating release: stop every service, start `api` alone until it serves, then start the others; write it as a runbook with how to restore a `.avant-<rev>.bak`.
  evidence: Review of 7.1 — containers from an older image have no revision guard and could write while `api` migrates the shared SQLite file.
- source_spec: `_bmad-output/implementation-artifacts/spec-7-1-alembic.md`
  summary: The baseline revision (Boolean server defaults '0'/'1', `postgresql_where` index) and the concordance test have only run on SQLite; run them on PostgreSQL in story 7.2.
  evidence: Review of 7.1 — no PostgreSQL in the repo yet.

- source_spec: `_bmad-output/implementation-artifacts/spec-11-2-pronostic-publie-par-palier.md`
  summary: Owner decision G (2026-11-30) — `POST /pronostics` (variante `app`) is kept unchanged; with story 8.1 it moves to the account + tier class and is keyed by `compte` instead of `installation_id`.
  evidence: Story 11.2 delivered before accounts (owner decision "P"); the spine's deferred line on `POST /pronostics` now records decision G.
- source_spec: `_bmad-output/implementation-artifacts/spec-11-2-pronostic-publie-par-palier.md`
  summary: The caller's tier is read from env `PALIER_PAR_DEFAUT` (default `expert`) by `palier_appelant()` in `backend/app/api/deps_droits.py`; stories 8.1/9.2 replace that dependency's body with the account's tier, and story 9.2 moves `HORIZONS_PAR_PALIER` into `fixtures/acces_paliers.json`.
  evidence: Story 11.2 ships the per-tier payload with one process-wide tier; `docker-compose.yml` does not pass `PALIER_PAR_DEFAUT`, so production serves Expert (unchanged behaviour except the `/partants` envelope).

- source_spec: `_bmad-output/implementation-artifacts/spec-courses-suivies-par-compte.md`
  summary: `compteIdProvider` maps every non-`AsyncData` auth state (including a reload that still holds the previous value) to null, so any auth refresh briefly empties followed races and disables the star.
  evidence: `auth_provider.dart` `compteIdProvider` reads only `AsyncData`; the followed-races provider resets on null (pre-existing provider, surfaced by review).
- source_spec: `_bmad-output/implementation-artifacts/spec-courses-suivies-par-compte.md`
  summary: The local cache has no `onDowngrade` policy, so reinstalling an older build fails to open the cache and drops programme and history to "no cache".
  evidence: `DatabaseHelper.optionsOuverture` sets `onCreate`/`onUpgrade` only; true since version 2.

## Deferred from: code review of spec-7-1-alembic.md (2026-12-01)

- Row-loss check in `scripts/demarrer_api.py` refuses any future revision that deliberately drops, merges or deduplicates rows; add a per-revision allow-list when the first such revision is written.
- On a database older than the dedup/rebuild steps, the last `Repository._migrate()` deletes duplicate or orphan rows, so startup is refused after the file was changed in place (backup kept, fail-safe); today's production already went through those steps.
- `migration.sauvegarder` reuses an existing `.avant-<head>.bak` without checking it matches the current data (e.g. re-migration after restoring an older backup).
- Startup on the ~1.9 GB database: no free-space margin for batch table rebuilds, no SIGTERM handling while `demarrer_api.py` is PID 1 before `execv`, no healthcheck `start_period`; address with the deployment runbook (7.3).
- `migration.etat_base` treats any non-empty unversioned database as `ANCIEN_FORMAT`; a wrong `DATABASE_URL` pointing at another SQLite file would get `_migrate()` and a baseline stamp. Check for the expected tables first.

## Deferred from: code review of spec-7-8-fermer-api-deployee.md (2026-12-01)

- `deploy/firewall/acces_restreint.sh` never checks that `iptables` is the backend (legacy or nft) Docker uses; on a mismatch the rules land in a table published traffic never crosses and the script still reports success. Check it with the VPS verification (story 7.3).
- Port 8000 is hard-coded in `acces_restreint.sh` and published separately in `docker-compose.yml`; a change to the compose mapping would silently stop the filtering.
- `AccesRestreintMiddleware` leaves no trace of refused requests (no counter, no log line without the secret) and has no rate limiting; revisit with accounts (epic 8) or the reverse proxy (7.3).
- Story 7.8 AC3: run the smoke procedure of `docs/acces-restreint.md` on the VPS (firewall layer installed, two runs leave one jump rule, 6 refused calls + `/health`) and record the outcome in `spec-7-8-fermer-api-deployee.md`. Owner decision 2026-12-02: done with the VPS deployment (story 7.3), once the owner has provided VPS access.

## Deferred from: code review of spec-11-1-pronostics-publies-ajout-seul.md (2026-12-02)

- The ML version covers the three artifact sha256 only: a fix in inference or combination code with unchanged artifacts keeps the same version, so its recompute is refused by `uq_prediction_runs_ml_version`. Add a code version to the formula when such a fix happens.
- No database rule ties `raison_indisponible` to `statut` (required when `indisponible`, null when `publie`, declared codes only); add a CHECK with the PostgreSQL port (7.2).
- Insert-only is enforced by `Repository` and tests only; `PredictionRun.chevaux` keeps a `delete-orphan` cascade. PostgreSQL roles/RLS (7.2) close it.

## Deferred from: code review of spec-11-2-pronostic-publie-par-palier.md (2026-12-02)

- `routes_pronostics`, `routes_dashboard` and `routes_analyse` are not filtered by tier; they sit behind the 7.8 secret today. Audit them when accounts and tiers arrive (8.1/9.2).

- source_spec: none
  summary: Story 7.2-B — one-off job `migrer_vers_postgresql` (row counts per table, SQLite kept read-only), `postgres` service in docker-compose with one DATABASE_URL per service, encrypted daily `pg_dump`, then production cutover on the VPS (2 GB RAM: measure memory first, small shared_buffers).
  evidence: Split from story 7.2 on 2026-12-24 (owner decision): 7.2-A (schemas, roles, grants, schema_translate_map, tests on a local PostgreSQL) ships without touching production; B needs SSH access to the VPS, blocked from the owner's current network.

- source_spec: none
  summary: Story 7.2-C — every instant column becomes `timestamptz`; naive-time defaults (`cotes_instantanees.pris_le`, `cote_direct_le`, `routes_pronostics.maintenant()`) write aware instants (AD-12).
  evidence: Split from story 7.2 on 2026-12-24 (owner decision): independent of the schema/role work of 7.2-A and of the cutover of 7.2-B.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2a-postgresql-schemas-roles.md`
  summary: No CI runs the suite against PostgreSQL — the 7.2-A grant, RLS, search_path and dialect tests only run when someone starts a postgres:17 container and sets TEST_POSTGRES_URL by hand.
  evidence: Verification-gap review (2026-12-24) found no CI config in the repo; reverting a grant, the search_path or the purge order would pass the default SQLite-only pytest run. Needs a CI pipeline (bmad-testarch-ci) or a mandatory pre-merge step.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2a-postgresql-schemas-roles.md`
  summary: Before 7.2-B cutover, decide FORCE ROW LEVEL SECURITY (or a startup check that services never connect as the table owner) and ALTER DEFAULT PRIVILEGES FOR ROLE <migration user>, since RLS and default grants silently stop applying if a service or a later migration runs as another user.
  evidence: Blind and edge-case reviews of 7.2-A; LOGIN users do not exist until 7.2-B, so the risk only becomes real at cutover. Listed in docs/postgresql-dev.md.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2c-timestamptz.md`
  summary: `pmu_client._epoch_ms_to_date` (performance and race dates) still derives the date from the host time zone; it should take the Europe/Paris date explicitly.
  evidence: 7.2-C review (2026-12-24). It returns a `Date`, which the 7.2-C spec put out of scope; on a non-Paris host a performance run late in the evening can get the wrong day.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2c-timestamptz.md`
  summary: Day and hour gates use the UTC date and hour (scheduler `ingestion_due`/`INGEST_HOUR`, `predict.predire_courses_a_venir`, `cotes_instantanees` day set, `bilan_pronostics.ecrire_si_du`/`BILAN_HEURE`), while `pronostics_ml.jour_programme` uses the Paris day; decide whether all of them should follow the Paris race day.
  evidence: 7.2-C review (2026-12-24). Unchanged in the UTC container, but between 00:00 and 01:00/02:00 Paris the UTC date is still the previous day; changing it is an owner decision (spec Ask First).

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2c-timestamptz.md`
  summary: Alembic autogenerate renders the `InstantUTC` TypeDecorator as `app.data.base_donnees.InstantUTC()` without an import in new revisions; add a `render_item` hook or an import in `script.py.mako`.
  evidence: 7.2-C review (2026-12-24); no revision was autogenerated yet, so nothing is broken today.

- source_spec: none
  summary: Remaining low findings of the 7.2-A audit (2026-12-26): `search_path=courses,public` while the migration never runs `REVOKE CREATE ON SCHEMA public FROM PUBLIC` (harmless on PostgreSQL 15+, a shadowing risk on older servers); no index on `participations.cheval_id` nor `performances_historiques.participation_id` (each delete scans the table, no cascade); `role_api` and `role_ingestion` can update `courses.heure_depart`, which moves the freeze time of published forecasts (track in 7.10 or lock once a forecast exists); `search_path` set through libpq `options` does not survive PgBouncer transaction pooling (decide in 7.2-B).
  evidence: Phase 1 audit of d4af039; N1 (rows appended to a published run) fixed by revision 0003_pronostics_scelles, E1 (table owner bypasses RLS) left to 7.2-B.

- source_spec: none
  summary: Story 7.2-B2 — `postgres` service in docker-compose with one DATABASE_URL per service (LOGIN users from 7.2-B1), daily `pg_dump` encrypted with `age` (public key on the host, copies outside the container, documented test restore), and the pre-migration backup in `demarrer_api.py` on PostgreSQL (refused today).
  evidence: Split from 7.2-B on 2026-12-26 (owner decision): independently shippable after 7.2-B1, which provides the users and the startup guard.
  resolved: Split again on 2026-12-27. The encrypted backup half is done in 7.2-B2a (spec-7-2b2a-sauvegarde-chiffree.md): `sauvegarde_user` (`pg_read_all_data`, BYPASSRLS, `DATABASE_URL_SAUVEGARDE`), `backend/Dockerfile.sauvegarde`, `app/jobs/sauvegarder_postgresql.py` (snapshot, `pg_dump | age`, manifest, rclone copy checked by SHA-256, 7/4/6 retention), `app/jobs/restaurer_postgresql.py` (verified restore off the VPS, RTO report), procedure in `docs/sauvegarde-postgresql.md`. The compose service, per-service URLs, scheduling and the pre-migration backup on PostgreSQL remain in 7.2-B2b (entry below).

- source_spec: none
  summary: Story 7.2-B3 — one-off job `migrer_vers_postgresql`: copy the SQLite data into PostgreSQL at head, identical row counts per table, sequences reset, SQLite kept read-only until the owner validates.
  evidence: Split from 7.2-B on 2026-12-26 (owner decision); needs the table-owner model of 7.2-B1 (owner policies SELECT and INSERT under FORCE RLS) to copy forecasts.
  resolved: Done in 7.2-B3 (spec-7-2b3-migration-donnees.md) — `backend/app/jobs/migrer_vers_postgresql.py`, journal `migration_donnees.journal_import`, procedure in `docs/migration-sqlite-postgresql.md`. The `participations.incident` length blocker (entry below) is resolved by revision `0006_incident_elargi` (`varchar(64)` on PostgreSQL); a representative run on a target exactly at head (`hippique_b3_head`, 2026-12-27) gave 45/45 checks OK, exit 0. An earlier run with the column widened by hand had already proved copy + kill + resume (45/45).

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b3-migration-donnees.md`
  summary: BLOCKER for 7.2-B4 — `participations.incident` is `VARCHAR(16)` but production holds 105,316 longer values (`DISQUALIFIE_POUR_ALLURE_IRREGULIERE` 35 chars, `DISQUALIFIE_POTEAU_GALOP` 24). SQLite ignores the length, PostgreSQL rejects it, so `migrer_vers_postgresql` refuses the real data before any write (exit 2). Needs a model change and an Alembic revision widening the column (e.g. `VARCHAR(64)`), or a decision to map these raw statuses to short codes in SQLite first. Owner decision ("Ask First" in the spec).
  resolved: Owner decision of 2026-12-27 — revision `0006_incident_elargi` widens `incident` to `varchar(64)` in `participations` and `performances_historiques` on PostgreSQL (SQLite unchanged). Representative run on a target exactly at head (`hippique_b3_head`, 2026-12-27): 45/45 checks OK, exit 0, long codes copied as-is (105,139 + 177); ingestion of the 35-character code covered by a PostgreSQL test.
  evidence: Pre-copy value check of 7.2-B3 on the representative copy (2026-12-27); `repository.save_partants`/`update_resultats` store `partant.incident` raw, unlike `performances_historiques.incident` (one-letter codes).

- source_spec: none
  summary: Story 7.2-B4 — production cutover on the VPS: read-only audit and RAM measurement first, then single-writer switch (stop SQLite writers, migrate, verify counts, start services on PostgreSQL), with a written rollback to the kept SQLite file.
  evidence: Split from 7.2-B on 2026-12-26 (owner decision); needs SSH access to the VPS, blocked from the owner's current network, and 7.2-B1 to B3.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b1-utilisateurs-login.md`
  summary: The account guard accepts any single application role; it should also check the role expected by the service (ingestion job with `api_user` passes today and fails later on permissions). Wire it with the per-service URLs in 7.2-B2.
  evidence: Edge-case review of 7.2-B1 (2026-12-26); `verifier_compte_service` has no notion of which service is calling.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b1-utilisateurs-login.md`
  summary: The api's account is checked only by `scripts/demarrer_api.py`; an api started directly with uvicorn (dev, or a compose `command:` override) or with `--sans-serveur` never checks `DATABASE_URL`. Add the guard to the app lifespan and set `APP_ENV=production` on every compose service in 7.2-B2.
  evidence: Blind and verification-gap reviews of 7.2-B1 (2026-12-26); only the `api` service sets APP_ENV in docker-compose.yml today.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b1-utilisateurs-login.md`
  summary: TRUNCATE on `prediction_runs`, `prediction_chevaux` and `cotes_instantanees` is not covered by RLS and remains an owner right; a BEFORE TRUNCATE trigger raising an error would block an accidental wipe by the migration step.
  evidence: Blind review of 7.2-B1 (2026-12-26); the spec's Design Notes accept TRUNCATE as an owner right, the owner can still drop the trigger, so it is defence in depth only.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b1-utilisateurs-login.md`
  summary: Six LOGIN users with `CONNECTION LIMIT 20` allow 120 connections, above PostgreSQL's default `max_connections=100`; size limits, pools and `max_connections` together with the VPS RAM measurement in 7.2-B4.
  evidence: Blind review of 7.2-B1 (2026-12-26); the VPS has 2 GB RAM.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b1-utilisateurs-login.md`
  summary: Provisioning checks the memberships each provisioned user holds, but not who else is a member of `role_proprietaire` or of the application roles; a role added there by hand goes unnoticed until one of its services starts (and never, for an admin-only login). Report unexpected members on each provisioning run.
  evidence: Blind review of 7.2-B1 (2026-12-26).

- source_spec: none
  summary: Story 7.2-B2b — `postgres` service in docker-compose (internal network, no published port, healthcheck, memory limits) with one DATABASE_URL per service (LOGIN users from 7.2-B1), APP_ENV=production on every service, and scheduling of the 7.2-B2a backup job.
  evidence: Split from 7.2-B2 on 2026-12-27 (owner decision, Phase 9): the encrypted backup and tested restore (B2a) ship first; the compose service is an independent deliverable.
  resolved: Done in 7.2-B2b (spec-7-2b2b-compose-postgresql.md, 2026-12-27): `docker-compose.postgresql.yml` overlay (postgres 17.12 pinned by digest, no `ports:`, one `secrets/postgresql/<service>.env` per service, `sauvegarde` daily loop, `outils` profile), hardening of `docker-compose.yml` (`init`, grace period, APP_ENV, measured memory limits, healthchecks). The pre-migration backup on PostgreSQL in `scripts/demarrer_api.py` is still refused (entry below).

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b3-migration-donnees.md`
  summary: The import journal `migration_donnees.journal_import` has no end of life: it stays in the production database and in the 7.2-B2a dumps. Decide to archive or drop it once the owner has validated the switch (7.2-B4); dropping it is "Ask First" in the spec.
  evidence: Review of 7.2-B3 (2026-12-27); the journal is kept as evidence by design and excluded from Alembic.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b3-migration-donnees.md`
  summary: The `<table>.structure` check does not compare column types, lengths or nullability, nor RLS, FORCE RLS, policies or the seal trigger: a target at the head revision but altered by hand passes (seen with the hand-widened run). The 7.2-B2a restore checks should cover this, and the copy tool may reuse them.
  evidence: Review of 7.2-B3 (2026-12-27); `controles_structure` checks indexes, unique, check and foreign-key constraints and their validation only.
  resolved: Partly, in 7.2-B2a — the restore tool checks column types, lengths, nullability and defaults against the backup manifest, exact grants of the 7.2-A/B1 matrix (and 0007), RLS and FORCE RLS, the 16 policies, and the seal trigger (with a refused test INSERT). The copy tool itself still runs only its own checks; it may call `restaurer_postgresql.controles_droits`, `controles_rls` and `controles_scellement`.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b3-migration-donnees.md`
  summary: Writer exclusion (service users and other `migration_user` sessions) is checked only at startup. 7.2-B4 must guarantee that no service connects during the copy (REVOKE CONNECT, or services stopped and not restarted), or the tool must re-check before each batch.
  evidence: Review of 7.2-B3 (2026-12-27); `verifier_cible` runs once per pass.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b3-migration-donnees.md`
  summary: `verifier_valeurs` only checks text length and NUL characters. Other SQLite type-affinity surprises (text stored in an Integer or Float column, an integer beyond int4, an unreadable date) would fail mid-copy with exit 1 instead of a refusal before any write.
  evidence: Review of 7.2-B3 (2026-12-27); none seen on the representative copy (45/45 at head).

- source_spec: `_bmad-output/implementation-artifacts/spec-fix-dates-civiles-paris.md`
  summary: The ML features built on 2026-11-16 include the shifted duplicates and the history rows dated the day before. Whether to retrain once the history is corrected is an owner decision, to be made from the daily bilans.
  evidence: Representative copy (2026-12-27, hardened rule): 29,809 proven shifts, 24,229 duplicates quarantined and 5,580 rows re-dated by `corriger_dates_historique`; 2 conflicts left as they are.

- source_spec: `_bmad-output/implementation-artifacts/spec-fix-dates-civiles-paris.md`
  summary: 37,599 history rows are unverifiable (no race of the horse at that track on the day or the day after; 36,109 from 2026), including 2,173 that still form a J/J+1 pair with another row. Re-dating them or refetching them is "Ask First" in the spec.
  evidence: Simulation then apply on the representative copy (2026-12-27); the evidence query for J/J+1 pairs goes from 26,409 to 2,180 (2,173 with an unverifiable day-J row, 5 with a correct day-J row, 2 conflicts: next-day race with a different distance, left as they are).

- source_spec: `_bmad-output/implementation-artifacts/spec-fix-dates-civiles-paris.md`
  summary: Mobile cache: a programme cached before this fix may hold a naive `heure_depart`; `CourseSummary.fromCacheMap` now rejects it, so `getProgramme` returns an empty list for that day until the programme is refreshed from the API. `CourseSuivie.fromCacheMap` still reads a naive instant as device-local time; align it with the UTC-or-offset rule later.
  evidence: `mobile/lib/models/course_summary.dart` (`_instantUtc` throws `FormatException` on a naive string); `CourseSuivie` untouched by the fix.

- source_spec: `_bmad-output/implementation-artifacts/spec-fix-dates-civiles-paris.md`
  summary: Performance: `corriger_dates_historique --appliquer` writes the quarantine and re-dates row by row (one INSERT … SELECT and one UPDATE per row, each checked), about 2 minutes on SQLite for ~30,000 rows. Acceptable for a one-shot correction; batch it if the job is ever run regularly.
  evidence: Apply on a fresh copy of the representative copy (2026-12-27): 98 s in all, including the backup (~13 s) and the two full analyses.

- source_spec: `_bmad-output/implementation-artifacts/spec-fix-dates-civiles-paris.md`
  summary: Duplicates always keep the J+1 twin, even when the quarantined row carries information the twin lacks (a `participation_id`, a non-imputed rank, an incident). Decide a merge rule (which fields to take from the quarantined row) before retraining on the corrected history.
  evidence: Loop 1 apply on the representative copy: 6,170 of the 24,229 quarantined duplicates differ from their twin in rank or field size; the quarantine keeps every value, so a merge can still be done later.

- source_spec: `_bmad-output/implementation-artifacts/spec-fix-dates-civiles-paris.md`
  summary: The dedicated backup `hippique.db.avant-correction-dates-<UTC>.bak` is a plain, unencrypted full copy of the database, kept forever next to it (no rotation, by owner decision). Attach it to the retention and encryption rules of 7.2-B2a (encrypted backups) and 7.2-B4 (cutover clean-up).
  evidence: `corriger_dates_historique.sauvegarder_sqlite`; 1.9 GB file on the representative copy.

- source_spec: `_bmad-output/implementation-artifacts/spec-fix-dates-civiles-paris.md`
  summary: On SQLite, `INTEGER PRIMARY KEY` without `AUTOINCREMENT` may reuse the largest id after a delete: a history row deleted into quarantine with the current max id can see its id given to a new row, weakening the `id_origine` / `id_conservee` traceability (and a later quarantine of that new row would collide on the unique `id_origine`, refusing the correction).
  evidence: `models.PerformanceHistorique.id` (SQLite rowid semantics); PostgreSQL sequences never reuse ids.

- source_spec: `_bmad-output/implementation-artifacts/spec-fix-dates-civiles-paris.md`
  summary: `pronostics_ml.heure_paris` still reads a naive instant in `FUSEAU_HORLOGE`, which defaults to the system zone (`astimezone()`), whereas `base_donnees.jour_paris` reads a naive instant as UTC. Align both on one rule for naive instants.
  evidence: `backend/app/jobs/pronostics_ml.py` (`heure_paris`, `FUSEAU_HORLOGE = None`) vs `backend/app/data/base_donnees.py` (`jour_paris`).

- source_spec: `_bmad-output/implementation-artifacts/spec-fix-dates-civiles-paris.md`
  summary: The correction compares `hippodrome` and `discipline` strictly between `courses` and `performances_historiques`. Part of the 37,599 unverifiable rows may be label variants (accents, case, sponsor names, discipline spelled differently) rather than missing races. Measure the variants before deciding to re-date or refetch them.
  evidence: Classification rule in `corriger_dates_historique._requete` (equality joins on `hippodrome`, `meme_course` on `discipline`).

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2a-sauvegarde-chiffree.md`
  summary: No off-host object-storage provider is chosen yet ("Ask First"). Until it is, the backup job has nowhere to copy to in production; choose it (bucket-scoped key, object lock or versioning if offered) before 7.2-B2b schedules the job.
  evidence: The representative proof used a disposable local S3 endpoint (2026-12-27).

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2a-sauvegarde-chiffree.md`
  summary: The spec named MinIO for the local S3 proof, but the official MinIO images could not be pulled (Docker Hub `minio/minio` gone, `quay.io/minio/minio` requires login); the proof and the image tests used `rclone serve s3` (same pinned rclone, S3 protocol) as the isolated endpoint. Re-run the proof against the chosen provider before 7.2-B4.
  evidence: Implementation of 7.2-B2a (2026-12-27).

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2a-sauvegarde-chiffree.md`
  summary: The `age` v1.4.0 archive is pinned by a SHA-256 computed on first download (trust on first use); the release also ships a Sigsum `.proof` that is not verified. rclone's archive is checked against its published SHA256SUMS. Verify the age proof, or build age from source, before production.
  evidence: `backend/Dockerfile.sauvegarde` (ARG AGE_SHA256).

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2a-sauvegarde-chiffree.md`
  summary: The monthly off-host restore is a manual procedure (docs/sauvegarde-postgresql.md); nothing reminds the owner or records the result. Add a reminder and a log of restore reports (date, backup, RTO, checks).
  evidence: Design Notes of the spec: only a restore proves a backup.


- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2a-sauvegarde-chiffree.md`
  summary: Backup authenticity. The manifest SHA-256 only detects accidental corruption; anyone with write access to the bucket can replace a dump and its manifest together. Sign the manifest (and so the dump digest) with an offline key, and verify the signature in the restore tool.
  evidence: Review loop 1 of 7.2-B2a (2026-12-27); documented in docs/sauvegarde-postgresql.md (Risques et limites).

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2a-sauvegarde-chiffree.md`
  summary: No freshness monitoring or alert. A failing backup job (exit code 1) is visible only in its logs. With the 7.2-B2b scheduling, alert on a non-zero exit and on a missing backup (newest complete local and remote backup older than ~26 h).
  evidence: Review loop 1 of 7.2-B2a (2026-12-27).

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2a-sauvegarde-chiffree.md`
  summary: The backup image is amd64 only. An arm64 build needs the age arm64 archive pinned by a verifiable checksum (not verifiable today: TOFU, see the age entry above) and the rclone arm64 sum.
  evidence: `backend/Dockerfile.sauvegarde` (linux-amd64 archives); review loop 1 of 7.2-B2a.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2a-sauvegarde-chiffree.md`
  summary: A failed restore (after `pg_restore` started) leaves the NOLOGIN roles and a partial database in the disposable instance; the documented fix is to throw the instance away. Add a `--nettoyer` option that drops the partial database and the roles it created.
  evidence: `restaurer_postgresql.restaurer` (message "base partiellement créée"); review loop 1 of 7.2-B2a.

## Deferred from: implementation of spec-7-2b2b-compose-postgresql.md (2026-12-27)

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2b-compose-postgresql.md`
  summary: Autoheal. A stale heartbeat (or a failed `/health`) only marks the container `unhealthy`; Docker never restarts it. Decide whether to restart unhealthy services (an autoheal container needs the Docker socket, which is root on the host: "Never" in this spec) or to alert only (freshness alert entry above).
  evidence: Spec 7.2-B2b, Boundaries ("A failed check only marks the service unhealthy; it does not restart it") and Never (no Docker socket).

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2b-compose-postgresql.md`
  summary: Graceful finish of a pass on SIGTERM. With `init: true`, tini relays SIGTERM and the loops (ingestion, cotes, pronostics) end at once (exit 143): the transactions keep the database consistent, but a pass or a batch in progress is lost and redone at the next start. Add a SIGTERM handler that lets the current pass finish (within the 20 s grace period) before exiting.
  evidence: Trial `b2b-essai` (2026-12-27): `docker compose stop` in 2.7 s, every service exits 143, none 137.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2b-compose-postgresql.md`
  summary: Pre-migration backup on PostgreSQL. `scripts/demarrer_api.py` still refuses to migrate a non-empty PostgreSQL database that is behind `head` (`migration.sauvegarder` is SQLite-only); an empty database is migrated without backup. Before the first schema change after the cutover, run the 7.2-B2a job (or a `pg_dump`) from the api start-up step, or document a manual backup step.
  evidence: `backend/app/data/migration.py` (`sauvegarder`), `docs/postgresql-dev.md` table "Sauvegarde avant migration"; not in the 7.2-B2b spec tasks.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2b-compose-postgresql.md`
  summary: First provisioning needs placeholder secret files. The overlay requires every `secrets/postgresql/<service>.env` even for `docker compose run provisionnement` (Compose loads the whole project), so the bootstrap writes placeholders (`DATABASE_URL=a-provisionner`, an invalid URL that makes a service fail loudly rather than fall back to SQLite). A provisioning path without placeholders (separate compose file for the admin tools) would be simpler.
  evidence: `docker compose config` with a missing `cotes.env` fails even when only `provisionnement` is selected (Compose v5.8.1, 2026-12-27).

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2b-compose-postgresql.md`
  summary: The `sauvegarde` image has no `image:` name in the VPS override (commit 7667310, kept out of this branch). B4 must add `sauvegarde: { image: ... }` to the VPS override (the VPS starts with `--no-build`) and load that image on the VPS with the backend image.
  evidence: `docker-compose.postgresql.yml` (`sauvegarde.build`); `git show 7667310:deploy/vps/docker-compose.override.yml`.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2b-compose-postgresql.md`
  summary: Measure the longest real pass of each loop (morning ingestion with PMU delays, ML pass) against the heartbeat thresholds (3600 / 1800 s), or beat inside long steps; a healthy but long pass is otherwise shown `unhealthy`.
  evidence: The heartbeat is written once per pass (`scheduler.py`, `pronostics_ml.py`); review loop 1 of 7.2-B2b.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2b-compose-postgresql.md`
  summary: The daily backup job has no overall timeout; a hung `pg_dump`, `age` or `rclone` keeps the loop beating (container healthy) with no backup. Add a maximum job duration (SIGINT then kill, counted as a failure).
  evidence: `sauvegarde_quotidienne.lancer_job` waits without limit; review loop 1 of 7.2-B2b.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2b-compose-postgresql.md`
  summary: A backup failure is kept in memory only: a restart loop starts a new `pg_dump` on every start, and retries run every hour all day, during racing hours. Persist the last failure (marker in `/sauvegardes`) and consider a retry window outside racing hours.
  evidence: `echec_le` in `sauvegarde_quotidienne.boucle`; `restart: unless-stopped`; review loop 1 of 7.2-B2b.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2b-compose-postgresql.md`
  summary: Per-service memory limits add up to about 2.8 GB on a 2 GB VPS (overcommit, no host-OOM protection). Measure the real total after the cutover, document the budget, and decide on swap or tighter limits.
  evidence: limits api 512 + ingestion 384 + cotes 256 + pronostics 640 + postgres 768 + sauvegarde 256 MiB; rehearsal total about 1.2 GB (docs/bascule-postgresql.md §2).

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2b-compose-postgresql.md`
  summary: "One URL per service" depends on the shared `.env` holding no `DATABASE_URL*`; only documentation enforces it. Make the start-up account guard refuse any `DATABASE_URL_*` other than the service's own in PostgreSQL mode.
  evidence: Every app service still loads `.env` in the overlay; review loop 1 of 7.2-B2b.

## Deferred from: cutover rehearsal v2 (docs/bascule-postgresql.md, 2026-12-28)

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2b-compose-postgresql.md`
  summary: Before the cutover (P13), the daily backup loop must count a day as done only when the remote copy is verified. The B2a job writes the local manifest before the remote copy, `sauvegarde_quotidienne` reads "done today" from it, and the hourly retry lives in memory only: after a remote-copy failure and a restart, the day stays without an off-host copy until the next day.
  evidence: Rehearsal v2: remote copy failed (rclone `mkdir /distant: permission denied`), the service restarted, logged "dernière réussite locale : 2026-12-28" and did not retry.
  resolved: Fixed via spec-7-2-p13-sauvegarde-copie-distante.md (P13 lifted once merged into `main`) — the job writes `.derniere-copie-distante.json` right after its own pair is verified remotely (before catch-up and retention; write failure = step "marqueur", exit 1); the loop reads only that marker, re-reads it every turn and after every job (success = marker written by that job, midnight-safe), and persists failures in `.dernier-echec` (future-dated ignored, previous-day removed). The rehearsal case (failure, restart 20 min later) is a test in backend/tests/test_sauvegarde_quotidienne.py.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2b2b-compose-postgresql.md`
  summary: The VPS override must name an image for `outils` and `provisionnement` too (not only `sauvegarde`): all three have `build:` only and the VPS starts with `--no-build` and has no sources (P12, B4).
  evidence: Rehearsal v2, `docker compose --profile outils config` with an override mimicking commit 7667310.

## Deferred from: review of spec-7-2-p13-sauvegarde-copie-distante.md (2026-12-28)

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2-p13-sauvegarde-copie-distante.md`
  summary: Alert on the age of `.derniere-copie-distante.json` (for example older than 26 h) through the healthcheck or an external probe. A catch-up or retention failure that repeats every day, or a marker that stops moving forward, shows up today only as one ERROR log line, and the container stays healthy.
  evidence: Review loop 1 of the P13 fix; see also the earlier freshness-alert entry.

- source_spec: `_bmad-output/implementation-artifacts/spec-7-2-p13-sauvegarde-copie-distante.md`
  summary: If writing the success marker fails on every try (marker-only EACCES or ENOSPC), the loop makes a new dump and remote upload every hour until midnight, with no retention. Consider detecting that today's verified pair already exists and writing the marker for it instead of dumping again.
  evidence: Edge-case review of the P13 fix (`sauvegarder()`, step "marqueur").
