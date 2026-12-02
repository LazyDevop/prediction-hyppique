---
title: 'Story 7.1 — server schema updates through Alembic, without data loss'
type: 'feature'
created: '2026-11-30'
status: 'done'
baseline_commit: '066fe40df72e0dcb35ed89a68362cfa3e183fd14'
review_loop_iteration: 0
context:
  - '{project-root}/_bmad-output/implementation-artifacts/epic-7-context.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** The server schema evolves through ad-hoc `ALTER TABLE` run by every `Repository()` at startup, in every service, with no version, no backup and no way to port the schema to PostgreSQL (7.2). Story 11.1 deferred its Alembic revision and the models/migrations concordance test to this story.

**Approach:** Alembic with one baseline revision equal to today's schema (story 11.1 columns and partial index included). Only the `api` startup script migrates: backup, `_migrate()` once on an old database, stamp, `upgrade head`, then uvicorn. Other services refuse to write until the database is at `head`. Owner decision (2026-11-30, "L"): production is the local Docker for now; the VPS check (PostgreSQL, driver, Traefik, `age` on the SSE2 CPU) waits for the owner's VPS access and blocks only 7.2/7.3.

## Boundaries & Constraints

**Always:** `alembic==1.20.0` in `backend/requirements.txt`; `backend/alembic.ini` + `backend/alembic/env.py` read `DATABASE_URL`, target `Base.metadata`, `render_as_batch=True`. Baseline indexes declared with `sqlite_where` and `postgresql_where`. No row lost: row count per table unchanged after migrating an old-format copy. A failed migration exits non-zero, logs the error, never starts uvicorn, and leaves the backup. At most 3 `.bak` files kept. `Repository` never creates or alters the schema on a real database.

**Ask First:** Changing `docker-compose.yml`; deploying to the running containers; deleting any existing database or backup file.

**Never:** PostgreSQL, roles, `role_migration` (7.2). Any schema change beyond today's models. A migration run by a service other than `api`.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Empty database | no tables | `upgrade head`, no backup, uvicorn starts | N/A |
| Old production format | tables, no `alembic_version` | backup `hippique.db.avant-<head>.bak`, `_migrate()`, stamp baseline, `upgrade head`; row counts unchanged | N/A |
| Already at head | `alembic_version` = head | no backup, no migration, uvicorn starts | N/A |
| Pending revision | `alembic_version` < head | backup, `upgrade head` | N/A |
| Migration fails | error during upgrade | exit code ≠ 0, error logged, no uvicorn, backup kept | N/A |
| 4th backup | 3 `.bak` exist | oldest removed, 3 remain | N/A |
| Service, DB not at head | ingestion/cotes/pronostics/rebuild loop | error logged, nothing written, retried later | N/A |
| One-shot job, DB not at head | build_features, purge_open_pmu, bilan, ingest_daily, predict | error logged, exit ≠ 0, nothing written | N/A |
| Model changed without migration | edited `models.py` | concordance test fails | N/A |
| New `Repository()` call site | outside the enumerated list | call-site test fails | N/A |

</frozen-after-approval>

## Code Map

- `backend/Dockerfile` -- python:3.12-slim; copies only `requirements.txt` and `app`; `CMD uvicorn app.main:app`. Must copy `alembic.ini`, `alembic/`, `scripts/` and run `scripts/demarrer_api.py`.
- `backend/app/data/repository.py:69-76` -- `__init__(database_url)` calls `create_all` (:75) and `_migrate()` (:76). `_migrate` :78-250 (idempotent; table rebuild of `performances_historiques` :89-124, dedup + raw unique index :126-147, 11.1 backfill :168-219). Docstring :79-81 says "Pas d'Alembic".
- `backend/app/data/models.py:10` -- `Base`, no naming convention. Partial index :122-123, `ck_prediction_runs_statut` :124. `uq_perf_hist_cheval_date_hippo` is a UniqueConstraint in models (:90) but a unique INDEX on migrated DBs.
- `Repository()` sites: routers `routes_analyse.py:15`, `routes_chevaux.py:14`, `routes_courses.py:17`, `routes_dashboard.py:15`, `routes_pronostics.py:15`; jobs `scheduler.py:19`, `cotes_instantanees.py:183`, `pronostics_ml.py:442`, `rebuild_historique.py:162`, `build_features.py:309`, `purge_open_pmu.py:75`, `bilan_pronostics.py:300`, `ingest_daily.py:82`, `predict.py:78`.
- Loops: `scheduler.main` :17/:35; `cotes_instantanees.boucle` :159 (injected `attendre`); `pronostics_ml.boucle` :337 (retry pattern). `rebuild_historique.main` :157 is one-shot driven by `rebuild_file.sh` (3 passes then "done" marker): wait-and-retry inside `main`, never exit non-zero for a stale revision.
- Tests: 23 `Repository(` calls in 16 files, no `conftest.py`; old-DB tests rely on `_migrate` in the constructor (`test_repository.py:467,575,584`, `test_pronostics_ml.py:642,648,993,1015,1050`). `tests/test_main.py` sets `DATABASE_URL` before import.
- `backend/.venv` has SQLAlchemy 2.1.4, no alembic.

