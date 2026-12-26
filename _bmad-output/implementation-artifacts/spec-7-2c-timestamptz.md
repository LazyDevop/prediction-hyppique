---
title: 'Story 7.2-C — Timezone-aware instants (timestamptz on PostgreSQL, UTC everywhere)'
type: 'feature'
created: '2026-12-24'
status: 'done'
baseline_commit: 'd4af0397d93587cede7d1b381a24cb51f6675348'
review_loop_iteration: 0
context:
  - '{project-root}/_bmad-output/implementation-artifacts/epic-7-context.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Every stored instant is a naive `DateTime`. In the containers (no `TZ`, so UTC) the values happen to be UTC. On any other host they are local time, and PostgreSQL would store them as `timestamp without time zone`. AD-12 requires aware UTC instants and `timestamptz`.

**Approach:** Third slice of story 7.2 (owner split, 2026-12-24).
- One column type, `InstantUTC`, used by the 8 instant columns. It is `timestamptz` on PostgreSQL. On SQLite it keeps the exact current text format, storing naive UTC.
- Values read from either database are always aware UTC.
- Every writer and every clock produces aware UTC.
- A PostgreSQL-only revision (0004, renumbered on integration) converts the columns. Production SQLite stays byte-identical.

## Boundaries & Constraints

**Always:**
- Instant columns:
  - `courses.heure_depart`
  - `participations.cote_reference_le`, `participations.cote_direct_le`
  - `prediction_runs.cree_le`, `prediction_runs.donnees_le`
  - `cotes_instantanees.pris_le`, `cotes_instantanees.cote_direct_le`, `cotes_instantanees.cote_reference_le`
- `Date` columns stay `Date`.
- Binding a value:
  - an aware value is converted to UTC;
  - a naive value is taken as UTC, because all legacy rows and container values are UTC.
- Storage per dialect:
  - SQLite: tzinfo is stripped, so the text is identical to today. Text ORDER BY and comparisons (`cree_le <= heure_depart`) keep working.
  - PostgreSQL: the PG engine sets session `timezone=UTC`.
- Revision `0004_instants_timestamptz`:
  - PG upgrade: `ALTER COLUMN … TYPE timestamptz USING col AT TIME ZONE 'UTC'`.
  - PG downgrade: the reverse.
  - SQLite: no-op. The `sqlite_master` snapshot test stays green.
  - Autogenerate still finds no difference on both dialects.
- Fixed writers produce aware UTC:
  - `pmu_client._epoch_ms_to_datetime` and `_epoch_ms_to_utc_naive`;
  - `cotes_instantanees` `pris_le`;
  - `routes_pronostics.maintenant()`;
  - default clocks (`horloge=datetime.now`) in `pronostics_ml`, `cotes_instantanees`, `predict`, `scheduler`, `rebuild_historique`;
  - `donnees_du_matin` (midnight UTC, aware).
- Behaviour is unchanged where these values are compared or displayed:
  - the race-day and `BILAN_HEURE` logic keep their current UTC semantics;
  - the wire keeps UTC with an offset;
  - the mobile app needs no change.

**Ask First:**
- Any change to the meaning of "today" or of a scheduled hour (UTC → Paris).
- Any change to a stored JSON payload or hash input. This includes `parametres.instantane_pris_le`: keep its current string form.

**Never:**
- Touch the VPS, compose files, `.env` or the production database.
- Rewrite existing SQLite rows.
- Convert `Date` columns.
- Change the Dart app.
- Lift the shared-secret lock.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Legacy SQLite row | text `2026-11-23 14:05:00` | read as `14:05+00:00` | N/A |
| Aware non-UTC write | `15:05+01:00` | SQLite text `2026-11-23 14:05:00…`; PG `14:05+00` | N/A |
| Naive write | `14:05` naive | stored as 14:05 UTC | N/A |
| PG upgrade with rows | timestamp `14:05` | timestamptz `14:05+00`, same row count | N/A |
| PMU epoch on a Paris host | `heureDepart` ms, `TZ=Europe/Paris` | same aware UTC instant as on a UTC host | N/A |
| Freeze comparison | aware `now` vs stored `heure_depart` | no TypeError; same result as before | N/A |

