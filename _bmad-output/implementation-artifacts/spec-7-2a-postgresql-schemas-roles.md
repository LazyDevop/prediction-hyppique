---
title: 'Story 7.2-A — PostgreSQL schemas, roles and grants (same suite on SQLite and PostgreSQL)'
type: 'feature'
created: '2026-12-24'
status: 'done'
baseline_commit: '766731054919c79ec37f9fc579896a114710d4f9'
review_loop_iteration: 0
context:
  - '{project-root}/_bmad-output/implementation-artifacts/epic-7-context.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** The server only runs on SQLite. Accounts (Epic 8) and payments must live in PostgreSQL, in separate schemas, with one database role per writer, before any of them exist.

**Approach:** First slice of story 7.2 (owner split, 2026-12-24). The code and the Alembic chain run on PostgreSQL with schemas `courses`, `comptes` and `audit` and with the role and grant matrix of AD-19. On SQLite, `schema_translate_map` maps the three schemas to `None`, so production (still SQLite) and the test suite are unchanged. Nothing is deployed. The data copy, the compose `postgres` service, backups and the cutover are 7.2-B. `timestamptz` is 7.2-C.

## Boundaries & Constraints

**Always:**
- Every model declares `schema="courses"` and every foreign key is schema-qualified.
- One engine factory owns all dialect differences:
  - SQLite: `check_same_thread`, the existing pragmas and the translate map.
  - PostgreSQL: `search_path=courses,public`.
- Revision `0001_baseline` produces the same SQLite schema as today, byte for byte in `sqlite_master`. A test proves it.
- New revision `0002_schemas_roles_droits`, PostgreSQL only (no-op on SQLite). It creates:
  - schemas `comptes` and `audit`, both empty;
  - NOLOGIN roles `role_ingestion`, `role_cotes`, `role_pronostics`, `role_api`, `role_backoffice`;
  - the grants, sequence usage and RLS listed in the matrix below.
- Logins and passwords are 7.2-B.
- No application role gets UPDATE or DELETE on `prediction_runs`, `prediction_chevaux` or `cotes_instantanees`. No application role gets DDL or any access to `comptes` or `audit`.
- The upserts work on both dialects (dialect-aware `insert`).
- Code that inspects tables, counts rows or reads `alembic_version` looks in the right schema.
- PostgreSQL tests run when `TEST_POSTGRES_URL` is set. Otherwise they are skipped with an explicit message. Either way, the whole existing suite still passes on SQLite.

**Ask First:**
- Starting Docker Desktop on the PC. First check that the stopped `prediction-hyppique-*` containers will not restart.
- Any write path discovered that needs a grant outside the matrix, for example an UPDATE on a run.
- Pinning a PostgreSQL major version other than 17.
- Pinning a driver other than `psycopg` 3.

**Never:**
- Touch the VPS, `docker-compose.yml` services or `.env`.
- Change the production SQLite database.
- Write the migration job or `pg_dump` backups.
- Convert any column to `timestamptz`.
- Create `comptes` or `audit` tables.
- Lift the shared-secret lock.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Upgrade on empty PG | `alembic upgrade head` | 3 schemas, 7 tables in `courses`, roles and policies | N/A |
| Upgrade on SQLite | existing head.db | unchanged schema; 0002 does nothing | N/A |
| `role_pronostics` insert | run `variante='ml'` / `'live'` | allowed / refused by RLS | policy violation error |
| `role_api` insert | run `'app'` / `'ml'`; insert into `cotes_instantanees` | allowed / refused; refused | permission error |
| `role_ingestion` insert | run `'live'` or `'rejeu'` (scheduler `predict.py`) | allowed | N/A |
| Child rows | `prediction_chevaux` under a run the role may not insert | refused (policy checks parent `variante`) | policy violation |
| Course roles on accounts | `role_ingestion`/`role_cotes`/`role_pronostics` on `comptes`, `audit` | no USAGE | permission error |
| DDL | any app role `CREATE TABLE courses.x` | refused | permission error |
| Startup backup on PG | `demarrer_api` with PG URL | refuses clearly ("backup on PostgreSQL arrives with 7.2-B") | no upgrade without backup |

</frozen-after-approval>

## Code Map

- `backend/app/data/models.py` -- `Base` (:10), 7 tables (:14–:194), plain-string FKs, partial index `uq_prediction_runs_ml_version` (:122). `variante` (:130) values: `live`, `rejeu`, `app`, `ml`.
- `backend/app/data/repository.py`:
  - `create_engine` with `check_same_thread` always (:79);
  - pragmas guarded by dialect (:55–:80);
  - `sqlite_insert` on_conflict at :304–:316 (odds) and :718–:722 (`save_historique`);
  - `_migrate` (:90–:271) is legacy SQLite DDL: leave it, SQLite only.
