---
title: 'Fix — civil race dates in Europe/Paris, history rows re-dated, duplicates quarantined'
type: 'bugfix'
created: '2026-12-26'
status: 'done'
baseline_commit: 'a7630a089d40b117c8d1fb9a10ca6f582aa17d79'
review_loop_iteration: 1
context:
  - '{project-root}/docs/postgresql-dev.md'
  - '{project-root}/_bmad-output/implementation-artifacts/spec-7-2c-timestamptz.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** `pmu_client._epoch_ms_to_date` converts PMU epochs, which are midnight Europe/Paris, using the machine's time zone. In a UTC container every historical performance is therefore dated the day before.

The representative copy shows the damage:
- 29,811 rows have no race for that horse at that track on their date, but do have one the next day;
- none show the opposite shift;
- 26,409 pairs are the same race stored on day J and day J+1;
- 28,293 of these rows are from 2026, when ingestion moved to Docker.

Elsewhere, `date.today()` and `instant.date()` take the UTC day as the race day, so between 0 h and 1 h or 2 h in Paris, "today" is still the previous day.

**Approach:** Owner decision, 2026-12-26: **a race day is the Europe/Paris civil date**.
- Fix the conversion and the race-day call sites with Paris helpers.
- Repair existing data with a one-off job `corriger_dates_historique`:
  - it simulates by default;
  - it re-dates rows whose shift is proven;
  - it moves the shifted copy of a duplicate to a quarantine table, so no row is lost.

## Boundaries & Constraints

**Always:**
- **`base_donnees.py` helpers:** `PARIS = ZoneInfo("Europe/Paris")`, plus:
  - `date_paris(epoch_ms)`, returning None for None, bool or non-numbers, like `_epoch_ms_to_instant`;
  - `jour_paris(instant=None)`, where None means `maintenant_utc()`, a naive instant is read as UTC, and the result is the Paris civil date.

  Neither helper depends on the process time zone.
- **Use `jour_paris` for every race-day decision:**
  - `routes_dashboard.py:32-33`;
  - `ingest_daily.py:79` (the `--date` default);
  - `bilan_pronostics.py:274,310`;
  - `rebuild_historique.py:143`;
  - `cotes_instantanees.py:98,176-178`;
  - `predict.py:55,63`;
  - `scheduler.py:32,54,66-83`.

  The scheduler's trigger hour stays UTC as documented, but the day it ingests is the Paris day. `vision_client.py:167` is a quota counter, not a race day, and is left unchanged. `pronostics_ml.py` already uses Paris.
- **`pmu_client._epoch_ms_to_date`** delegates to `date_paris`.
- **Revision `0007_quarantaine_historique`**, on both databases. It creates `courses.performances_historiques_quarantaine`:
  - every column of `performances_historiques` copied as values, with no FK;
  - plus `id_origine` (unique), `id_conservee`, `motif` and `ecartee_le` (an instant).

  On PostgreSQL:
  - the table is owned by `role_proprietaire`;
  - SELECT is granted to the five roles, and INSERT to `role_ingestion`;
  - nobody gets UPDATE or DELETE.

  The revision has a downgrade. A model is added, so `alembic check` stays clean.
- **Job `python -m app.jobs.corriger_dates_historique`:**
  - **Mode:** simulation by default, which writes nothing. It reports counts, splits them by year, and lists up to 20 example rows.
  - **Applying (`--appliquer`):**
    - on SQLite it first writes its own dedicated backup, `hippique.db.avant-correction-dates-<UTC timestamp>.bak`, through the SQLite backup API, with no rotation and no deletion; it refuses to start without enough free disk space, and logs the backup path whether the correction then succeeds or fails (owner decision, 2026-12-27);
    - it then works in one transaction;
    - on PostgreSQL it runs as `DATABASE_URL`, which must pass the account guard of the ingestion user.
  - **Proven shift:** a row `r` of `performances_historiques` is shifted when:
    - no participation of `r.cheval_id` exists in a course at `r.hippodrome` dated `r.date_course`;
    - one exists for `r.date_course + 1`, in a course with the same discipline as `r` and the same distance (distance compared only when known on both sides).
  - **What happens to a shifted row:**
    - if exactly one other row for the same horse and track is dated `r.date_course + 1`, with the same discipline and the same distance (when known on both sides), and that twin is not itself a proven shift, then `r` is inserted into quarantine with `motif='doublon_decale'` and the kept row's id, and then removed from `performances_historiques`;
    - if no row for the same horse and track is dated `r.date_course + 1`, its `date_course` is increased by one day;
    - any other case (content mismatch with the next-day course or the twin, several twins, a chain J/J+1/J+2) is a **conflict**: counted, listed as an example, left untouched.
  - The report also counts duplicates whose rank or field size differ from their twin; they do not block (owner decision, 2026-12-27: distance and discipline must match, rank and field size are informative).
  - **Unverifiable rows**, with no match on either day, are counted and left untouched.
  - **Rerun:** a second run finds 0 rows.
