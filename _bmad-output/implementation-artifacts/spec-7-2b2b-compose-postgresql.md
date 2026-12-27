---
title: 'Story 7.2-B2b — Compose ready for PostgreSQL: postgres service, one database user per service, clean stop, limits, health and daily backups'
type: 'feature'
created: '2026-12-27'
status: 'done'
baseline_commit: '66ed41680c1e0a3bfabfe4aa4b6ad6e44edba0a4'
review_loop_iteration: 0
context:
  - '{project-root}/_bmad-output/implementation-artifacts/epic-7-context.md'
  - '{project-root}/docs/bascule-postgresql.md'
  - '{project-root}/docs/postgresql-dev.md'
  - '{project-root}/docs/sauvegarde-postgresql.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** The 7.2-B4 cutover cannot happen: the compose file only knows SQLite. It has no `postgres` service, one shared `DATABASE_URL`, and no memory limits or health checks. The background loops ignore SIGTERM and are killed with code 137 after 30 s. Nothing schedules the B2a backup. The Phase 10 rehearsal (docs/bascule-postgresql.md, P2, P3, P10) validated a prototype of all this.

**Approach:**
- `docker-compose.yml` stays the SQLite deployment and gains only harmless hardening.
- A new `docker-compose.postgresql.yml` overlay adds:
  - PostgreSQL 17, with no published port;
  - one env file per service, each holding only that service's URL;
  - a daily backup service;
  - a tools profile.
- B4 switches mode by adding the overlay to `COMPOSE_FILE`. The cutover itself is not part of this story.

## Boundaries & Constraints

**Always:**
- **Base file (`docker-compose.yml`, SQLite mode):**
  - Behaviour is unchanged: same services, same `DATABASE_URL=sqlite:////app/data/hippique.db`, same volume.
  - Every app service gets `init: true`, `stop_grace_period: 20s` and `APP_ENV=production`.
  - Memory limits, measured in the rehearsal: api 512m, ingestion 384m, cotes 256m, pronostics 640m. `rebuild` stays unlimited.
  - api gets a healthcheck on `/health`.
  - The loops (ingestion, cotes, pronostics) get a heartbeat healthcheck.
- **Heartbeat:**
  - `app/jobs/battement.py` provides `battre()`, which writes the current time to `/tmp/battement` (path in `BATTEMENT_FICHIER`).
  - The healthcheck runs `python -m app.jobs.battement --age-max <s>`: exit 0 when the heartbeat is fresh, 1 otherwise.
  - Each loop beats once per pass, and never while waiting for the database to reach `head`.
  - `--age-max`: cotes 600, pronostics 1800, ingestion 3600. A failed check only marks the service unhealthy; it does not restart it.
- **Overlay `docker-compose.postgresql.yml`:**
  - **`postgres`:**
    - image `postgres:17.12@sha256:00bac32e99d4924150fa2a55aa5ae7ef0cea493b04f9484af55219ca20152a57`;
    - named volume `hippique_pgdata`;
    - **no `ports:`**;
    - settings: `shared_buffers=256MB`, `effective_cache_size=768MB`, `work_mem=8MB`, `maintenance_work_mem=128MB`, `max_connections=60`;
    - healthcheck `pg_isready`, `mem_limit: 768m`, `init`;
    - `env_file: secrets/postgresql/admin.env` (`POSTGRES_PASSWORD`, `POSTGRES_ADMIN_URL`).
  - **App services:**
    - `environment: !override` repeats only their non-secret variables, which removes the SQLite `DATABASE_URL`;
    - each reads `.env` plus its own required file: `secrets/postgresql/{api,ingestion,cotes,pronostics}.env`. `rebuild` reads `ingestion.env`.
    - Each file holds only that service's `DATABASE_URL`. `api.env` also holds `DATABASE_URL_MIGRATION`.
    - `depends_on`: api waits for postgres to be healthy; the loops wait for api to be healthy (api migrates first).
  - **`sauvegarde`:**
    - built from `backend/Dockerfile.sauvegarde`;
    - runs `python -m app.jobs.sauvegarde_quotidienne`;
    - env files `secrets/postgresql/sauvegarde.env` and `secrets/sauvegarde/rclone.env` (which also holds `SAUVEGARDE_DISTANT`);
    - `SAUVEGARDE_CLE_PUBLIQUE_FICHIER=/cles/sauvegarde.pub`, from `./secrets/sauvegarde/sauvegarde.pub`, mounted read-only;
    - named volume `hippique_sauvegardes` at `/sauvegardes`;
    - `mem_limit: 256m`, `init`.
  - **Profile `outils`:**
    - `outils`: backend image, `migration.env` and `hippique_data`, for the B3 copy and the dates fix;
    - `provisionnement`: `admin.env`, with `./secrets/postgresql` mounted at `/secrets`.
