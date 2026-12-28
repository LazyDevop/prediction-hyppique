---
title: 'Story 7.2-B1 — Login users per service, owner role under forced RLS, startup account guard'
type: 'feature'
created: '2026-12-26'
status: 'done'
baseline_commit: '31ed928162a97c54020bba7d6947e1902ff3d420'
review_loop_iteration: 0
context:
  - '{project-root}/_bmad-output/implementation-artifacts/epic-7-context.md'
  - '{project-root}/docs/postgresql-dev.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** The 7.2-A audit (finding E1, measured on PostgreSQL 17) showed that a non-superuser table owner rewrote a published forecast: RLS is not forced and owners bypass it. No LOGIN user exists yet, and nothing stops a service from connecting as the owner, a superuser or a BYPASSRLS role.

**Approach:** First slice of 7.2-B (owner split, 2026-12-26).
- An admin script provisions the roles and the LOGIN users once per server.
- Tables belong to a NOLOGIN `role_proprietaire`, which is subject to forced RLS with SELECT and INSERT policies only.
- Every service checks its own account at startup and refuses to write with a forbidden one.

## Boundaries & Constraints

**Always:**
- **`scripts/provisionner_postgresql.py`** is run by an admin, with a superuser URL read from `POSTGRES_ADMIN_URL`. It is idempotent.
  - NOLOGIN roles: `role_proprietaire` plus the five 7.2-A roles. All are NOSUPERUSER, NOBYPASSRLS, NOCREATEDB and NOCREATEROLE.
  - LOGIN users, each NOSUPERUSER, NOBYPASSRLS, NOCREATEDB, NOCREATEROLE, `CONNECTION LIMIT 20`:
    - `migration_user` → `role_proprietaire`, granted `WITH INHERIT FALSE, SET TRUE`;
    - `ingestion_user`, `cotes_user`, `pronostics_user`, `api_user` and `backoffice_user` → their matching role, granted `WITH INHERIT TRUE, SET FALSE`.
  - Database: it creates the database `OWNER role_proprietaire` if it is absent, and refuses if it exists with another owner. It runs `REVOKE CONNECT, TEMPORARY … FROM PUBLIC`, then grants CONNECT to the six users.
  - Passwords:
    - generated with `secrets.token_urlsafe(32)`;
    - sent only as a SCRAM verifier (`pgconn.encrypt_password`), never in clear SQL.
  - Output file:
    - The path is a required argument.
    - The script refuses any target that `git check-ignore` does not ignore.
    - It writes one `DATABASE_URL_<SERVICE>` line per user (keys: MIGRATION, INGESTION, COTES, PRONOSTICS, API, BACKOFFICE), with host and port taken from arguments.
    - It creates the file with mode 0600.
  - Rerun:
    - existing users keep their passwords;
    - a user missing from the file gets a new one;
    - `--renouveler` rotates all of them.
  - Passwords never reach stdout or logs.
- **`alembic/env.py`, PostgreSQL:**
  - The connected user must be able to `SET ROLE role_proprietaire`, and then does so before any revision runs, so every object it creates is owned by that role. This also resolves M1, since default privileges then follow that role.
  - Otherwise env.py refuses, with a message that names the provisioning script.
  - SQLite: unchanged.
- **Revision `0005_proprietaire_force_rls`** (PostgreSQL only; no-op on SQLite):
  - It asserts that `current_user = role_proprietaire` and that this role owns every table, sequence and function in `courses`. If not, it raises.
  - It enables RLS on `cotes_instantanees`: `lecture` FOR SELECT for the five roles, and `insertion_role_cotes` FOR INSERT TO `role_cotes`.
  - It applies FORCE RLS on `prediction_runs`, `prediction_chevaux` and `cotes_instantanees`, each with the policies `proprietaire_lecture` (SELECT) and `proprietaire_insertion` (INSERT) TO `role_proprietaire`. There is no UPDATE or DELETE policy.
  - The downgrade reverses all of this.
- **Account guard `verifier_compte_service(engine)`** (PostgreSQL only):
  - It refuses when:
    - `session_user` or `current_user` is superuser or BYPASSRLS;
    - the user is a member of `role_proprietaire`;
    - the user owns, directly or by membership, any relation in `courses`, `comptes` or `audit`;
    - the user is not a member of exactly one of the five application roles;
    - `role_proprietaire` is missing.
  - The error message names the reason.
  - It is called by `migration.base_a_jour_sinon_signaler`: a refused account returns False and logs an error, so loops wait and one-off jobs exit, as today. `scripts/demarrer_api.py` also calls it on the api's URL before launching uvicorn.
- **`demarrer_api.py`, PostgreSQL:**
  - It requires a `DATABASE_URL_MIGRATION` different from `DATABASE_URL`, migrates with it, then checks the account of `DATABASE_URL`.
  - SQLite: unchanged.
- **Test-only escape:** `GARDE_COMPTE_POSTGRESQL=desactivee-pour-tests`, set by conftest in PostgreSQL mode. It skips the guard with a warning, and is refused when `APP_ENV` is production.

