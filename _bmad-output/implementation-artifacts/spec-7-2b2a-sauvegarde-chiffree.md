---
title: 'Story 7.2-B2a — Encrypted PostgreSQL backups, off-host copies, retention and a verified restore'
type: 'feature'
created: '2026-12-27'
status: 'done'
baseline_commit: 'c13fe393bf4b5f7b89683eec5b05744895a7ac3c'
review_loop_iteration: 0
context:
  - '{project-root}/_bmad-output/implementation-artifacts/epic-7-context.md'
  - '{project-root}/docs/postgresql-dev.md'
  - '{project-root}/_bmad-output/implementation-artifacts/spec-7-2b3-migration-donnees.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Nothing backs up PostgreSQL yet. Without backups that are encrypted, kept off the host and proven by restoring them, the production cutover (7.2-B4) is unsafe.

**Approach:** Owner decisions, 2026-12-27.
- A backup job runs in a dedicated image and connects as a read-only `sauvegarde_user`.
- It produces a `pg_dump -Fc` file, compressed and encrypted with `age` to a public key, plus a manifest.
- It uploads both to S3-compatible object storage with rclone.
- It applies retention: 7 daily, 4 weekly (Sunday) and 6 monthly (1st of the month), locally and remotely.
- A restore tool, run off the VPS with the offline private key, restores into an isolated instance and checks structure, rights, RLS, the seal and the data.

## Boundaries & Constraints

**Always:**
- **Backup account:**
  - `scripts/provisionner_postgresql.py` adds the LOGIN user `sauvegarde_user` with key `DATABASE_URL_SAUVEGARDE`. It is a member of `pg_read_all_data`, with `BYPASSRLS` and `CONNECTION LIMIT 2`, and is NOSUPERUSER, NOCREATEDB and NOCREATEROLE. It holds no other role and owns nothing.
  - Why BYPASSRLS: under FORCE RLS, `pg_dump` must either see every row or fail. A dump filtered by policies would be silently incomplete.
  - `verifier_compte_service` keeps refusing BYPASSRLS, so this account can never run a service.
- **Image `backend/Dockerfile.sauvegarde`:** based on `python:3.12-slim`, with the app code, `postgresql-client-17` from PGDG, `age` and `rclone`, each at a pinned version.
- **Job `python -m app.jobs.sauvegarder_postgresql`:**
  - **Steps:**
    1. Open a REPEATABLE READ transaction and export its snapshot.
    2. Count rows per table and read `alembic_version`.
    3. Run `pg_dump -Fc -Z zstd:6 --snapshot=…` piped into `age -r <public key>`.
    4. Write `prediction_<UTC timestamp>.dump.age` and a manifest `.json`: UTC time, size, SHA-256 of the encrypted file, server version, revision, counts per table, recipient key fingerprint.
  - **Key and credentials:** the public key comes from `SAUVEGARDE_CLE_PUBLIQUE_FICHIER`. rclone credentials come only from environment variables loaded from a git-ignored file.
  - **Writing files:** first to `.partiel`, then renamed; mode 0600.
  - **Check without the private key:** the age header, a size above zero, and the SHA-256 recomputed after upload (`rclone check` or download of the hash).
  - **Retention:** applied only after a new backup has passed that check, and never removes the most recent verified backup.
  - **Exit code:** non-zero on any failure, which leaves the earlier backups untouched.
- **Retention selection** is a pure function, `a_conserver(liste, aujourd_hui)`, which keeps:
  - the 7 newest days;
  - the newest backup of each of the 4 latest ISO weeks, Sundays first;
  - the newest backup of each of the 6 latest months, the 1st first.

  `--simulation` prints what would be deleted and deletes nothing.
