---
title: 'Story 11.1 — published forecasts, insert-only (SQLite part)'
type: 'feature'
created: '2026-11-29'
status: 'done'
baseline_commit: 'd9ab965c7c0bb5ad490fb306a8e4dbed39a542af'
review_loop_iteration: 0
context:
  - '{project-root}/_bmad-output/implementation-artifacts/epic-11-context.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** A published ML forecast carries no model version, no data time and no status, so a corrected recompute cannot coexist with the first one, a race that could not be computed leaves no trace, and the morning hour follows the container clock (UTC) instead of Europe/Paris.

**Approach:** Owner-approved scope (2026-11-29, "S puis A"): deliver story 11.1 on the current SQLite schema mechanism (`Repository._migrate`), then story 7.1 (Alembic). PostgreSQL roles/RLS and the Alembic revision are deferred to 7.1/7.2. When the newest row of a race is `indisponible`, the read route falls back to the latest `publie` row (owner choice "b").

## Boundaries & Constraints

**Always:** Every `ml` row gets `modele_version` (not null), `donnees_le`, `en_evaluation` (true), `statut` in (`publie`,`indisponible`), `raison_indisponible`. An `indisponible` row has a declared reason code and zero `prediction_chevaux`. Unique `(course_id, horizon, modele_version) WHERE variante = 'ml'`, declared with `sqlite_where` and `postgresql_where`. No update or delete method on `prediction_runs`, `prediction_chevaux`, `cotes_instantanees`. A missing horizon snapshot is logged, never written nor filled. `PRONOSTICS_HEURE` is read in Europe/Paris, DST included.

**Ask First:** Changing the shape of `GET /courses/{id}/pronostic-publie`, `/partants` or `/courses`; any change to `docker-compose.yml`.

**Never:** Alembic, PostgreSQL roles/RLS (deferred). Tier filtering, `apercu` (11.2). Serving `probabilite_fondamentale` or H-2. Rewriting an existing row.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Normal publish | race computable | `publie` row with version, `donnees_le`, `en_evaluation=1`, chevaux | N/A |
| No runner left | `calculer` → None (matin or horizon) | one `indisponible` row, `raison_indisponible='partants_manquants'`, no chevaux; not retried for that version | logged once |
| Never computable | runners left but no feature rows (or no participations) until the start | retried every pass; at the last pass before the start (≤ 2 min), one `indisponible` row, `raison_indisponible='donnees_manquantes'` | logged once |
| Same version again | row exists for (course, horizon, version) | insert refused, existing row untouched | counted as already published |
| New model version | row exists under older version | new row inserted, both coexist; job publishes again for the current version | N/A |
| Missed snapshot | horizon passed without snapshot | no row | logged (existing) |
| Old DB | rows without new columns | columns added; `modele_version` backfilled from stored `parametres`, else `inconnue`; `statut='publie'`; old index replaced | N/A |
| Read, newest indisponible | h30 `indisponible`, h60 `publie` | route serves h60 | N/A |
| Read, only indisponible | no `publie` row | 404 « Aucun pronostic publié » | N/A |
| DST | Paris clock at `PRONOSTICS_HEURE` on both switch days | morning programme selected on Paris date/hour | N/A |

</frozen-after-approval>

## Code Map