</frozen-after-approval>

## Code Map

- `backend/app/data/models.py` -- instant columns at :33, :81–82, :148, :176, :224, :227, :229.
- `backend/app/data/base_donnees.py` -- add `InstantUTC` here (`TypeDecorator`, `cache_ok=True`, `load_dialect_impl`). The PG `creer_moteur` options add `-c timezone=UTC` beside the `search_path`.
- `backend/alembic/versions/0002_schemas_roles_droits.py` -- previous head. New `0004_instants_timestamptz.py`: `op.get_bind().dialect.name != "postgresql"` → return.
- Writers to fix:
  - `backend/app/data/pmu_client.py`: :98–101 (naive `fromtimestamp`) and :104–109. `_epoch_ms_to_date` (:95) is a Date and stays out of scope.
  - `backend/app/jobs/cotes_instantanees.py`: :127, default clock :160.
  - `backend/app/api/routes_pronostics.py`: :22–23.
  - `backend/app/jobs/pronostics_ml.py`: clock :354, `donnees_du_matin` :163, JSON `instantane_pris_le` :299 (keep the string unchanged).
  - `backend/app/jobs/predict.py`: :82, :84.
  - `backend/app/jobs/scheduler.py`: :51, :60.
  - `backend/app/jobs/rebuild_historique.py`: :85.
- Comparison sites that must not raise:
  - `routes_pronostics.py:57`
  - `predict.py:55`
  - `cotes_instantanees.py:103–129`
  - `pronostics_ml.py:255–312`, :376–381
  - `repository.cle_recence` (:389, `max()`)
  - `deps_droits.py:119,140`
- Already aware, reuse as-is:
  - `pronostics_ml.heure_paris` (:143–155);
  - `schemas/course.py` `_en_utc` (:7–13). The `CourseOut.heure_depart` validator (:86–94) should also normalize aware values to UTC.
- `backend/app/data/repository.py:924,926` -- dashboard `isoformat()` gains `+00:00`. `static/dashboard.html:320` slices `[11:16]`, which still works.
- Tests:
  - about 157 naive literals, in `test_pronostics_ml.py`, `test_routes_pronostic_publie.py`, `test_repository.py` and others;
  - naive clock monkeypatches at `test_routes_pronostics.py:45` and `test_postgresql_droits.py:231`;
  - `FUSEAU_HORLOGE` cases;
  - `test_pmu_client.py:202–212` (TZ test).
  - Writing naive literals stays valid. Assertions on values read back must compare aware values, so add a small `utc(...)` helper in the tests.

## Tasks & Acceptance

**Execution:**
- [x] `backend/app/data/base_donnees.py` -- `InstantUTC` and the PG session `timezone=UTC` -- single place for dialect behaviour.
- [x] `backend/app/data/models.py` -- the 8 columns use `InstantUTC`.
- [x] `backend/alembic/versions/0004_instants_timestamptz.py` (new) -- PG-only conversion and its downgrade.
- [x] Writers and clocks listed in the Code Map -- aware UTC. `schemas/course.py` normalizes `heure_depart` to UTC.
- [x] Tests -- adapt the assertions. Add tests for every I/O matrix row: a type round-trip on SQLite and PG, a PG upgrade with existing naive rows (row count and value), and the PMU epoch under `TZ=Europe/Paris`. Keep the 7.2-A snapshot and autogenerate tests green.
- [x] `_bmad-output/implementation-artifacts/deferred-work.md` -- mark the AD-12 `pmu_client` naive-defect entry resolved by this spec. Append-only note.

**Acceptance Criteria:**
- Given no `TEST_POSTGRES_URL`, when `pytest` runs, then everything passes.
- Given a local `postgres:17` and `TEST_POSTGRES_URL`, when `pytest` runs, then everything passes, including revision 0004.
- Given the production SQLite pattern, when `upgrade head` runs, then `sqlite_master` and the stored text values are unchanged.
- Given any instant read back from the repository, when inspected, then `tzinfo` is UTC.

## Design Notes