- **Daily backup loop `app/jobs/sauvegarde_quotidienne.py`:**
  - It runs the B2a job as a subprocess once per UTC day, at `SAUVEGARDE_HEURE` (default 2).
  - **Catch-up:** if the container starts after that hour and today's run has not succeeded (no local manifest dated today), it runs at once.
  - **Retry:** after a failure it retries every `SAUVEGARDE_REESSAI_S` (default 3600) until midnight UTC.
  - It beats the heartbeat; its healthcheck uses `--age-max 7200`.
  - Its decisions come from a pure function, `prochaine_action(maintenant, reussie_le, heure)`.
- **`scripts/provisionner_postgresql.py`:**
  - **`--sortie-services <dir>`:** also writes, atomically and in mode 0600, one file per consumer: `api.env`, `ingestion.env`, `cotes.env`, `pronostics.env`, `sauvegarde.env`, `migration.env`. Each holds only its key or keys; `--sortie` stays the reference file.
  - **Repository check:**
    - if a `.git` exists in a parent of the output path, the current `git check-ignore` rule applies;
    - otherwise the output is refused unless `--hors-depot` is given (case of a container on the VPS, which has no git).
- `.gitignore` gains `secrets/`.
- Everything is documented by variable names only.

**Ask First:** a third-party scheduler or host cron instead of the internal loop; publishing any PostgreSQL port; changing the measured limits or the 02 h UTC hour; any VPS action.

**Never:**
- Put a URL, password or key in a compose file, an image or Git.
- Give a service another service's URL.
- Mount the Docker socket.
- Change the VPS override (commit 7667310 stays out of this branch).
- Touch the VPS or production.
- Run the real compose on the PC under project name `prediction-hyppique`, or restart that stack.
- Perform the cutover.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| SQLite mode | base file only | config identical to today apart from the hardening; SQLite URL | N/A |
| PostgreSQL mode | base + overlay, secrets present | each service gets only its URL; postgres has no ports | N/A |
| Missing secret file | overlay, `api.env` absent | `docker compose config` fails | names the file |
| Stop | `docker compose stop` on the loops | all exit in < 10 s, no 137 | N/A |
| Stale heartbeat | loop blocked > age-max | container `unhealthy` | not restarted |
| Backup due | 02:10 UTC, no run today | job runs, then waits until tomorrow 02:00 | failure → retry in 1 h |
| Late restart | 15:00 UTC, no run today | runs at once (catch-up) | N/A |
| Already done | today's manifest present | waits until tomorrow | N/A |
| Provisioning in a container | no `.git`, no `--hors-depot` | refused, nothing written | exit 1 |

</frozen-after-approval>

## Code Map

- `docker-compose.yml` -- the SQLite deployment. `api` publishes `0.0.0.0:8000` (the VPS override narrows it to 127.0.0.1); `rebuild` runs by default (the VPS puts it in the `rebuild` profile).
- `git show 7667310:deploy/vps/docker-compose.override.yml` -- **read only, never integrate.**
  - Copied on the VPS as `docker-compose.override.yml`. It sets `image:` per service, logging, Traefik, `!override` on ports, and starts the stack with `--no-build`.
  - Compose there supports `!override`.
  - Using `-f` would stop the override from loading automatically, so the doc must use `COMPOSE_FILE=docker-compose.yml:docker-compose.override.yml:docker-compose.postgresql.yml` on the VPS.
- `backend/scripts/demarrer_api.py:156` -- PostgreSQL requires `DATABASE_URL_MIGRATION` (a different user, the same database) and runs the account guard.
- `backend/app/data/migration.py:252-290` -- `base_a_jour_sinon_signaler` and `attendre_base_a_jour`: the guard and the wait for `head` (no heartbeat while waiting).
- **Loops, where to add `battre()`:**
  - `backend/app/jobs/scheduler.py:80-107`: `while True`, sleeps `CHECK_INTERVAL_SECONDS=60`;
  - `backend/app/jobs/cotes_instantanees.py:164-186`: `boucle`, `attendre(POLL_SECONDS)`;
  - `backend/app/jobs/pronostics_ml.py:357-398`: same pattern.