- **Logs:** step, duration, size and hash. Never a URL with a password, a key, or rclone credentials.
- **Restore `python -m app.jobs.restaurer_postgresql`**, run off the VPS:
  - **Arguments:** `--fichier` (local or `remote:` path), `--cle-privee <path>` (offline key, read and never copied) and `--cible` (superuser URL of an isolated instance).
  - **Refusals:** it refuses when the target database name already exists, or when the host is not `127.0.0.1` or `localhost` unless `--hote-isole-confirme` is given.
  - **Steps:**
    1. Verify the SHA-256 against the manifest, decrypt and run `pg_restore --list`.
    2. Create the roles with `creer_roles`, without users or passwords, and create the database `OWNER role_proprietaire`.
    3. Run `pg_restore`.
  - **Checks:**
    - counts equal the manifest;
    - the revision equals the manifest;
    - structure, sequences and validated FKs, using the 7.2-B3 check functions;
    - every object owned by `role_proprietaire`;
    - grants per role equal the 7.2-A/B1 matrix;
    - RLS enabled and FORCE on the three tables, with the expected policies;
    - the seal trigger present and active, and a test INSERT of a horse row into an old run refused;
    - business aggregates (7.2-B3).
  - **Optional comparison:** `--comparer <url>` also compares per-row digests with a source database.
  - **Report:** it measures the RTO (time from download to the last check) and writes a report.
- **Representative proof:** run on the database produced by 7.2-B3 from the representative copy, on `pg-test-p4`: backup, upload to an isolated local MinIO, restore into a disposable `postgres:17` container, all checks OK. The measured size, durations and RTO go into the doc.

**Ask First:** Choosing the object-storage provider, retention values, a weaker cipher or no encryption, any compose change (that is B2b).

**Never:**
- The private key on the VPS, in Git, in compose files, in images or in logs.
- Print or commit a secret.
- Back up or delete anything in production, or touch the VPS.
- Delete or modify SQLite backups.
- Give `sauvegarde_user` write rights or ownership.
- Restore over an existing database.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Backup OK | database at head, valid public key, MinIO reachable | `.dump.age` + manifest local and remote, hashes equal | exit 0 |
| Dump fails | wrong password or server down | no new file, previous backups untouched, no retention run | exit 1, reason logged without secret |
| Upload fails | MinIO unreachable | local copy kept, remote retention skipped | exit 1 |
| Partial file | killed during dump | `.partiel` never counted as a backup | cleaned at next run |
| Retention | 40 daily files spanning 7 months | 7 daily + 4 weekly + 6 monthly kept, matching `a_conserver` | `--simulation` deletes nothing |
| Wrong key | restore with another private key | refused before `pg_restore` | exit 1 |
| Corrupted file | one byte changed | hash mismatch, refused | exit 1 |
| Existing target | database name already exists | nothing changed | exit 2 |
| Restore OK | valid backup, isolated instance | every check passes, RTO reported | exit 0 |
| Seal after restore | test INSERT of a horse row into a restored run | refused (23514) | N/A |
| Account guard | service started with `sauvegarde_user` | refused (BYPASSRLS) | N/A |

</frozen-after-approval>

## Code Map

