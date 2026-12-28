---
title: 'Story 7.2-B3 — One-off SQLite to PostgreSQL data copy, resumable and verified'
type: 'feature'
created: '2026-12-26'
status: 'done'
baseline_commit: '49f3814feaed6c8bec9adf19d64efa51afe9636b'
review_loop_iteration: 0
context:
  - '{project-root}/_bmad-output/implementation-artifacts/epic-7-context.md'
  - '{project-root}/docs/postgresql-dev.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Production data (about 3 million rows, 1.9 GB) lives in SQLite. PostgreSQL at head (0005) is ready, but no tool copies the data, proves the copy identical, or survives an interruption.

**Approach:** Add a one-off job `python -m app.jobs.migrer_vers_postgresql`.
- It reads a consolidated SQLite file in read-only mode.
- It copies the data in id-ordered batches as `migration_user` after `SET ROLE role_proprietaire`.
- Each batch, together with its progress in an import journal, is one transaction, so a rerun resumes after the last committed batch.
- At the end it resets the sequences and checks counts, per-row digests, business aggregates and structure. The exit code is non-zero if any check fails.

## Boundaries & Constraints

**Always:**
- **Source:**
  - Opened as `file:…?mode=ro` and never written.
  - Refused if a non-empty `-wal` file sits next to it. The message tells how to make a consolidated copy (`sqlite3 src ".backup copie.db"`).
  - Its `alembic_version` must be a known revision from 0001 to head.
  - Its column set per table must equal the model's.
  - Its fingerprint (SHA-256 of the file plus its size) is stored in the journal.
- **Target:**
  - The URL comes from `DATABASE_URL_MIGRATION`.
  - Refused if the session user is a superuser or BYPASSRLS, if `endosser_proprietaire` fails, if the database is not at head, or if any of the five service users has an open session on the database (single writer).
- **Order:** `courses`, `chevaux`, `participations`, `performances_historiques`, `cotes_instantanees`, then `prediction_runs` together with `prediction_chevaux`.
  - Runs are batched by id range, and each batch inserts those runs and all their horse rows in the same transaction, as the 0003 seal requires.
  - Ids are copied as-is. Rows are read through the SQLAlchemy models, so instants become aware UTC, booleans become `bool` and dates become `date`. They are written with psycopg `COPY`.
- **Journal:** schema `migration_donnees` with table `journal_import`.
  - Columns: table name, last copied id, rows copied, status, source fingerprint, timestamps.
  - It is created by the tool as `role_proprietaire` and kept after the run as evidence.
  - The Alembic filter `inclure_nom` must exclude it.
- **Idempotence:**
  - No journal and any target table not empty → refuse.
  - Journal with another fingerprint → refuse.
  - Same fingerprint → resume, skipping tables marked complete.
  - All tables complete → no copy; only the checks run.
- **Sequences:** set to `max(id)` for every table; `is_called` false when the table is empty.
- **Checks** (also runnable alone with `--verifier`):
  - **Per table:** row count, `sum(id)`, and a SHA-256 over every row in id order, normalised the same way on both sides.
  - **Business aggregates:**
    - courses per date;
    - `sum(rang_arrivee)` of participations and their count with a non-null `cote_direct`;
    - `sum(rang)` of historical performances;
    - runs per variante and statut;
    - horse rows per run, then `sum(probabilite)` per variante, rounded to 6 decimals;
    - snapshots per `cible_minutes`.
  - **Structure:** every model index, unique constraint, check constraint and FK is present in PostgreSQL and the FKs are validated. Each sequence's `last_value` is at least `max(id)`.
  - **Report:** one line per check. Exit 0 if everything matches, 1 if a check fails, 2 if refused before any copy.
- **Logs:** progress per batch (table, ids, rows, duration). Never a URL with a password, and never row contents.

**Ask First:** Any Alembic revision, any model or compose change, a batch size above 100,000, dropping the journal.

**Never:**
- Write to the source, or delete or move any SQLite file or backup.
- Disable RLS, the seal trigger or FK checks, or use `session_replication_role`.
- Run as superuser, `TRUNCATE`, or `DELETE` on target tables.
- Touch the VPS or a production database.
- Print or commit a secret.
- Out of scope: compose and `pg_dump` (B2), the production cutover (B4).

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Happy path | consolidated source, empty target at head | every table copied, all checks OK, sequences ready | exit 0 |
| Interrupted | failure injected after batch N | batches up to N committed, journal at N | exit 1; rerun resumes at N+1, no duplicate, exit 0 |
| Rerun after success | complete journal, same source | no copy, checks rerun | exit 0 |
| Target not empty | rows present, no journal | nothing written | exit 2 |
| Other source | journal fingerprint differs | nothing written | exit 2 |
| WAL present | non-empty `-wal` next to the source | nothing read | exit 2, message gives the `.backup` command |
| Schema mismatch | missing or extra source column, unknown revision | nothing written | exit 2, names table and column |
| Forbidden account | superuser, a service user, target not at head | nothing written | exit 2 |
| Writer active | a service user connected to the target | nothing written | exit 2 |
| Tampered target | one value changed after the copy | `--verifier` names the table and the check | exit 1 |
| After copy | service user inserts a new row | id = max + 1, no conflict | N/A |