**Ask First:** Changing the user names, the URL variable names, the connection limit, or the policy set of `role_proprietaire`. Any compose or `.env` change.

**Never:**
- Touch the VPS, `docker-compose*.yml`, a real `.env` or any production database.
- Print, log or commit a password.
- Give any LOGIN user SUPERUSER, BYPASSRLS, CREATEROLE or CREATEDB.
- Modify revisions 0001 to 0004.
- Out of scope: the backup user and `pg_dump` (7.2-B2), the data copy (7.2-B3) and the cutover (7.2-B4).

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Owner rewrites | `SET ROLE role_proprietaire`; UPDATE or DELETE on a published run, its horse rows or an odds snapshot | 0 rows affected, value unchanged | N/A |
| Owner copies | as `role_proprietaire`, INSERT then SELECT on the three tables | allowed | N/A |
| Real login, allowed | `pronostics_user` URL inserts an `ml` run with its horses | committed | N/A |
| Real login, refused | `api_user` URL inserts an `ml` run | refused | SQLSTATE 42501 |
| Guard passes | each of the five service URLs | no error | N/A |
| Guard refuses | `migration_user`, superuser, a BYPASSRLS user, a user in two roles, a user in no role | `base_a_jour_sinon_signaler` returns False, and the log names the reason | no write |
| Migration without owner role | user not able to SET ROLE `role_proprietaire` | `upgrade` refused | message names the provisioning script |
| Api on PostgreSQL, bad config | `DATABASE_URL_MIGRATION` missing or equal to `DATABASE_URL` | exit 1, uvicorn not launched | logged |
| Provisioning rerun | same file, no `--renouveler` | passwords unchanged | N/A |
| Provisioning target | output path not ignored by git | refused before any change | N/A |
| Escape in production | escape set with `APP_ENV=production` | guard still enforced | N/A |

</frozen-after-approval>

## Code Map

- `backend/app/data/migration.py:252` `base_a_jour_sinon_signaler` -- single gate used by all services and jobs (scheduler, cotes, pronostics_ml, rebuild, ingest_daily, predict, purge, bilan, build_features). The account check goes here, before the revision check.
- `backend/app/data/base_donnees.py` -- dialect helpers (`est_sqlite`). The guard can live here or in a new `backend/app/data/comptes_postgresql.py`, together with the role and user names that the script and the tests import.
- `backend/alembic/env.py` `run_migrations_online` -- add the PostgreSQL `SET ROLE` after `engine.connect()`, before `_configurer`.
- `backend/scripts/demarrer_api.py:44,107` `preparer_base`/`main` -- select the migration URL, then guard the api URL before `lancer()`.
- `backend/alembic/versions/0003_pronostics_scelles.py` -- style reference for a PostgreSQL-only revision (`_postgresql()`, qualified names).
- `backend/alembic/versions/0002_schemas_roles_droits.py` -- role names, the guarded `CREATE ROLE` pattern and the membership check. Read-only.
- `backend/tests/conftest.py:118` `_gabarit_postgres` -- before `CREATE DATABASE`, provision the NOLOGIN roles (script function, no users), create the template `OWNER role_proprietaire`, and set the test escape.
- `backend/tests/test_postgresql_droits.py` -- `_base_vide`, `test_migration_par_un_proprietaire_sans_superuser_ni_createrole` (adapt: member of `role_proprietaire`, tables owned by it), and `test_aucun_role_applicatif_ne_contourne_la_rls`.
- `backend/app/api/acces_restreint.py:32` `ENVIRONNEMENTS_PRODUCTION` -- reuse for the escape refusal.
- `.gitignore:15-17` -- `.env` and `.env.*` are ignored, so the script output belongs there.

## Tasks & Acceptance

**Execution:**
- [x] `backend/app/data/comptes_postgresql.py` (new) -- role and user names, `verifier_compte_service`, `CompteRefuse` -- one place for the account rules.
- [x] `backend/scripts/provisionner_postgresql.py` (new) -- roles, users, database, SCRAM passwords, ignored 0600 env file; importable `creer_roles(connexion)` -- the admin step, idempotent.
- [x] `backend/alembic/env.py` -- PostgreSQL `SET ROLE role_proprietaire`, or refuse -- every object is owned by the owner role.
- [x] `backend/alembic/versions/0005_proprietaire_force_rls.py` (new) -- ownership assertion, cotes RLS, FORCE RLS, owner policies, downgrade -- closes E1 for DML.
- [x] `backend/app/data/migration.py` -- call the guard in `base_a_jour_sinon_signaler` -- all services are gated.
- [x] `backend/scripts/demarrer_api.py` -- migration URL and guard before uvicorn -- the api never serves as owner.
- [x] `backend/tests/conftest.py` -- provision roles, create the template owned by `role_proprietaire`, set the escape -- tests mirror production.
- [x] `backend/tests/test_postgresql_comptes.py` (new) and `test_postgresql_droits.py` -- the I/O matrix with real LOGIN connections (closes F1), provisioning idempotence and secrecy (`capsys`/`caplog`), and the ownership of every object.
- [x] `backend/tests/test_migration.py` -- `demarrer_api` on PostgreSQL: missing or equal migration URL, and guard before `lancer`.
- [x] `.env.example`, `docs/postgresql-dev.md` -- variable names only (no values); provisioning, owner model and guard documented; "À faire en 7.2-B" updated.