- `backend/scripts/provisionner_postgresql.py` -- users table, SCRAM verifiers, ignored 0600 env file. Add `sauvegarde_user` and `pg_read_all_data` there.
- `backend/app/data/comptes_postgresql.py:47-60,156` -- user names, URL keys, `raison_refus` (BYPASSRLS refusal; add a test with the backup user).
- `backend/app/jobs/migrer_vers_postgresql.py` (7.2-B3) -- reuse its structure checks, sequence checks, business aggregates and row digests; extract shared functions only if needed.
- `backend/alembic/versions/0002_schemas_roles_droits.py`, `0003`, `0005` -- the expected grants, policies, seal and FORCE RLS that the restore checks.
- `backend/tests/conftest.py`, `backend/tests/test_postgresql_comptes.py` -- real LOGIN fixtures.
- `backend/Dockerfile` -- the base and layout to mirror.
- `.gitignore:15-17` -- `.env.*` is ignored: rclone and backup env files go there.
- `scripts/demarrer_api.py` -- SQLite backups (`.bak`, 3 kept). Not touched.
- Schema head is now `0007_quarantaine_historique` (7.2-B3 added `0006_incident_elargi`, the dates fix added `0007` and the table `courses.performances_historiques_quarantaine`, whose rights matrix and absent UPDATE/DELETE must be among the restore checks). The 7.2-B3 tool copies 8 tables with 50 checks.
- Environment (this PC, Windows, Git Bash):
  - Python with all dependencies: `/c/Users/lazyd/prediction-hyppique/backend/.venv/Scripts/python.exe` (the system Python has no psycopg). Docker Desktop is available; pulling public images (postgres:17, minio, debian/python bases) is allowed.
  - PostgreSQL 17 test server: container `pg-test-p4`, 127.0.0.1:55432, superuser `postgres`/`test`. Never two PostgreSQL test runs at once. Drop any database or role created by hand afterwards: leftover CONNECT grants break `DROP ROLE` in `tests/test_postgresql_comptes.py`. Remove disposable containers and MinIO afterwards.
  - Test secrets (age key pair, MinIO credentials, rclone config, provisioning env file) are generated only under the scratchpad `C:/Users/lazyd/AppData/Local/Temp/claude/5122a5707275151e/00e6d475-bbb6-4d63-8c21-b6f81389c72a/scratchpad/sauvegarde-b2a/`, never in the repository, never printed. An existing provisioning file with passwords is at `…/scratchpad/secrets-b3/.env.postgresql`: never display it.
  - Representative data for the proof: `…/scratchpad/dates-paris-v3/hippique.db` (production copy, at head, dates corrected; 1.9 GB). Load it into a fresh provisioned database on `pg-test-p4` with the 7.2-B3 tool, back it up, then restore into a disposable postgres:17 container. Never modify `…/scratchpad/consolidee/hippique.db`.
  - Never touch the VPS, the production volume, or the PC Docker stack `prediction-hyppique-*`. No commit, no push.

## Tasks & Acceptance

**Execution:**
- [x] `backend/scripts/provisionner_postgresql.py`, `backend/app/data/comptes_postgresql.py` -- the backup user and its URL key.
- [x] `backend/Dockerfile.sauvegarde` (new) -- pinned client 17, age and rclone.
- [x] `backend/app/jobs/sauvegarder_postgresql.py` (new) -- snapshot counts, dump, encryption, manifest, upload, check, retention.
- [x] `backend/app/jobs/restaurer_postgresql.py` (new) -- verified restore, checks, RTO report.
- [x] `backend/tests/test_sauvegarde_retention.py` (new) -- `a_conserver`, including edge cases: year change, gaps, 53-week years.
- [x] `backend/tests/test_sauvegarde_postgresql.py` (new) -- every I/O matrix row. Tests needing `pg_dump`, `age` or MinIO are skipped with a reason when the binaries are absent, and run inside the built image during Verification.
- [x] `docs/sauvegarde-postgresql.md` (new) -- key generation offline (`age-keygen`), storage of the private key (two offline copies, password manager, recovery), RPO 24 h, measured RTO, retention, restore procedure, off-host setup, risks.
- [x] `.env.example`, `docs/postgresql-dev.md`, `deferred-work.md` -- variable names only; link the doc; B2a done.

**Acceptance Criteria:**
- Given the full suite on SQLite and PostgreSQL 17, then 0 failed, and `alembic check` is clean.
- Given the backup image, when built and the integration tests run inside it against `pg-test-p4` and a local MinIO, then 0 failed and 0 skipped for the binaries.
- Given the representative proof, then the restore passes every check and the doc records size, durations and RTO.
- Given `git grep` and the logs of the proof run, then no key, password or rclone secret appears.

## Design Notes