A naive value at bind time is accepted as UTC rather than refused. Every production value is already UTC, and refusing would turn a missed writer into an ingestion crash on the VPS. The fixed writers and clocks make naive writes the exception. Reads are always aware, so a remaining naive `now()` meets an aware value and raises `TypeError` in the tests. That catches missed clocks.

```python
class InstantUTC(TypeDecorator):
    impl = DateTime; cache_ok = True
    def load_dialect_impl(self, d): return d.type_descriptor(DateTime(timezone=d.name == "postgresql"))
    def process_bind_param(self, v, d): ...  # → UTC; strip tz on sqlite
    def process_result_value(self, v, d): ...  # → aware UTC
```

## Verification

**Commands:**
- `cd backend && python -m pytest -q` (Git Bash) -- expected: all pass, PG tests skipped with a reason.
- `TEST_POSTGRES_URL=postgresql+psycopg://postgres:test@localhost:55432/postgres python -m pytest -q` (container `pg-test-72a`) -- expected: all pass.

## Suggested Review Order

**One column type for every instant**

- Entry point: `InstantUTC`, timestamptz on PostgreSQL, unchanged naive-UTC text on SQLite.
  [`base_donnees.py:59`](../../backend/app/data/base_donnees.py#L59)

- Bind: aware → UTC, naive taken as UTC, ISO string parsed, anything else refused.
  [`base_donnees.py:73`](../../backend/app/data/base_donnees.py#L73)

- Read: always aware UTC, on both dialects.
  [`base_donnees.py:86`](../../backend/app/data/base_donnees.py#L86)

- Shared helpers every clock and validator now uses.
  [`base_donnees.py:43`](../../backend/app/data/base_donnees.py#L43)

- PostgreSQL session forced to UTC; caller `connect_args` merged, never overwritten.
  [`base_donnees.py:157`](../../backend/app/data/base_donnees.py#L157)

- The 8 instant columns switch to the new type; `Date` columns untouched.
  [`models.py:33`](../../backend/app/data/models.py#L33)

**PostgreSQL conversion**

- Columns converted, existing values read as UTC (`AT TIME ZONE 'UTC'`).
  [`0004_instants_timestamptz.py:32`](../../backend/alembic/versions/0004_instants_timestamptz.py#L32)

- No-op on SQLite; downgrade restores naive UTC timestamps.
  [`0004_instants_timestamptz.py:54`](../../backend/alembic/versions/0004_instants_timestamptz.py#L54)

**Writers and clocks produce aware UTC**

- PMU epoch → aware UTC whatever the host zone; non-numbers give None.
  [`pmu_client.py:98`](../../backend/app/data/pmu_client.py#L98)

- Odds snapshot time and the loop's default clock.
  [`cotes_instantanees.py:128`](../../backend/app/jobs/cotes_instantanees.py#L128)

- POST /pronostics freeze clock.
  [`routes_pronostics.py:23`](../../backend/app/api/routes_pronostics.py#L23)

- ML loop clock; `BILAN_HEURE` documented as a UTC hour.
  [`pronostics_ml.py:361`](../../backend/app/jobs/pronostics_ml.py#L361)

- Stored JSON `instantane_pris_le` kept in its old naive form (hash inputs unchanged).
  [`pronostics_ml.py:304`](../../backend/app/jobs/pronostics_ml.py#L304)

- Departure time on the wire normalised to UTC with the shared helper.
  [`course.py:81`](../../backend/app/schemas/course.py#L81)

**Tests**

- Production default clocks must be aware UTC (guards against a silent revert).
  [`test_instants_utc.py:138`](../../backend/tests/test_instants_utc.py#L138)

- POST /pronostics with the real clock, no injection.
  [`test_routes_pronostics.py:76`](../../backend/tests/test_routes_pronostics.py#L76)

- SQLite text byte-identical; legacy rows read back as UTC.
  [`test_instants_utc.py:215`](../../backend/tests/test_instants_utc.py#L215)

- PostgreSQL upgrade with existing rows: counts and all 8 columns.
  [`test_instants_utc.py:318`](../../backend/tests/test_instants_utc.py#L318)

- Production SQLite pattern: stored text and `typeof` unchanged after upgrade.
  [`test_migration.py:811`](../../backend/tests/test_migration.py#L811)