- `backend/app/jobs/rebuild_file.sh` -- shell queue, no heartbeat; `exec sleep infinity` once done.
- `backend/scripts/provisionner_postgresql.py:185-210` -- the git check (`git check-ignore`, "git introuvable"); `main` at 340. `backend/tests/test_provisionnement.py` holds the existing tests.
- `backend/app/jobs/sauvegarder_postgresql.py` (B2a) -- exit codes 0/1, local manifests `prediction_<UTC>.json` in `SAUVEGARDE_DOSSIER`, its own lock and catch-up of missed uploads. `backend/Dockerfile.sauvegarde` -- UID 10001, `/sauvegardes` 0700. A new named volume inherits that ownership.
- `.env.example:31-62` -- variable names for PostgreSQL, backups and rclone.
- `.gitignore` -- `.env.*` is ignored; `secrets/` is not yet.
- Rehearsal prototype: scratchpad `…/scratchpad/repetition/compose.{base,pg,sqlite}.yml` and `phases.sh`. Measurements are in docs/bascule-postgresql.md §2.
- **Environment (PC):**
  - venv `/c/Users/lazyd/prediction-hyppique/backend/.venv/Scripts/python.exe`; Docker Compose v5.8.1;
  - `pg-test-p4` on 127.0.0.1:55432 (postgres/test): never two PostgreSQL test runs at once;
  - test secrets only under the scratchpad, never displayed;
  - real compose trials only with `-p b2b-essai`, the api port overridden to `127.0.0.1:18000`, then `down -v`.

## Tasks & Acceptance

**Execution:**
- [x] `docker-compose.yml` -- init, grace period, APP_ENV, limits, healthchecks -- clean stop and visible health on SQLite now.
- [x] `docker-compose.postgresql.yml` (new) -- postgres, per-service env files, `sauvegarde`, `outils` and `provisionnement` -- PostgreSQL mode.
- [x] `backend/app/jobs/battement.py` (new); `scheduler.py`, `cotes_instantanees.py`, `pronostics_ml.py` -- the heartbeat.
- [x] `backend/app/jobs/sauvegarde_quotidienne.py` (new) -- the daily loop and `prochaine_action`.
- [x] `backend/scripts/provisionner_postgresql.py` -- `--sortie-services` and `--hors-depot`.
- [x] `.gitignore`, `.env.example` -- `secrets/`, `COMPOSE_FILE`, file layout.
- [x] Tests (new): `test_battement.py`, `test_sauvegarde_quotidienne.py` (every scheduling row, fake clock and runner), `test_provisionnement.py` (new options and refusal), `test_compose.py`.
  - `test_compose.py` runs `docker compose config --format json` on both modes in a temporary copy with dummy secrets, and is skipped if Docker is absent.
  - It asserts: postgres has no ports; each service's `DATABASE_URL` is its own dummy; there is no SQLite URL in PostgreSQL mode; `init` and memory limits are set; there is no `docker.sock` mount.
- [x] `docs/postgresql-dev.md`, `docs/sauvegarde-postgresql.md`, `docs/bascule-postgresql.md`, `deferred-work.md`:
  - mode switch, secrets layout, provisioning in a container;
  - update P2, P3, P10 and the runbook commands;
  - deferred: autoheal, graceful finish of a pass on SIGTERM.

**Acceptance Criteria:**
- Given the full suite on SQLite and PostgreSQL 17, then 0 failed and `alembic check` is clean.
- Given a trial under `-p b2b-essai` in PostgreSQL mode, provisioned through the `provisionnement` service and migrated by api, then:
  - all services become healthy;
  - each connects with its own user;
  - `docker compose stop` takes under 10 s with no exit code 137;
  - with `SAUVEGARDE_HEURE` set to the current hour, one backup reaches a local rclone remote and restores 36/36;
  - `docker port` shows no 5432.
- Given `git grep` and the trial logs, then no secret appears.

## Design Notes

- **Why an internal loop:**
  - Ofelia needs the Docker socket, which is equivalent to root on the host.
  - Host cron is unversioned VPS configuration.
  - The loop is versioned and testable, and catches up after a restart.