- `backend/app/data/migration.py`:
  - `revision_a_jour` (:94) and `etat_base` (:102);
  - `tables_applicatives` (:98, default schema only) and `compter_lignes` (:123);
  - `chemin_base_sqlite` (:130) and the SQLite `.backup` save/restore (:142–:213);
  - `attendre_base_a_jour`/`exiger_base_a_jour` (:238–:245).
- `backend/alembic/env.py` -- URL from `config.attributes["url"]` or `DATABASE_URL` (:28), `render_as_batch` (:41), busy_timeout guards. Add `include_schemas=True`, the translate map on SQLite, and `version_table_schema` left at default.
- `backend/alembic/versions/0001_baseline.py` -- pure `op.create_table`, `schema=None`, boolean defaults `'1'`/`'0'` (:92, :136). Switch to `schema="courses"`, and create the `courses` schema first on PG.
- `backend/scripts/demarrer_api.py` -- empty/old/behind flows (:50–:87). The old-format path (`create_all` + `_migrate`) stays SQLite only.
- `backend/app/jobs/bilan_pronostics.py` -- raw `text()` on unqualified tables (:90–:131, :230–:257). It relies on `search_path` and date strings bound with `isoformat()`. Check this on PG.
- `backend/tests/conftest.py` -- session template `head.db` (:23–:31), `creer_base_migree` (:34) and `repository_migre(path)` (:40), used by about 36 files. Also `test_main.py:36`, `test_migration.py` (registry :808+), `test_acces_restreint.py:274` and `test_pronostics_ml.py:642`.
- `backend/requirements.txt` -- SQLAlchemy unpinned, `alembic==1.20.0`, no PG driver.
- Writers, which give the grant matrix:
  - `ingest_daily`, `rebuild_historique`, `purge_open_pmu` (DELETE on chevaux and performances): ingestion tables;
  - `predict.py:47`: runs `live`/`rejeu`;
  - `cotes_instantanees.py:132`: snapshots;
  - `pronostics_ml.py:316,:328`: runs `ml`;
  - `routes_pronostics.py:65`: runs `app`;
  - `routes_courses.py:50` and `routes_chevaux.py:40`: `save_historique`.

## Tasks & Acceptance

**Execution:**
- [x] `backend/requirements.txt` -- pin `psycopg[binary]` 3 (latest stable) and pin SQLAlchemy to the installed version -- driver for PG, reproducible builds.
- [x] `backend/app/data/base_donnees.py` (new) -- `creer_moteur(url)`, `SCHEMAS = ("courses", "comptes", "audit")` and the SQLite translate map -- single place for dialect differences.
- [x] `backend/app/data/models.py` -- `schema="courses"` on all tables and qualified FKs.
- [x] `backend/app/data/repository.py` -- use `creer_moteur` and a dialect-aware `insert` for both upserts.
- [x] `backend/app/data/migration.py` -- schema-aware inspection, counts and `alembic_version` read. Backup on a non-SQLite URL raises a clear error naming 7.2-B.
- [x] `backend/alembic/env.py` and `backend/alembic/versions/0001_baseline.py` -- `include_schemas`, translate map, `courses` schema on PG.
- [x] `backend/alembic/versions/0002_schemas_roles_droits.py` (new) -- schemas, NOLOGIN roles (`IF NOT EXISTS` via `DO` block), grants, `ALTER DEFAULT PRIVILEGES`, RLS on `prediction_runs` (per-role `variante` sets: ingestion `live`/`rejeu`, pronostics `ml`, api `app`) and on `prediction_chevaux` (EXISTS on the parent run). The downgrade drops them all.
- [x] `backend/tests/conftest.py` -- when `TEST_POSTGRES_URL` is set, run the same helpers on a PG template database (`CREATE DATABASE … TEMPLATE`). Otherwise keep SQLite.
- [x] `backend/tests/test_postgresql_droits.py` (new) -- one test per matrix row using `SET ROLE`, plus an end-to-end `POST /pronostics` and `save_historique` under `role_api`. Skipped on SQLite with an explicit reason.
- [x] `backend/tests/test_migration.py` -- a test that SQLite `sqlite_master` after `upgrade head` matches a snapshot taken from the current baseline, and that autogenerate finds no difference on both dialects.
- [x] `docs/postgresql-dev.md` (new) -- how to start a local `postgres:17` container and run the suite against it.