- **Copy to PostgreSQL:** the 7.2-B3 tool (`app/jobs/migrer_vers_postgresql.py`) copies the quarantine table too. It comes after `performances_historiques`, and gets the same checks.
- **Flutter:** `CourseSummary.fromJson` and `fromMap` refuse an `heure_depart` without a time zone offset (or `Z`) with a `FormatException`. A valid value is always held in UTC.

**Ask First:** Re-dating rows that are not proven (no match on either day). Deleting quarantined rows. Retraining the model (a separate decision, made from the daily bilans).

**Never:**
- Delete a row without first writing it to quarantine in the same transaction.
- Touch the VPS or a production database.
- Remove a SQLite backup.
- Change the stored instants (0004) or the scheduler's UTC trigger hour.
- Disable a test.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Winter epoch | midnight Paris, 2026-01-15, process TZ=UTC, and again with TZ=Pacific/Auckland | `date(2026,1,15)` in both | N/A |
| Summer epoch | midnight Paris, 2026-07-15 (UTC+2), same two time zones | `date(2026,7,15)` | N/A |
| DST days | midnight Paris on 2026-03-29 and 2026-10-25 | the same civil date | N/A |
| Late UTC evening | `jour_paris(2026-01-15 23:30 UTC)` | 2026-01-16 | N/A |
| Summer UTC evening | `jour_paris(2026-07-15 22:30 UTC)` | 2026-07-16 | N/A |
| Simulation | base with shifted, duplicate, unverifiable and correct rows | report counts match the fixture; database unchanged | exit 0 |
| Apply | same base, `--appliquer` | shifted row re-dated, duplicate in quarantine, total rows (main table plus quarantine) unchanged | backup written first on SQLite |
| Rerun | after apply | 0 to fix, nothing written | exit 0 |
| Unique conflict | shifted row whose J+1 twin exists | quarantined, never updated into a violation | N/A |
| Content conflict | shifted row whose next-day course or twin has another distance or discipline; or a chain J/J+1/J+2 | counted as conflict, untouched by apply | N/A |
| Backup kept | `--appliquer` on SQLite with older `.bak` files present | dedicated backup written; no existing backup removed | refused before any write if disk space is short |
| Flutter, naive time | `"2026-01-15T13:50:00"` | `FormatException` | N/A |
| Flutter, offset | `"2026-01-15T13:50:00+00:00"` | UTC instant 13:50 | N/A |

</frozen-after-approval>

## Code Map

- `backend/app/data/pmu_client.py:92-104` -- `_epoch_ms_to_date` (the bug) and `_epoch_ms_to_instant` (the pattern for refusing bad values). History rows are built at `:288`.
- `backend/app/data/base_donnees.py:43-56` -- `maintenant_utc`, `en_utc`; the new helpers go next to them.
- `backend/app/jobs/pronostics_ml.py:65,150-158` -- existing Paris logic, to switch to the shared `PARIS`.
- Race-day call sites: the list under Always (lines measured on 49f3814).
- `backend/app/data/models.py:95-130` -- `PerformanceHistorique` and `uq_perf_hist_cheval_date_hippo`.
- `backend/alembic/versions/0005_proprietaire_force_rls.py` -- the ownership pattern (the latest revision is `0006_incident_elargi`). `0002` shows the grants pattern.
- `backend/scripts/demarrer_api.py` -- the SQLite backup helper (keeps 3 copies).
- `backend/app/jobs/migrer_vers_postgresql.py` (from 7.2-B3) -- the ordered table list to extend.
- `mobile/lib/models/course_summary.dart:47-48,90-91` -- parsing of `heure_depart`.
- Evidence queries, read-only on the representative copy: the shift (match on the next day only), the J/J+1 pairs, and the split by year.
- Environment (this PC, Windows, Git Bash):
  - Python with all dependencies: `/c/Users/lazyd/prediction-hyppique/backend/.venv/Scripts/python.exe` (the system Python has no psycopg). Flutter: `/c/Users/lazyd/flutter/bin/flutter`.
  - PostgreSQL 17 test server: container `pg-test-p4`, 127.0.0.1:55432, superuser `postgres`/`test`. Never two PostgreSQL test runs at once. Drop any database created by hand afterwards: leftover CONNECT grants break `DROP ROLE` in `tests/test_postgresql_comptes.py`.
  - Representative copy (1.9 GB, 0001_baseline, consolidated): `C:/Users/lazyd/AppData/Local/Temp/claude/5122a5707275151e/00e6d475-bbb6-4d63-8c21-b6f81389c72a/scratchpad/consolidee/hippique.db`. It is the 7.2-B3 reference source: never modify it. Make a working copy with the SQLite backup API under `…/scratchpad/dates-paris/`, upgrade that copy to head, and run simulation and apply only there.
  - Never touch the VPS, the production volume, or the PC Docker stack `prediction-hyppique-*`. No commit, no push.