- `backend/app/data/models.py:110-144` -- `PredictionRun`; index `uq_prediction_runs_ml_horizon` at :116-121 (sqlite_where only). Bool NOT NULL pattern: `rang_impute` :103 (`server_default="0"`). No CheckConstraint yet.
- `backend/app/data/repository.py:57-180` -- `_migrate`: `colonnes_app` ADD COLUMN loop :129-141, index creation :143-149 (no DROP logic). `enregistrer_pronostic_ml` :300-336 (IntegrityError → None). `horizons_publies` :244-251 (feeds `_a_publier`). `dernier_pronostic_publie` :253-298 (skips runs without chevaux; latest horizon then `cree_le`).
- `backend/app/jobs/pronostics_ml.py` -- `passage()` :213-266 writes via :247-249; `_signaler_sans_partant` :168-174; `_a_publier` :185+; `jour_programme` :126-129 (naive local hour); `_env_heure` :72-83; `parametres` incl. `etat_jusqu_au` :222 and `instantane_pris_le` :236.
- `backend/app/model/inference.py:61-69` -- `ModeleML.parametres()` gives `modele_sha256`, `rapport_sha256` (already stored in each run's `parametres` JSON → version source and backfill source).
- `backend/app/jobs/bilan_pronostics.py:86-90,106-108,221,243-247` -- ml readers: must ignore `indisponible` and count one row per horizon (latest `cree_le`).
- `backend/tests/test_pronostics_ml.py` -- fixture `repo` :82-84; `test_migration_ajoute_les_colonnes` :587; `test_un_seul_pronostic_ml_par_course_et_horizon` :611; `test_course_sans_partant_restant_signalee_une_fois` :637 (asserts no row → now one `indisponible` row); `test_jour_programme` :308.
- `backend/tests/test_routes_pronostic_publie.py`, `backend/tests/test_bilan_pronostics.py`, `backend/tests/test_cotes_instantanees.py:267-276` (index inspection pattern).
- `backend/requirements.txt` -- no `tzdata`; Windows venv cannot load Europe/Paris without it.

## Tasks & Acceptance

**Execution:**
- [x] `backend/app/data/models.py` -- add the five columns (`donnees_le` naive UTC DateTime), `CheckConstraint(statut in ...)`, replace index by `uq_prediction_runs_ml_version` on (course_id, horizon, modele_version) with `sqlite_where` + `postgresql_where`.
- [x] `backend/app/data/repository.py` -- `_migrate`: add columns (with defaults; CHECK on `statut`), backfill `modele_version` from `parametres` JSON, drop old index, create new one. `enregistrer_pronostic_ml` takes `modele_version`, `donnees_le`, `en_evaluation`; new `enregistrer_pronostic_indisponible(course_id, horizon, cree_le, modele_version, raison)`. `horizons_publies(course_id, modele_version)` filters on version (any statut). `dernier_pronostic_publie` ignores `indisponible`.
- [x] `backend/app/jobs/pronostics_ml.py` -- compute version once from the loaded model; write the new fields; on no runner write the `indisponible` row; `jour_programme` uses Europe/Paris time; declare reason codes as constants.
- [x] `backend/app/jobs/bilan_pronostics.py` -- filter `statut='publie'`, keep latest row per horizon.
- [x] `backend/requirements.txt` -- add `tzdata`.
- [x] `backend/tests/` -- one test per matrix row; a test that `Repository` exposes no update/delete on the three tables; adjust existing tests.
- [x] `_bmad-output/implementation-artifacts/deferred-work.md` -- add PostgreSQL roles/RLS per role test and Alembic revision + concordance test (7.1/7.2).

**Acceptance Criteria:**
- Given an existing production-like DB, when the API or job starts, then migration is idempotent (second start changes nothing) and existing rows keep their chevaux.
- Given the job publishes, then each new `ml` row has a non-null `modele_version` equal for all rows of one model load.


### Review Findings

Code review of commit 066fe40, 2026-12-02. The Alembic revision deferred to 7.1 is in 3810eb5 (columns, `ck_prediction_runs_statut`, partial unique index with both `*_where`, concordance test).

- [x] [Review][Decision] A race that cannot be computed sometimes leaves no trace — resolved 2026-12-02 (owner, option 1): new declared reason `donnees_manquantes`, written at the last pass before the start (`DELAI_DERNIERE_PASSE` = 2 min); matrix row added. with runners left but no feature rows (or no participations), `calculer` returns None and nothing is written: the race is retried every pass until its start and logged once. Only `partants_manquants` (all runners withdrawn) writes an `indisponible` row. Contradicts the matrix row "calculer → None → one `indisponible` row" and the epic ("a race that could not be computed gets an `indisponible` row with a declared reason code"). [backend/app/jobs/pronostics_ml.py:295-301]
- [x] [Review][Patch] `indisponible` horizon row loses its data time when every runner is NON_PARTANT: `donnees_le` is None although the snapshot was read; use the latest `pris_le` of the snapshot [backend/app/jobs/pronostics_ml.py:286-287]
- [x] [Review][Patch] `_inserer_run_ml` treats every `IntegrityError` (CHECK, NOT NULL, FK) as "already published"; only the unique-index conflict means that [backend/app/data/repository.py:517-523]
- [x] [Review][Patch] A model without a version logs an ERROR on every pass (every 30 s) all day; log once per model load [backend/app/jobs/pronostics_ml.py:267-270]
- [x] [Review][Patch] Production clock branch of `heure_paris` (`FUSEAU_HORLOGE = None`) is tested only where `time.tzset` exists, so never on the Windows dev machine; test it without `tzset` [backend/tests/test_pronostics_ml.py:839]
- [x] [Review][Patch] `arrivees_manquantes` status filter not proven: the test's race has an arrival, so it returns 0 whatever the filter; add a race with only an `indisponible` row and no arrival [backend/tests/test_bilan_pronostics.py:164]
- [x] [Review][Defer] PostgreSQL roles/RLS (only `role_pronostics` inserts `ml` rows, no UPDATE/DELETE) not implemented; insert-only enforced by `Repository` and tests only (ORM `delete-orphan` cascade still possible) — story 7.2 [backend/app/data/models.py] — deferred, pre-existing
- [x] [Review][Defer] The version covers the three artifact sha256 only: a fix in inference/combination code with unchanged artifacts keeps the same version, so its recompute is refused by the unique index [backend/app/data/repository.py:38-48] — deferred, pre-existing
- [x] [Review][Defer] No database rule ties `raison_indisponible` to `statut` (required when `indisponible`, null when `publie`, declared codes only); enforced in Python [backend/app/data/models.py:161-162] — deferred, pre-existing

## Spec Change Log

- Review 2 (2026-12-02, owner decision A1): matrix row "Never computable" added — a race with runners but no feature rows is marked `indisponible` (`donnees_manquantes`) at the last pass before its start instead of leaving no trace.

- Review 1 (2026-11-30): reviewers found the version ignored `params_sha256` (a params-only correction would keep the same version and never republish) and that a job fallback to `inconnue` collides with backfilled rows. Amended Design Notes (version formula, no publish under `inconnue`). Applied as a patch on the existing code, no re-derivation: the rest of the implementation was sound. KEEP: migration in `_migrate`, `horizons_publies` by version, route fallback to latest `publie`, bilan filters, DST tests.

## Design Notes

`modele_version = f"{modele_sha256[:8]}-{params_sha256[:8]}-{rapport_sha256[:8]}"` — deterministic from artifacts, so backfill derives the same value from each row's `parametres`; `inconnue` only for backfilled rows. The job never publishes under `inconnue`: no derivable version → error logged, pass skipped. `donnees_le`: horizon rows → `instantane_pris_le`; matin → 00:00 UTC of the day after `etat_jusqu_au` (history complete through that day). With Europe/Paris, `PRONOSTICS_HEURE=7` (compose) now means 07:00 Paris (06:00 UTC in winter, one hour earlier than today).

## Verification

**Commands:**
- `cd backend && .venv/Scripts/python.exe -m pytest -q` -- expected: all pass

## Suggested Review Order

**Model version and uniqueness**

- Entry point: version derived from the three artifact hashes; same function for backfill.
  [`repository.py:37`](../../backend/app/data/repository.py#L37)

- One unique slot per (race, horizon, version); CHECK on statut.
  [`models.py:122`](../../backend/app/data/models.py#L122)

- Job computes the version once and refuses to publish without one.
  [`pronostics_ml.py:265`](../../backend/app/jobs/pronostics_ml.py#L265)

**Migration of existing databases**

- Columns added, version backfilled from stored `parametres`, `inconnue` count logged.
  [`repository.py:166`](../../backend/app/data/repository.py#L166)

- Old index dropped and new one created in one transaction.
  [`repository.py:212`](../../backend/app/data/repository.py#L212)

**Writing: published vs unavailable**

- Insert-only publish; unknown horizon refused; duplicate returns None.
  [`repository.py:375`](../../backend/app/data/repository.py#L375)

- Unavailable row: declared reason, no horses.
  [`repository.py:415`](../../backend/app/data/repository.py#L415)

- Job writes `indisponible` only when every runner is out; concurrent write logged.
  [`pronostics_ml.py:301`](../../backend/app/jobs/pronostics_ml.py#L301)

- Already-published check is per version, unavailable rows included.
  [`repository.py:314`](../../backend/app/data/repository.py#L314)

**Reading**

- Route serves the latest `publie` row, skipping unavailable ones.
  [`repository.py:338`](../../backend/app/data/repository.py#L338)

- Bilan reads published rows only, newest per horizon.
  [`bilan_pronostics.py:50`](../../backend/app/jobs/bilan_pronostics.py#L50)

**Morning hour in Europe/Paris**

- Naive container clock converted to Paris time, DST included.
  [`pronostics_ml.py:138`](../../backend/app/jobs/pronostics_ml.py#L138)

- `donnees_le` of the morning forecast: day after the last history day.
  [`pronostics_ml.py:153`](../../backend/app/jobs/pronostics_ml.py#L153)

**Tests**

- Old-database migration: backfill, horses kept, idempotent.
  [`test_pronostics_ml.py:640`](../../backend/tests/test_pronostics_ml.py#L640)

- No update/delete method on the insert-only tables.
  [`test_pronostics_ml.py:1059`](../../backend/tests/test_pronostics_ml.py#L1059)

- DST switches, injected and system clock (Linux only).
  [`test_pronostics_ml.py:359`](../../backend/tests/test_pronostics_ml.py#L359)

- Route fallback to the latest published forecast.
  [`test_routes_pronostic_publie.py:231`](../../backend/tests/test_routes_pronostic_publie.py#L231)
