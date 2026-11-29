# Epic 11 Context: Published forecasts and snapshots in the app

<!-- Compiled from planning artifacts. Edit freely. Regenerate with compile-epic-context if planning docs change. -->

## Goal

Every morning at a fixed time, then at H-60, H-30, H-15 and H-10 before each start, the server publishes a forecast per race that nobody can rewrite. The app shows that published forecast by default, with its time and source, at the most recent horizon the user's tier allows. Value, Kelly stake, combinations and the Multi are computed on the phone from it. Expert accounts keep a clearly labelled expert mode that uses their own scoring-engine settings. This is what the paid tiers sell. Because forecasts are insert-only and published before the start, the dashboard can prove they were made before the race (calibration metric). The architecture calls this "gate A": the published set is the default active probability set.

## Stories

- Story 11.1: Published forecasts and snapshots, insert-only
- Story 11.2: The published forecast served with the race, per tier
- Story 11.3: Published forecast shown by default, expert mode apart
- Story 11.4: A non-runner on a published forecast ("ajusté")
- Story 11.5: The Multi on the active probability set

## Requirements & Constraints

- **Morning forecast:** published at a fixed hour `PRONOSTICS_HEURE`, expressed in Europe/Paris and converted to UTC by the scheduler, DST switches included. Every French race of the day gets one before the first race: win probability and rank per runner, `modele_version`, `donnees_le`, `en_evaluation`. If a race cannot be computed, it gets an `indisponible` row with a declared reason code. A value is never invented.
- **Snapshots:** at H-60/H-30/H-15/H-10, `cotes` records the odds and `pronostics` publishes the recomputed forecast. A missing snapshot is logged and never filled in. The app then shows the last available snapshot that is allowed, with its time.
- **Never rewritten:** every publication has a UTC timestamp before its race's start. A corrected recompute is a new `modele_version` row, and both rows coexist.
- **Tier matrix:**
  - Gratuit gets the morning forecast plus a teaser (`apercu`) of the newest snapshot it cannot see.
  - Turfiste gets H-60/H-30/H-15, plus a teaser of H-10.
  - Expert gets everything, plus expert mode.
  - Visitors (no account) never get a forecast for a race that has not been run yet.