- **Why 02 h UTC:** it falls after the evening races and before the 06 h UTC ingestion.
- **Why `!override` on `environment`:** `environment` wins over `env_file`, so the SQLite URL must disappear from the map; the non-secret values are repeated.
- **Why `init: true`:** a Python process at PID 1 without a handler ignores SIGTERM. With tini as PID 1, the default action ends it; the transactions keep the database consistent.

## Verification

**Commands:**
- `python -m pytest -q -rs` (from `backend/`), then with `TEST_POSTGRES_URL=postgresql+psycopg://postgres:test@127.0.0.1:55432/postgres` -- expected: 0 failed.
- `docker compose -f docker-compose.yml config -q` and `COMPOSE_FILE=docker-compose.yml:docker-compose.postgresql.yml docker compose config -q` (with dummy secrets) -- expected: both valid.
- The `b2b-essai` trial from the acceptance criteria -- expected: as stated, then `down -v`.

## Suggested Review Order

**Mode switch and isolation**

- Entry point: the overlay, selected by `COMPOSE_FILE`, never by `-f` (VPS override keeps loading).
  [`docker-compose.postgresql.yml:1`](../../docker-compose.postgresql.yml#L1)

- PostgreSQL pinned by digest, no `ports:`, tuned for 2 GB, TCP healthcheck.
  [`docker-compose.postgresql.yml:26`](../../docker-compose.postgresql.yml#L26)

- `!override` drops the SQLite URL; each service reads only its own secret file.
  [`docker-compose.postgresql.yml:65`](../../docker-compose.postgresql.yml#L65)

- Daily backup service: no Docker socket, public key read-only, own volume.
  [`docker-compose.postgresql.yml:130`](../../docker-compose.postgresql.yml#L130)

- Tools profile: B3 copy, dates fix and in-container provisioning.
  [`docker-compose.postgresql.yml:178`](../../docker-compose.postgresql.yml#L178)

**SQLite hardening (current deployment)**

- `init: true`, grace period, measured limits, `/health` check; same URL and volume.
  [`docker-compose.yml:14`](../../docker-compose.yml#L14)

**Heartbeat**

- Atomic write; age check rejects missing, non-finite or future values.
  [`battement.py:55`](../../backend/app/jobs/battement.py#L55)

- One beat per pass, always after the `head` wait.
  [`scheduler.py:85`](../../backend/app/jobs/scheduler.py#L85)

- Same in the odds and ML loops.
  [`cotes_instantanees.py:180`](../../backend/app/jobs/cotes_instantanees.py#L180)

**Daily backup scheduling**

- Pure decision function: wait, run, catch-up, hourly retry until midnight.
  [`sauvegarde_quotidienne.py:78`](../../backend/app/jobs/sauvegarde_quotidienne.py#L78)

- Loop: catch-up from the latest local manifest, future manifest ignored.
  [`sauvegarde_quotidienne.py:143`](../../backend/app/jobs/sauvegarde_quotidienne.py#L143)

- Stop path: SIGINT to the running job so its lock is released, then kill.
  [`sauvegarde_quotidienne.py:117`](../../backend/app/jobs/sauvegarde_quotidienne.py#L117)

**Provisioning**

- One file per consumer with only its keys.
  [`provisionner_postgresql.py:99`](../../backend/scripts/provisionner_postgresql.py#L99)

- Repository check: git rule inside a repo, `--hors-depot` required outside.
  [`provisionner_postgresql.py:223`](../../backend/scripts/provisionner_postgresql.py#L223)

**Docs**

- Mode switch, secrets layout, bootstrap without overwriting real files.
  [`postgresql-dev.md:283`](../../docs/postgresql-dev.md#L283)

- Rollback back to SQLite: stop `sauvegarde`, edit `COMPOSE_FILE` in `.env`.
  [`bascule-postgresql.md:254`](../../docs/bascule-postgresql.md#L254)

- Backup scheduling and its variables.
  [`sauvegarde-postgresql.md:120`](../../docs/sauvegarde-postgresql.md#L120)

**Tests and config**

- Compose checks without Docker: postgres never published, image pinned, no socket.
  [`test_compose.py:238`](../../backend/tests/test_compose.py#L238)

- Both modes share the same non-secret environment.
  [`test_compose.py:207`](../../backend/tests/test_compose.py#L207)

- Secrets directory ignored at the repository root.
  [`.gitignore:22`](../../.gitignore#L22)
