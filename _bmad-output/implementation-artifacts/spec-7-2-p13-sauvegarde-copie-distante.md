---
title: 'Fix P13 — a daily backup counts as done only once its off-host copy is verified'
type: 'bugfix'
created: '2026-12-28'
status: 'done'
baseline_commit: 'bdb3a66783dc0914eff41fe1d57c095946b8ec0d'
review_loop_iteration: 0
context:
  - '{project-root}/docs/sauvegarde-postgresql.md'
  - '{project-root}/docs/bascule-postgresql.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:**
- The B2a job (`sauvegarder()`) writes the local manifest before the remote copy.
- `sauvegarde_quotidienne` reads "done today" from the newest local manifest, and keeps a failure in memory only.
- Rehearsal v2 (`docs/bascule-postgresql.md` §2, "Constats nouveaux" 3) showed the consequence: when the remote copy fails and the container then restarts, the day counts as done and no off-host copy exists until the next day.

**Approach:**
1. The job writes a success marker as soon as today's pair is verified remotely.
2. The loop decides from that marker, and from a failure marker it persists itself.
3. `prochaine_action` stays unchanged.

## Boundaries & Constraints

**Always:**
- **Success marker** — `SAUVEGARDE_DOSSIER/.derniere-copie-distante.json`:
  - written by `sauvegarder()` right after `televerser_paire` succeeds for the pair of this run, before the catch-up (rattrapage) and retention steps, so a manual run counts too;
  - content: `{"instant": "<UTC ISO, Z>", "fichier": "<dump name>", "sha256": "<hex>"}`;
  - written atomically (temporary file in the same directory, then `os.replace`), mode 0600;
  - a write failure turns the run into a failure, with step name "marqueur" and exit 1; the local and remote copies are kept.
- **Loop:**
  - `reussie_le` is the UTC date of the marker's `instant`;
  - a missing, unreadable or invalid marker gives None, and so does a marker dated after today (with a warning, as the current future-manifest rule does);
  - the marker is re-read after every job, whatever its exit code. If it now says today, the loop waits until tomorrow, so an exit code ≠ 0 caused by catch-up or retention never triggers a new dump.
- **Failure marker** — `SAUVEGARDE_DOSSIER/.dernier-echec`:
  - holds a UTC instant;
  - written atomically by the loop when a job ends ≠ 0 and the success marker is not dated today;
  - read at start-up as `echec_le` (unreadable → None);
  - removed once the success marker is dated today.
- Both markers are ignored by retention, by orphan detection and by `rattraper`. Their names do not match `instant_du_nom`, which must be checked by a test, never assumed.
- Log the file names only: no secrets, no URLs.

**Ask First:**
- changing the marker location or format;
- counting as done a run whose own pair has no verified remote copy;
- changing `prochaine_action`, the hour or the retry interval.

**Never:**
- remove or reorder the existing local-first steps of the job;
- delete a dump to "fix" state;
- read the remote (rclone) from the loop;
- touch the VPS or production;
- integrate commit 7667310.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Remote verified | job completes | marker = this run, exit 0 | N/A |
| Remote copy fails | `televerser_paire` raises | no marker written or changed, exit 1 | local copy kept (unchanged) |
| Catch-up or retention fails after remote verified | later step raises | marker = this run, exit 1; loop waits until tomorrow | N/A |
| Rehearsal case | today's manifest, no marker for today, container restarts at 15:00 UTC | job runs at once | N/A |
| Marker today | restart | waits until tomorrow 02:00 | N/A |
| Failure persisted | `.dernier-echec` 20 min ago, restart | waits 40 min, then retries | N/A |
| Future marker | marker dated tomorrow | treated as None, warning | N/A |
| Corrupt marker | invalid JSON | treated as None, job runs | warning |

</frozen-after-approval>

## Code Map

- `backend/app/jobs/sauvegarder_postgresql.py`:
  - `sauvegarder()`, lines 762-848: insert the marker write between `televerser_paire`, line 823, and `rattraper`, line 827, using `etape = "marqueur"`;
  - `ecrire_manifeste`, line 658: an example of a partial-then-replace write;
  - `instant_du_nom`, `sauvegardes_completes`, `orphelins`, lines 136-202: these must ignore the dot-files.
- `backend/app/jobs/sauvegarde_quotidienne.py`:
  - `derniere_reussite` and `lister_dossier`, which are manifest-based today: replace them with marker readers;
  - `boucle`: start-up read, re-read after each job, failure marker write and removal;
  - keep `prochaine_action`, `lancer_job` and `main` unchanged.