- **Forbidden fields are absent:** the server builds the response so that a field the tier does not allow is not in it at all. The app does not just hide it. For example, a Turfiste response contains no H-10 field at all.
- **Teaser (`apercu`):** carries only the number of horses whose rank changed, the horizon and the tier that unlocks it. No name, saddle number or probability.
- **Internal only:** the H-2 snapshot and `probabilite_fondamentale` are never served. An OpenAPI test enforces this.
- **Refresh:** the app re-reads the forecast when a race is opened or on pull-to-refresh, never in the background.
- **Fallbacks:**
  - A race with no published forecast (photo import, manual entry, race not ingested, tomorrow's race before the morning publication) uses the scoring engine at default parameters for paid tiers. The screen says so.
  - A Gratuit account is told when the morning forecast will be published.
- **Times:** all times are stored and sent as UTC ISO-8601 with an offset. They are displayed in the device's time zone (Africa/Douala at launch), never in the server's. Tests inject a time zone.

## Technical Decisions

- **Storage:**
  - Published forecasts are `prediction_runs` (variante `ml`) plus `prediction_chevaux`.
  - Snapshots are `cotes_instantanees`.
  - Both are insert-only. `repository.py` has no update or delete methods for them.
- **New `prediction_runs` columns (Alembic revision in schema `courses`):**
  - `modele_version text not null`. Existing rows are backfilled from the job artifacts, or set to `inconnue`.
  - `donnees_le timestamptz`
  - `en_evaluation boolean not null default true`
  - `statut text not null default 'publie'`, with the check `statut in ('publie','indisponible')`
  - `raison_indisponible text null`
  - An `indisponible` row has no `prediction_chevaux` rows and no probabilities.
- **Unique index:** the partial unique index becomes `(course_id, horizon, modele_version) WHERE variante = 'ml'`. It is declared with both `sqlite_where` and `postgresql_where`. The models/migrations agreement test (empty autogenerate diff) must stay empty. Every schema change goes through Alembic only.
- **PostgreSQL roles and RLS:**
  - Only `role_pronostics` inserts `ml` rows.
  - Only `role_cotes` inserts snapshots.
  - `role_api` may insert only `app` rows and no snapshots.
  - `role_ingestion` writes neither.
  - No application role has UPDATE or DELETE.
  - All of this is tested per role on a real PostgreSQL.
- **Payload:** one typed `pronostic_publie` object (`horizon`, `modele_version`, `donnees_le`, `en_evaluation`, `chevaux[{num_pmu, probabilite, rang}]`) plus an optional `apercu` (`chevaux_changes`, `horizon`, `palier_requis`).
  - It is served on `GET /courses/{id}/partants` and in the race context of `GET /courses`.
  - It never carries an array of all horizons, and never value or stake.
  - The tier is resolved by the single entitlements dependency from the `acces_paliers.json` mirror.
- **`POST /pronostics` (variante `app`, keyed by `installation_id`):** retired by default (410), and the dashboard stops reading `app`. If it is kept instead, it moves to the account + tier class and is keyed by `compte`. Either way the owner's decision is recorded. This is an assumption still to be confirmed by the owner.
- **Single downstream implementation:** value, Kelly, combinations and the Multi live only on the phone. They take whichever set is active as input: published, adjusted, expert mode or default scoring engine. Nothing downstream is duplicated, and the active set is never recomputed.
- **Non-runner renormalisation:**
  - Pure function `renormaliser_sans_non_partants(probabilites, non_partants)` in `backend/app/engine/` with a Dart twin in `mobile/lib/engine/`.
  - It removes the non-runners and divides by the sum of the remaining strengths (consistent with Plackett-Luce). The result sums to 1. It does no I/O.
  - Its test cases go in `fixtures/engine_cases.json`, replayed by both suites (parity through shared fixtures).
  - The server does not recompute on demand. The next snapshot replaces the adjusted set.
- **Multi:**
  - The Multi adapter takes the win probabilities of the active set and derives `top4` with the same Harville function as the scoring engine (shared cases). It never re-scores.
  - `identite_pronostic` (Python and Dart) carries `source_probabilites` = `{type:"publie", modele_version, horizon}` or `{type:"expert", parametres_hash}`. An adjusted set adds `ajuste: true`.
  - The default scoring engine counts as `expert`, with the hash of the default parameters. This is an assumption still to be confirmed by the owner.
  - `recommandation_consultee` and `pronostic_retenu` store it in `identite_json`, with no change to the local schema.
  - Each daily Multi log entry in `recommandation_multi` carries the `source_probabilites` of the set it used.
- **Gate B:** the benchmark condition is not met. The combined model beats the H-30 market but not the closing odds. So `en_evaluation` stays true and the « modèle en cours d'évaluation » label stays visible. Which benchmark applies is still an owner decision.

## UX & Interaction Patterns

- **The source is always stated** in the Classement tab header of the race screen:
  - « Pronostic de 14 h 35 · H-30 »
  - « Pronostic du matin (8 h 00) »
  - « modèle en cours d'évaluation » while `en_evaluation` is true
  - « Pronostic de 14 h 05 · H-60 — instantané H-30 indisponible »
  - « Moteur de scoring — pas de pronostic publié pour cette course »
  - « Mode expert — vos réglages »
  - the suffix « · ajusté »
- **The race opens already ranked:** no "Calculer" button and no configuration step.
- **Expert mode:** toggled from the ⋮ menu of the race screen, Expert tier only. The toggle does not exist below Expert. Expert-mode probabilities are never shown next to the published ones, and the two sets are never mixed without saying so.
- **Teaser banner:** one `teaser-banner` per race, the most recent one, on Classement or on the race card. For example: « Le classement a changé à H-10 pour 3 chevaux — palier Expert ». A tap opens Offres on the offers that unlock that horizon. No countdown. TalkBack reads it in full.
- **Non-runners:** marked from the Ajuster sheet (story 13.5), which is the same action as in the Multi. It works offline. « Annuler non-partant » restores the published set as received.
- **Offline:** the app shows the last cached set with its time. The cache stores `palier_recu` alongside the forecast.

## Cross-Story Dependencies

- 11.1 needs story 7.2 (one PostgreSQL role per service).
- 11.2 needs stories 8.1 and 8.2 (sessions) and stories 9.1 to 9.3 (tier resolver, `acces_paliers.json` mirror, cache with `palier_recu`).
- 11.3 needs 11.2 and story 9.4 (Offres, opened by the teaser banner).
- 11.4: the engine function can start now. The screen part waits for 11.3 and depends on the Ajuster sheet (13.5).
- 11.5 needs stories 5.14, 5.15, 5.20 and 6.7 (Multi engine, Dart identity, retained forecast, daily log).
- **Epic 13 relies on this epic:**
  - 13.4 uses the active set of 11.3.
  - 13.5 uses the renormalisation of 11.4.
  - 13.6 and 13.7 serve visitors the morning forecast of finished races only.