- **Why a snapshot:** the counts in the manifest and the dump describe the same instant. The restore can then prove completeness without the source database.
- **Why the VPS check is partial:** without the private key the VPS can only prove that the file was written and transferred intact. Only a restore proves it is valid, so the doc requires a monthly restore off the host.
- **RPO and RTO:** the RPO is 24 h, one daily dump; moving it lower would need WAL archiving, out of scope. The RTO is measured on the proof run; the target is under 1 h for the current volume.

## Verification

**Commands:**
- `python -m pytest -q -rs` (from `backend/`), then with `TEST_POSTGRES_URL=postgresql+psycopg://postgres:test@127.0.0.1:55432/postgres` -- expected: 0 failed.
- `docker build -f backend/Dockerfile.sauvegarde backend`, then the integration tests in that image -- expected: 0 failed, 0 skipped.
- Proof run: backup → MinIO → restore into a disposable container -- expected: exit 0, all checks OK.

## Suggested Review Order

**Backup pass**

- Entry point: lock, disk guard, snapshot, dump, upload, verify, catch-up, retention.
  [`sauvegarder_postgresql.py:762`](../../backend/app/jobs/sauvegarder_postgresql.py#L762)

- pg_dump piped into age under one snapshot; age errors reported first, timeouts.
  [`sauvegarder_postgresql.py:608`](../../backend/app/jobs/sauvegarder_postgresql.py#L608)

- Retention 7 daily, 4 weekly, 6 monthly as a pure function.
  [`sauvegarder_postgresql.py:157`](../../backend/app/jobs/sauvegarder_postgresql.py#L157)

- Remote retention runs only after a verified upload; orphan halves cleaned.
  [`sauvegarder_postgresql.py:743`](../../backend/app/jobs/sauvegarder_postgresql.py#L743)

- Missed remote copies re-sent after a local hash check.
  [`sauvegarder_postgresql.py:712`](../../backend/app/jobs/sauvegarder_postgresql.py#L712)

- Each subprocess gets only its own variables: no secret crosses tools.
  [`sauvegarder_postgresql.py:273`](../../backend/app/jobs/sauvegarder_postgresql.py#L273)

**Restore and proof**

- Entry point: refusals, key check, decrypt, pg_restore, checks, report, RTO.
  [`restaurer_postgresql.py:659`](../../backend/app/jobs/restaurer_postgresql.py#L659)

- Isolated instance only: refuses app users or other databases (tunnel to prod).
  [`restaurer_postgresql.py:157`](../../backend/app/jobs/restaurer_postgresql.py#L157)

- Manifest format, types, revision = head; key matches before decrypting.
  [`restaurer_postgresql.py:276`](../../backend/app/jobs/restaurer_postgresql.py#L276)

- Exact rights matrix, quarantine without UPDATE/DELETE, default privileges.
  [`restaurer_postgresql.py:478`](../../backend/app/jobs/restaurer_postgresql.py#L478)

- Seal proven by its own error, not any check violation.
  [`restaurer_postgresql.py:583`](../../backend/app/jobs/restaurer_postgresql.py#L583)

**Backup account**

- BYPASSRLS read-only user, 2 connections, refused as a service account.
  [`comptes_postgresql.py:67`](../../backend/app/data/comptes_postgresql.py#L67)

- Provisioned with pg_read_all_data only, password in the ignored env file.
  [`provisionner_postgresql.py:70`](../../backend/scripts/provisionner_postgresql.py#L70)

**Image, tests, docs**

- Pinned trixie base, verified PGDG key, archive repo for the pinned client.
  [`Dockerfile.sauvegarde:18`](../../backend/Dockerfile.sauvegarde#L18)

- Every I/O row plus negative checks, run inside the image.
  [`test_sauvegarde_postgresql.py:1`](../../backend/tests/test_sauvegarde_postgresql.py#L1)

- Keys, RPO/RTO, retention modes, restore procedure, measured proof.
  [`sauvegarde-postgresql.md:1`](../../docs/sauvegarde-postgresql.md#L1)