</frozen-after-approval>

## Code Map

- `backend/app/data/models.py` -- the 7 tables, their columns, unique indexes (`uq_prediction_runs_ml_version`, `uq_cotes_inst_participation_cible`) and the check `ck_prediction_runs_statut`. FKs: participations → courses and chevaux; performances → chevaux and participations (nullable); cotes → courses and participations; runs → courses; horse rows → runs.
- `backend/app/data/base_donnees.py:59` `InstantUTC`, `:134` `creer_moteur`, `:188` `metadonnees_cibles` (schema translation for SQLite reads), `:201` `inclure_nom` (add the journal schema exclusion here).
- `backend/app/data/comptes_postgresql.py:88` `endosser_proprietaire`, `:47` `UTILISATEUR_MIGRATION`, `VARIABLE_URL_MIGRATION`, and the service user names (for the active-writer check).
- `backend/app/data/migration.py` -- revision helpers, used to check that the target is at head and to list known revisions.
- `backend/alembic/versions/0003_pronostics_scelles.py` -- seal: a horse row must be inserted in the same transaction as its run.
- `backend/alembic/versions/0004_instants_timestamptz.py:32` `INSTANTS` -- naive SQLite text read as UTC; the same rule applies on read.
- `backend/scripts/provisionner_postgresql.py` -- style reference (argument parsing, refusals before any change, no secret in output). Tests use its functions to create a real `migration_user`.
- `backend/tests/conftest.py:163,187,231` `creer_base_vide_postgres`, `creer_base_postgres`, `creer_base_sqlite_migree`; `backend/tests/test_postgresql_comptes.py` -- real LOGIN user fixture pattern.
- Representative copy, outside the repo, never committed: `C:/Users/lazyd/AppData/Local/Temp/claude/5122a5707275151e/00e6d475-bbb6-4d63-8c21-b6f81389c72a/scratchpad/copie-donnees/hippique.db`.
  - 0001_baseline, with WAL, 1.9 GB.
  - Rows: courses 67,037; chevaux 66,386; participations 808,897; performances 827,170 (max id 827,213); cotes 28,094; runs 93,775; horse rows 1,142,314.

## Tasks & Acceptance

**Execution:**
- [x] `backend/app/jobs/migrer_vers_postgresql.py` (new) -- CLI (`--source`, `--taille-lot` default 20,000, `--verifier`), refusals, journal, batched COPY, sequences, checks, report, exit codes -- the tool.
- [x] `backend/app/data/base_donnees.py` -- exclude `migration_donnees` in `inclure_nom` -- `alembic check` stays clean.
- [x] `backend/tests/test_migrer_vers_postgresql.py` (new) -- one test per I/O matrix row, on a synthetic SQLite base (naive instants, booleans, NULLs, non-contiguous ids, a run with horse rows of every variante), against a real `migration_user`. Also: the source SHA-256 is unchanged; a batch boundary falls between two runs. PostgreSQL tests are skipped on SQLite with an explicit reason.
- [x] `docs/migration-sqlite-postgresql.md` (new) -- user and role matrix (7.2-B1), prerequisites, consolidated copy, execution, reading the report, validation procedure, resume procedure, rollback to the kept SQLite file, and a template for the representative run results.
- [x] `docs/postgresql-dev.md`, `_bmad-output/implementation-artifacts/deferred-work.md` -- link the new doc and mark B3 done.
- [x] `backend/alembic/versions/0006_incident_elargi.py` (new), `backend/app/data/models.py` -- `incident` becomes `varchar(64)` on PostgreSQL in `participations` and `performances_historiques`; SQLite keeps `String(16)` through `with_variant`, so its schema and the baseline snapshot are unchanged -- owner decision of 2026-12-27 (Ask First), after the representative run found 105,316 values longer than 16 characters.

**Acceptance Criteria:**
- Given the full suite, when it runs on SQLite and on PostgreSQL 17 (port 55432), then 0 failed, and `alembic check` is clean on both.
- Given the representative copy (consolidated with `.backup` into the scratchpad) and a provisioned, empty database on `pg-test-p4`, when the job runs, then every check passes, and the run time and per-table counts are recorded in the doc.
- Given that same run killed during `prediction_chevaux`, when rerun, then it completes with all checks OK.
- Given every new test, when run against a tool that skips the journal, then the resume and idempotence tests fail.

## Design Notes