## Tasks & Acceptance

**Execution:**
- [x] `backend/requirements.txt`, `backend/alembic.ini`, `backend/alembic/env.py`, `backend/alembic/versions/<baseline>.py` -- Alembic setup and baseline from models (both `*_where`).
- [x] `backend/app/data/repository.py` -- `Repository(database_url=None, creer_schema=False)`; `creer_schema=True` (tests only) runs `create_all` + `_migrate`; `_migrate` kept public for the startup script; add `revision_a_jour()` (DB revision == head). Update docstring.
- [x] `backend/app/data/migration.py` (new) -- backup (SQLite backup API, `.bak` rotation 3), stamp/upgrade helpers, `attendre_base_a_jour(attendre)` for loops, `exiger_base_a_jour()` for one-shots.
- [x] `backend/scripts/demarrer_api.py` -- matrix rows 1-6, then exec uvicorn with today's arguments.
- [x] `backend/Dockerfile` -- copy the three paths; `CMD ["python", "scripts/demarrer_api.py"]`.
- [x] Jobs listed in Code Map -- revision check before any write (loops wait, one-shots exit ≠ 0).
- [x] `backend/tests/` -- `conftest.py` helper for a migrated temp DB; adapt the 23 sites; tests per matrix row; schema-equality test (`create_all`+`_migrate` vs `upgrade head`, by inspection: tables, columns, nullability, indexes incl. unique ones); concordance test (`compare_metadata` empty against `upgrade head`); call-site test.
- [x] `_bmad-output/implementation-artifacts/deferred-work.md` -- VPS check (PostgreSQL, driver, Traefik v3, `age` on SSE2) awaiting owner's VPS access; blocks 7.2/7.3.

**Acceptance Criteria:**
- Given a copy of the real production database, when `demarrer_api.py` runs twice, then the first run backs up and migrates, the second does nothing, and every table keeps its row count.
- Given `docker build` of `backend/`, then the image contains `alembic.ini`, `alembic/`, `scripts/`.

### Review Findings