- `backend/tests/test_sauvegarde_quotidienne.py`: fake clock and fake job (`lancer`), with `tours`. `backend/tests/test_sauvegarde_postgresql.py`: `lancer`, `distant`, `test_copie_distante_en_echec`, line 554, and `test_retention_distante_en_echec`, line 651, are the patterns to extend.
- `docs/sauvegarde-postgresql.md` "Planification" and `docs/bascule-postgresql.md` P13 and checklist: update both.
- **Environment:**
  - venv: `/c/Users/lazyd/prediction-hyppique/backend/.venv/Scripts/python.exe`;
  - PostgreSQL test instance: `pg-test-p4` at `127.0.0.1:55432`, password `test`. Never run two PostgreSQL test runs at once;
  - never restart the `prediction-hyppique-*` stack.

## Tasks & Acceptance

**Execution:**
- [x] `backend/app/jobs/sauvegarder_postgresql.py` -- write the success marker after the verified remote copy; add a marker-write failure path -- off-host copy becomes the definition of "done".
- [x] `backend/app/jobs/sauvegarde_quotidienne.py` -- read the marker; re-read it after each job; persist and clear `.dernier-echec` -- restart-safe decisions.
- [x] `backend/tests/test_sauvegarde_postgresql.py` -- tests:
  - the marker is written only after the remote copy is verified;
  - nothing is written when the copy fails or is altered;
  - the marker is written but the exit code is 1 when catch-up or retention fails;
  - retention and orphan detection ignore both dot-files.
- [x] `backend/tests/test_sauvegarde_quotidienne.py` -- one test per matrix row, with the rehearsal case end to end (fake job failing, then a new `boucle` call simulating a restart).
- [x] `docs/sauvegarde-postgresql.md`, `docs/bascule-postgresql.md`, `_bmad-output/implementation-artifacts/deferred-work.md` -- describe the markers; set P13 to "fixed on branch, lifted once merged"; mark the deferred P13 entry resolved.

**Acceptance Criteria:**
- Given the full suite on SQLite and on PostgreSQL 17, when it runs, then 0 tests fail.
- Given the diff and the test logs, when searched, then no secret appears.

## Verification

**Commands:**
- From `backend/`, run `python -m pytest -q -rs`, then the same with `TEST_POSTGRES_URL=postgresql+psycopg://postgres:test@127.0.0.1:55432/postgres`. Expected: 0 failed, and the new tests ran (not skipped).

## Suggested Review Order

**Definition of "done": the job's marker**

- Entry point: marker step right after the verified remote copy, before catch-up and retention.
  [`sauvegarder_postgresql.py:869`](../../backend/app/jobs/sauvegarder_postgresql.py#L869)

- Marker content and atomic 0600 write (temporary file, then rename).
  [`sauvegarder_postgresql.py:698`](../../backend/app/jobs/sauvegarder_postgresql.py#L698)

- Leftover temporary marker files cleaned at the start of each pass.
  [`sauvegarder_postgresql.py:506`](../../backend/app/jobs/sauvegarder_postgresql.py#L506)

**Loop decisions**

- Marker read: strict shape, name must match the instant; future or invalid gives None.
  [`sauvegarde_quotidienne.py:161`](../../backend/app/jobs/sauvegarde_quotidienne.py#L161)

- Success only when this job wrote the marker (handles jobs crossing midnight).
  [`sauvegarde_quotidienne.py:252`](../../backend/app/jobs/sauvegarde_quotidienne.py#L252)

- Persisted failure: future instant ignored, previous day dropped.
  [`sauvegarde_quotidienne.py:203`](../../backend/app/jobs/sauvegarde_quotidienne.py#L203)

- Loop: marker re-read each turn, failure marker written and cleared.
  [`sauvegarde_quotidienne.py:290`](../../backend/app/jobs/sauvegarde_quotidienne.py#L290)

**Tests and docs**

- Rehearsal scenario end to end: remote failure, restart, retry.
  [`test_sauvegarde_quotidienne.py:293`](../../backend/tests/test_sauvegarde_quotidienne.py#L293)

- Scheduling and markers explained for operators.
  [`sauvegarde-postgresql.md:120`](../../docs/sauvegarde-postgresql.md#L120)

- P13 status in the cutover dossier.
  [`bascule-postgresql.md:27`](../../docs/bascule-postgresql.md#L27)