## Tasks & Acceptance

**Execution:**
- [x] `backend/app/data/base_donnees.py` -- `PARIS`, `date_paris`, `jour_paris` -- one rule for civil dates.
- [x] `backend/app/data/pmu_client.py`, `routes_dashboard.py`, `ingest_daily.py`, `bilan_pronostics.py`, `rebuild_historique.py`, `cotes_instantanees.py`, `predict.py`, `scheduler.py`, `pronostics_ml.py` -- switch to the helpers -- race day = Paris.
- [x] `backend/alembic/versions/0007_quarantaine_historique.py` (new), `backend/app/data/models.py` -- the quarantine table and its grants.
- [x] `backend/app/jobs/corriger_dates_historique.py` (new) -- simulation, `--appliquer`, report, idempotence.
- [x] `backend/app/jobs/migrer_vers_postgresql.py` -- add the quarantine table to the copy and its checks.
- [x] `backend/tests/test_dates_paris.py` and `backend/tests/test_corriger_dates_historique.py` (new) -- every matrix row, on SQLite and PostgreSQL. The process time zone is switched with `time.tzset` where available and skipped with a reason on Windows. The helper tests themselves must not depend on it.
- [x] `mobile/lib/models/course_summary.dart`, `mobile/test/models/course_summary_test.dart` -- refuse naive values and keep UTC.
- [x] `docs/migration-sqlite-postgresql.md` -- B4 order: stop writers, upgrade SQLite to head, simulate then apply the correction, consolidated copy, B3 copy.

**Acceptance Criteria:**
- Given the full backend suite on SQLite and PostgreSQL 17, and `flutter test`, when run, then 0 failed and `alembic check` is clean on both.
- Given the representative copy, consolidated and upgraded to head in the scratchpad, when simulated and then applied, then the report shows about 29,811 proven shifts, of which about 24,231 are duplicates (with the hardened rule of review loop 1: 29,809 shifts, 24,229 duplicates, 5,580 re-dated, 2 conflicts); total rows are unchanged; and the evidence queries return 0 afterwards, apart from the conflicts the report lists.
- Given the tests run against the old `_epoch_ms_to_date`, then the epoch tests fail.

## Design Notes

- **Branch:** `fix/dates-civiles-paris`, created from `feat/7-2b3-migration-donnees` once 7.2-B3 is committed. The revision chains after 0006_incident_elargi (added to 7.2-B3 on 2026-12-27), and the B3 tool must copy the new table.
  - A hotfix on `main` would not reach production sooner: the VPS runs image b957da5, SSH is blocked, and deploying needs a new image anyway.
  - The fix ships with the 7.2 stack, before the 7.2-B4 cutover.
- **Why only proven rows are touched:** history rows fetched while ingestion ran natively on the PC were dated correctly. Only a matching race proves a shift. The remaining rows are reported, and refetching them is a later decision.
- **The ML features** built on 2026-11-16 include the duplicates. Whether to retrain is recorded as a follow-up, not done here.

## Verification

**Commands:**
- `python -m pytest -q -rs` (from `backend/`), then again with `TEST_POSTGRES_URL=postgresql+psycopg://postgres:test@127.0.0.1:55432/postgres` -- expected: 0 failed.
- `alembic check` on SQLite and on PostgreSQL -- expected: no difference.
- `flutter test` (from `mobile/`) -- expected: 0 failed.
- On the representative copy: simulation, apply, then the evidence queries -- expected: 0 proven shifts left.

## Spec Change Log