- [x] [Review][Patch] Row loss or a failed post-upgrade check leaves the database at `head`: restore `.avant-<head>.bak` over the database before exiting 1 (owner decision 2026-12-01, option 1) [backend/scripts/demarrer_api.py:61-68]
- [x] [Review][Decision] AC1 shown only on a synthetic old-format database — resolved 2026-12-01 (owner decision, option 1): ran `scripts/demarrer_api.py --sans-serveur` twice, in a throwaway `prediction-hyppique-api` container with this repo's `backend/` mounted, on a copy of production's pre-Alembic `hippique.db.avant-0001_baseline.bak` (1.87 GB). Run 1: `ancien_format` → backup (393 s on a Windows bind mount), `_migrate()`, stamp `0001_baseline`, no row lost: chevaux 66153, cotes_instantanees 16044, courses 66573, participations 803675, performances_historiques 817370, prediction_chevaux 1086079, prediction_runs 89418; exit 0. Run 2: `a_jour`, nothing done, exit 0. Production itself was migrated on 2026-11-30 (its `.avant-0001_baseline.bak` is dated 2026-11-30 12:29).
- [x] [Review][Patch] Scheduler's revision check inside the loop is never exercised: the only test stops in the startup wait, so deleting the check at :40 keeps the suite green [backend/app/jobs/scheduler.py:40]
- [x] [Review][Patch] Unreadable-revision branch (`except Exception`) in `base_a_jour_sinon_signaler` has no test [backend/app/data/migration.py:204]
- [x] [Review][Patch] Backup rotation can delete the backup just made when an older `.bak` has a later mtime; exclude `cible` from the files removed [backend/app/data/migration.py:183]
- [x] [Review][Patch] A `.bak.tmp` left by a killed backup (SIGKILL) stays on disk and counts against the free-space check; remove it before the check [backend/app/data/migration.py:155]
- [x] [Review][Patch] Comment on the local import is wrong: `migration` does not import `repository` [backend/app/data/repository.py:85]
- [x] [Review][Patch] `alembic.ini` header advertises a manual `upgrade head`, which skips the backup and the row-count check; point to `scripts/demarrer_api.py --sans-serveur` instead [backend/alembic.ini:4]
- [x] [Review][Patch] Call-site test counts only bare `Repository(...)` calls; `module.Repository(...)` escapes it [backend/tests/test_migration.py:714]
- [x] [Review][Patch] AC2 checked by grepping the Dockerfile only; run `docker build -t hippique-api-test backend` and check the image for the three paths [backend/Dockerfile:19]
- [x] [Review][Defer] Row-loss check refuses any future revision that deliberately drops, merges or deduplicates rows; no per-revision allow-list [backend/scripts/demarrer_api.py:63] — deferred, pre-existing
- [x] [Review][Defer] On a database older than the dedup/rebuild steps, the last `_migrate()` deletes duplicate or orphan rows, so startup is refused after the file was changed (backup kept, fail-safe) [backend/app/data/repository.py:89] — deferred, pre-existing
- [x] [Review][Defer] An existing `.avant-<head>.bak` is reused without checking it matches the current data (e.g. re-migration after a restore) [backend/app/data/migration.py:152] — deferred, pre-existing
- [x] [Review][Defer] Startup runtime on the 1.9 GB database: no free-space margin for batch table rebuilds, no SIGTERM handling as PID 1 before `execv`, no healthcheck `start_period` [backend/scripts/demarrer_api.py:39] — deferred, pre-existing
- [x] [Review][Defer] Any non-empty unversioned database is treated as `ANCIEN_FORMAT`; a wrong `DATABASE_URL` pointing to another SQLite file would get `_migrate()` and a stamp [backend/app/data/migration.py:112] — deferred, pre-existing

## Design Notes

Backup only when something will be applied (old format or revision < head): the database is ~1.9 GB, a copy per restart would fill the volume. Schema-equality test tolerates differences that are representation-only on SQLite (UniqueConstraint vs unique index with same name and columns; CHECK placement); list each tolerated difference explicitly in the test.

## Verification

**Commands:**
- `cd backend && .venv/Scripts/python.exe -m pytest -q` -- expected: all pass
- `docker build -t hippique-api-test backend` -- expected: success

## Suggested Review Order

**Startup migration (the only place that migrates)**

- Entry point: backup, one last `_migrate()` on an old DB, stamp, `upgrade head`, row counts, then uvicorn.
  [`demarrer_api.py:79`](../../backend/scripts/demarrer_api.py#L79)

- Database state detection: empty, old format, up to date, behind, unknown revision, empty version table.
  [`migration.py:102`](../../backend/app/data/migration.py#L102)

- Backup through the SQLite API: free-space check, `.tmp` then rename, keeps 3, reuses an existing same-head copy.
  [`migration.py:142`](../../backend/app/data/migration.py#L142)

- `api` image now starts through the script.
  [`Dockerfile:19`](../../backend/Dockerfile#L19)

**Alembic**

- Baseline generated from the models; downgrade forbidden.
  [`0001_baseline.py:24`](../../backend/alembic/versions/0001_baseline.py#L24)

- `env.py` targets `Base.metadata` in batch mode, URL from `DATABASE_URL`.
  [`env.py:24`](../../backend/alembic/env.py#L24)

**Repository and services**

- `Repository` no longer creates the schema; `creer_schema=True` for tests only.
  [`repository.py:69`](../../backend/app/data/repository.py#L69)

- Guards: loops wait and retry, one-shot jobs exit non-zero.
  [`migration.py:197`](../../backend/app/data/migration.py#L197)

- Example of a long-running service waiting for `head`.
  [`scheduler.py:6`](../../backend/app/jobs/scheduler.py#L6)

**Tests**

- Models vs `upgrade head`: an unmigrated model change fails the suite.
  [`test_migration.py:576`](../../backend/tests/test_migration.py#L576)

- Old format equals `head` after startup migration, tolerances listed.
  [`test_migration.py:646`](../../backend/tests/test_migration.py#L646)

- Old DB backed up and migrated, nothing done on second start.
  [`test_migration.py:149`](../../backend/tests/test_migration.py#L149)

- `Repository()` call sites enumerated.
  [`test_migration.py:707`](../../backend/tests/test_migration.py#L707)