- **Why read through the models:** SQLite stores naive UTC text, `0`/`1` booleans and ISO dates. Reading through `InstantUTC` and the model types yields the same Python values that PostgreSQL returns, so one normalisation serves the per-row digest on both sides.
- **Why the journal is in the target:** the batch and its progress line commit together, so a crash cannot leave a batch copied but unrecorded.
- **Why run and horse batches:** horse ids do not follow run ids. Batching by run id with `WHERE run_id BETWEEN` keeps every run with all its horses.
- **Deviation found during implementation:** PostgreSQL refuses `COPY FROM` on a table under row-level security. Each batch is copied into a temporary table, then written with `INSERT … SELECT`, so RLS policies, FKs and the seal trigger still apply.
- **Revision 0006:** the copy found PMU incident codes up to 35 characters. Ingestion on PostgreSQL would also have failed on them. The fix lives in the schema, not in the data.

## Verification

**Commands:**
- `python -m pytest -q -rs` (from `backend/`) -- expected: 0 failed.
- `TEST_POSTGRES_URL=postgresql+psycopg://postgres:test@127.0.0.1:55432/postgres python -m pytest -q -rs` -- expected: 0 failed.
- `alembic check` on SQLite and on PostgreSQL at head -- expected: no difference.
- Representative run, then `--verifier` -- expected: exit 0, and the counts match the Code Map.

## Suggested Review Order

**Copy orchestration**

- Entry point: refusals, journal, batches, sequences, checks, exit codes in one pass.
  [`migrer_vers_postgresql.py:794`](../../backend/app/jobs/migrer_vers_postgresql.py#L794)

- Run and horse rows copied per run-id range in one transaction (seal trigger).
  [`migrer_vers_postgresql.py:494`](../../backend/app/jobs/migrer_vers_postgresql.py#L494)

- COPY into a temp table, then INSERT … SELECT: RLS forbids COPY FROM.
  [`migrer_vers_postgresql.py:434`](../../backend/app/jobs/migrer_vers_postgresql.py#L434)

- Journal row committed with each batch: the resume point.
  [`migrer_vers_postgresql.py:356`](../../backend/app/jobs/migrer_vers_postgresql.py#L356)

**Refusals before any write**

- Target: superuser, BYPASSRLS, advisory lock, SET ROLE owner.
  [`migrer_vers_postgresql.py:273`](../../backend/app/jobs/migrer_vers_postgresql.py#L273)

- Target: head revision, active service or migration_user sessions, foreign rows.
  [`migrer_vers_postgresql.py:309`](../../backend/app/jobs/migrer_vers_postgresql.py#L309)

- Source values PostgreSQL would reject (length, NUL), named without values.
  [`migrer_vers_postgresql.py:202`](../../backend/app/jobs/migrer_vers_postgresql.py#L202)

- Source FK orphans via PRAGMA foreign_key_check, read-only.
  [`migrer_vers_postgresql.py:238`](../../backend/app/jobs/migrer_vers_postgresql.py#L238)

**Proof of identity**

- Per-row SHA-256 with one normalisation on both sides.
  [`migrer_vers_postgresql.py:581`](../../backend/app/jobs/migrer_vers_postgresql.py#L581)

- Business aggregates compared as sorted dicts, collation-independent.
  [`migrer_vers_postgresql.py:663`](../../backend/app/jobs/migrer_vers_postgresql.py#L663)

- Indexes, uniques, checks, FKs, validated constraints, sequences.
  [`migrer_vers_postgresql.py:701`](../../backend/app/jobs/migrer_vers_postgresql.py#L701)

- Driver errors logged as SQLSTATE and names only, never row values.
  [`migrer_vers_postgresql.py:770`](../../backend/app/jobs/migrer_vers_postgresql.py#L770)

**Schema: incident widened (owner decision 2026-12-27)**

- varchar(64) on PostgreSQL; downgrade refuses rather than truncate.
  [`0006_incident_elargi.py:59`](../../backend/alembic/versions/0006_incident_elargi.py#L59)

- with_variant keeps SQLite's declaration, so no SQLite table rebuild.
  [`models.py:21`](../../backend/app/data/models.py#L21)

- Journal schema kept out of Alembic autogenerate.
  [`base_donnees.py:205`](../../backend/app/data/base_donnees.py#L205)

**Tests and docs**

- One test per I/O matrix row plus review refusals, against a real migration_user.
  [`test_migrer_vers_postgresql.py:1`](../../backend/tests/test_migrer_vers_postgresql.py#L1)

- 0006 round trip, refused downgrade, real ingestion path with the 35-char code.
  [`test_postgresql_droits.py:689`](../../backend/tests/test_postgresql_droits.py#L689)

- Operator procedure, resume, rollback, measured representative run.
  [`migration-sqlite-postgresql.md:1`](../../docs/migration-sqlite-postgresql.md#L1)