**Acceptance Criteria:**
- Given no `TEST_POSTGRES_URL`, when `pytest` runs, then everything passes and the PG tests report as skipped with the reason.
- Given a local `postgres:17` and `TEST_POSTGRES_URL`, when `pytest` runs, then the full suite and the grant tests pass.
- Given the production SQLite copy pattern (head.db), when `upgrade head` runs, then `sqlite_master` is unchanged and row counts are identical.

## Design Notes

Roles are NOLOGIN group roles created by Alembic so grants never target a missing role. 7.2-B adds LOGIN users (`api_user IN ROLE role_api`) with passwords from `.env`. The tables are owned by the migration user, so `role_migration` is the role that runs Alembic.

`role_ingestion` also inserts `live`/`rejeu` runs, because the scheduler calls `predict.py`. AD-19 did not list this. It is recorded here and must be added to the architecture matrix.

## Verification

**Commands:**
- `cd backend && python -m pytest -q` -- expected: all pass, PG tests skipped with a reason.
- `docker run -d --name pg-test -e POSTGRES_PASSWORD=test -p 55432:5432 postgres:17` then `TEST_POSTGRES_URL=postgresql+psycopg://postgres:test@localhost:55432/postgres python -m pytest -q` -- expected: all pass.

## Suggested Review Order

**Role and grant matrix (PostgreSQL only)**

- Entry point: who may insert which forecast variant — the heart of the RLS design.
  [`0002_schemas_roles_droits.py:73`](../../backend/alembic/versions/0002_schemas_roles_droits.py#L73)

- Table-by-table grants, including the extras the code needed beyond AD-19.
  [`0002_schemas_roles_droits.py:80`](../../backend/alembic/versions/0002_schemas_roles_droits.py#L80)

- Upgrade: schemas, race-safe NOLOGIN roles, grants, sequences, alembic_version read.
  [`0002_schemas_roles_droits.py:120`](../../backend/alembic/versions/0002_schemas_roles_droits.py#L120)

- RLS policies: runs by variant, child rows checked through the parent run.
  [`0002_schemas_roles_droits.py:167`](../../backend/alembic/versions/0002_schemas_roles_droits.py#L167)

- Downgrade keeps roles still used elsewhere or holding members.
  [`0002_schemas_roles_droits.py:181`](../../backend/alembic/versions/0002_schemas_roles_droits.py#L181)

**One place for dialect differences**

- Engine factory: SQLite translate map and pragmas, PostgreSQL search_path.
  [`base_donnees.py:76`](../../backend/app/data/base_donnees.py#L76)

- Dialect-aware upsert; unknown dialects refused.
  [`base_donnees.py:99`](../../backend/app/data/base_donnees.py#L99)

- Migration engine keeps default search_path so autogenerate sees schemas.
  [`base_donnees.py:113`](../../backend/app/data/base_donnees.py#L113)

- Models in schema `courses`, schema-qualified foreign keys.
  [`models.py:14`](../../backend/app/data/models.py#L14)

- Repository uses the factory and the portable upserts.
  [`repository.py:292`](../../backend/app/data/repository.py#L292)

**Alembic and startup**

- include_schemas and explicit `public.alembic_version` on PostgreSQL.
  [`env.py:44`](../../backend/alembic/env.py#L44)

- Baseline gains schema `courses`; byte-identical on SQLite.
  [`0001_baseline.py:36`](../../backend/alembic/versions/0001_baseline.py#L36)

- Lost-rows guard counts every schema on PostgreSQL.
  [`migration.py:145`](../../backend/app/data/migration.py#L145)

- Backup refuses PostgreSQL until 7.2-B.
  [`migration.py:177`](../../backend/app/data/migration.py#L177)

- Pre-Alembic database outside SQLite refused before any backup.
  [`demarrer_api.py:56`](../../backend/scripts/demarrer_api.py#L56)

**Production bugs PostgreSQL exposed**

- Orphan horses deleted after their history, re-checked, in batches.
  [`purge_open_pmu.py:72`](../../backend/app/jobs/purge_open_pmu.py#L72)

- Valid DISTINCT/ORDER BY and identical NULL order on both dialects.
  [`bilan_pronostics.py:99`](../../backend/app/jobs/bilan_pronostics.py#L99)

**Tests**

- Every role reads the revision (services' startup check).
  [`test_postgresql_droits.py:179`](../../backend/tests/test_postgresql_droits.py#L179)

- End-to-end POST /pronostics under role_api.
  [`test_postgresql_droits.py:223`](../../backend/tests/test_postgresql_droits.py#L223)

- SQLite schema unchanged versus the pre-change baseline snapshot.
  [`test_migration.py:775`](../../backend/tests/test_migration.py#L775)

- Batch purge with TAILLE_LOT=1.
  [`test_purge_open_pmu.py:91`](../../backend/tests/test_purge_open_pmu.py#L91)