- **2026-12-27, review loop 1 (intent gaps resolved by the owner):**
  - *Trigger:* the review found that the backup helper named in the spec rotates 3 copies, which contradicts "Never remove a SQLite backup"; and that the proof rule compared only horse, track and date, so a genuine race could be quarantined.
  - *Amended (frozen, owner decisions 2026-12-27):* dedicated non-rotating backup; proven shift and duplicate also require the same discipline and distance (when known); several twins or a chain J/J+1/J+2 is a conflict, left untouched; rank and field-size differences are reported, not blocking. Two matrix rows added.
  - *Measured on the pre-correction copy:* next-day course distance matches for 29,809 of 29,811 shifted rows, discipline for all; no chains, no multiple twins; duplicates: 18,059 identical, 6,172 differ (field size 5,996, rank 214, distance 2).
  - *Known-bad state avoided:* deleting older `.bak` files; quarantining a row that is not the same race.
  - *KEEP:* everything else of the first implementation — helpers, call sites, revision 0007 and its rights, B3 tool extension, Flutter parsing, one-transaction apply with recheck of each row, simulation report, evidence queries, docs. Only the backup and the classification change.
- **Scheduler reading (clarification, not an intent change):** "trigger hour stays UTC" means ingestion of Paris day D is due from `RUN_HOUR` UTC on calendar day D, never between 22:00/23:00 UTC and midnight UTC of D-1. The same rule applies to the daily bilan's hour in `bilan_pronostics`.

## Suggested Review Order

**Race day = Paris civil date**

- Entry point: the two helpers every race-day decision now goes through.
  [`base_donnees.py:88`](../../backend/app/data/base_donnees.py#L88)

- PMU epochs are Paris midnights; conversion no longer depends on process TZ.
  [`base_donnees.py:72`](../../backend/app/data/base_donnees.py#L72)

- The original bug: history dates converted with the machine zone.
  [`pmu_client.py:93`](../../backend/app/data/pmu_client.py#L93)

**Scheduling around UTC midnight**

- Target day = UTC date of (now − hour): never fires early, late hours still fire.
  [`scheduler.py:48`](../../backend/app/jobs/scheduler.py#L48)

- Daily bilan follows the same rule with a 24 h catch-up window.
  [`bilan_pronostics.py:268`](../../backend/app/jobs/bilan_pronostics.py#L268)

- Odds window spans yesterday, today, tomorrow in Paris for after-midnight races.
  [`cotes_instantanees.py:101`](../../backend/app/jobs/cotes_instantanees.py#L101)

**History correction (data integrity)**

- Classification: proven shift, duplicate, re-date or conflict, content must match.
  [`corriger_dates_historique.py:216`](../../backend/app/jobs/corriger_dates_historique.py#L216)

- Same race only if discipline known and equal, distance equal when known.
  [`corriger_dates_historique.py:201`](../../backend/app/jobs/corriger_dates_historique.py#L201)

- One transaction, row recheck, totals and quarantine verified before commit.
  [`corriger_dates_historique.py:418`](../../backend/app/jobs/corriger_dates_historique.py#L418)

- Dedicated non-rotating backup, disk-space refusal before any write.
  [`corriger_dates_historique.py:463`](../../backend/app/jobs/corriger_dates_historique.py#L463)

- Account guard, SQLite write lock, SERIALIZABLE on PostgreSQL, exit codes.
  [`corriger_dates_historique.py:513`](../../backend/app/jobs/corriger_dates_historique.py#L513)

**Quarantine table**

- Revision 0007: table, owner, minimal grants; downgrade refuses if not empty.
  [`0007_quarantaine_historique.py:75`](../../backend/alembic/versions/0007_quarantaine_historique.py#L75)

- Model kept in step so alembic check stays clean.
  [`models.py:137`](../../backend/app/data/models.py#L137)

- B3 copy tool includes the quarantine table after the history.
  [`migrer_vers_postgresql.py:91`](../../backend/app/jobs/migrer_vers_postgresql.py#L91)

**Mobile and peripherals**

- Start times without an offset are refused instead of read as device-local.
  [`course_summary.dart:8`](../../mobile/lib/models/course_summary.dart#L8)

- Guard test against machine-day or UTC-day race decisions coming back.
  [`test_dates_paris.py:218`](../../backend/tests/test_dates_paris.py#L218)

- Correction job tests: matrix, conflicts, chain, backup, lock, exit codes.
  [`test_corriger_dates_historique.py:1`](../../backend/tests/test_corriger_dates_historique.py#L1)

- Switchover order and measured correction on the representative copy.
  [`migration-sqlite-postgresql.md:1`](../../docs/migration-sqlite-postgresql.md#L1)