**Acceptance Criteria:**
- Given the full suite, when it runs on SQLite and on PostgreSQL 17, then it passes, and `alembic check` reports no difference on both.
- Given the SQLite production schema, when upgraded to head, then `sqlite_master` is byte-identical.
- Given every new test, when run against the code without 0005 or without the guard, then the E1 and guard tests fail.
- Given the provisioning run, when stdout, the logs and `git status` are inspected, then no password appears and no new file is tracked.

## Design Notes

- **Why the owner keeps INSERT and SELECT:** the 7.2-B3 copy job writes as `migration_user` after `SET ROLE`.
- **What forced RLS does not stop:** TRUNCATE and `ALTER TABLE … DISABLE ROW LEVEL SECURITY` remain owner rights. That is acceptable because only the migration step holds the owner role. A future revision that must rewrite forecasts states it explicitly (disable, change, re-enable).
- **Why the membership flags differ:** `INHERIT FALSE, SET TRUE` makes `migration_user` own nothing until it runs `SET ROLE`. Service users inherit their role's grants but cannot `SET ROLE`.

## Verification

**Commands:**
- `python -m pytest -q -rs` (from `backend/`) -- expected: 0 failed. PostgreSQL tests skipped with their reason.
- `TEST_POSTGRES_URL=postgresql+psycopg://postgres:test@127.0.0.1:55432/postgres python -m pytest -q -rs` -- expected: 0 failed.
- `alembic check` on a SQLite base and on a provisioned PostgreSQL base at head -- expected: "No new upgrade operations detected."

## Suggested Review Order

**Owner role under forced RLS (closes E1)**

- Entry point: FORCE RLS with owner SELECT/INSERT policies only, no UPDATE or DELETE.
  [`0005_proprietaire_force_rls.py:107`](../../backend/alembic/versions/0005_proprietaire_force_rls.py#L107)

- Ownership precondition as a DO block, also valid in offline SQL; names the manual fix.
  [`0005_proprietaire_force_rls.py:68`](../../backend/alembic/versions/0005_proprietaire_force_rls.py#L68)

- Every migration runs as `role_proprietaire`, so it owns all objects and default privileges.
  [`env.py:80`](../../backend/alembic/env.py#L80)

- The SET ROLE helper: refuses PostgreSQL < 16 or a user unable to endorse the owner.
  [`comptes_postgresql.py:88`](../../backend/app/data/comptes_postgresql.py#L88)

**Startup account guard**

- Single rule set: superuser, BYPASSRLS, CREATEROLE/CREATEDB, owner membership, any ownership, one app role.
  [`comptes_postgresql.py:156`](../../backend/app/data/comptes_postgresql.py#L156)

- Accepted accounts cached per engine; refusals never cached.
  [`comptes_postgresql.py:193`](../../backend/app/data/comptes_postgresql.py#L193)

- Test escape honoured only under pytest and outside production.
  [`comptes_postgresql.py:119`](../../backend/app/data/comptes_postgresql.py#L119)

- Every service and job passes through this gate before writing.
  [`migration.py:259`](../../backend/app/data/migration.py#L259)

- Api: migration URL must use another user on the same database; api account checked before uvicorn.
  [`demarrer_api.py:121`](../../backend/scripts/demarrer_api.py#L121)

**Provisioning (admin, once per server)**

- Checks first, file written before any password change, SCRAM verifiers re-applied every run.
  [`provisionner_postgresql.py:282`](../../backend/scripts/provisionner_postgresql.py#L282)

- Output target must be git-ignored and not a symlink.
  [`provisionner_postgresql.py:178`](../../backend/scripts/provisionner_postgresql.py#L178)

- Errors logged without URL or password.
  [`provisionner_postgresql.py:314`](../../backend/scripts/provisionner_postgresql.py#L314)

**Peripherals**

- Test databases created `OWNER role_proprietaire`, mirroring production.
  [`conftest.py:157`](../../backend/tests/conftest.py#L157)

- Real LOGIN connections per user: matrix, provisioning idempotence and secrecy.
  [`test_postgresql_comptes.py:167`](../../backend/tests/test_postgresql_comptes.py#L167)

- Owner cannot rewrite or delete a published forecast.
  [`test_postgresql_droits.py:548`](../../backend/tests/test_postgresql_droits.py#L548)

- Guard call site pinned without PostgreSQL.
  [`test_migration.py:990`](../../backend/tests/test_migration.py#L990)

- Shared production flag, so the data layer no longer imports the api layer.
  [`environnement.py:11`](../../backend/app/environnement.py#L11)
