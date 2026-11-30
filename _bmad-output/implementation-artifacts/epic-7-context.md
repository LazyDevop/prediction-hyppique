# Epic 7 Context: Fondations de sécurité de la plateforme

<!-- Compiled from planning artifacts. Edit freely. Regenerate with compile-epic-context if planning docs change. -->

## Goal

Make the server safe to carry accounts and payments before any of them exist. The deployed API is closed to everyone but the owner. Every schema change goes through Alembic. PostgreSQL replaces SQLite, with separate schemas and one database role per writer. Traffic is HTTPS only behind a TLS proxy, with restricted origins and rate limits. No provider secret ships in the APK or the web bundle. The web companion and the Android app become publishable, the API exposes the terms version in force, and one audit-log writer is ready for the account stories. This epic comes first: Epics 5 and 6 resume after story 7.1, and Epics 8 to 11 build on it.

## Stories

- Story 7.1: Server schema updates without data loss (Alembic)
- Story 7.2: Move from SQLite to PostgreSQL
- Story 7.3: HTTPS and allowed origins
- Story 7.4: Rate limiting
- Story 7.5: No secrets in the binaries
- Story 7.6: Web companion in production
- Story 7.7: Play Store release
- Story 7.8: Close the deployed API until accounts exist
- Story 7.9: Expose the terms version in force (`CGU_VERSION`)
- Story 7.10: Audit-log writer

## Requirements & Constraints

- **Encrypted transport.** HTTPS everywhere, CORS limited to the origins that need it, and rate limits per account, per number and per IP.
- **Data minimisation.** No card number, PIN or OTP is stored in clear on the server. Accounts and payments are kept apart from race data. Backups are encrypted.
- **No secrets in binaries.** No vision, payment-aggregator or SMS-provider key goes into the APK or the web bundle. A public key is allowed, a private key never is.
- **Server-side entitlements, first step.** Until per-route account and tier checks exist, the deployed API must not serve today's forecasts or accept anonymous writes.
- **Personal data and legal texts.** The terms of use, terms of sale and privacy policy are versioned and dated, published at stable HTTPS URLs, and may be provisional until the legal review.
- **No data loss.** Row counts must be identical before and after each migration. A failed migration stops start-up and leaves the backup copy in place.
- **Blocked by owner tasks (code can ship without them):** checking the production VPS (SSE2-only CPU), buying the domain and setting up DNS and certificates, choosing the off-host backup destination, the Google Play developer account, and the legal review. A story can close as "done except production" and record the gap in sprint tracking.

## Technical Decisions

- **Alembic only.** Schema changes go through Alembic, which `alembic.ini`, `alembic/` and `scripts/` must be inside the backend Docker context to do. The baseline equals the schema `Repository._migrate()` produces at that commit; it is stamped once after `_migrate()` runs one last time. Only the `api` start-up step migrates, and from story 7.2 it alone uses `role_migration`. Before each upgrade it backs up the database (SQLite copy, later `pg_dump`) and keeps the 3 latest copies. Other services and jobs check that the database is at `head`, and refuse and retry if it is not. `repository.py` no longer calls `create_all` or `_migrate` on a real database. A test asserts that autogenerate finds no difference between the models and `head`.
- **PostgreSQL.** The database has three schemas:
  - `courses`: race data, published forecasts, odds and Multi.
  - `comptes`: accounts, devices, sessions, entitlements, offers, staff, `limite_debit` and `quota_photo`.
  - `audit`: `journal_audit`.

  Models declare their schema. Alembic runs with `include_schemas=True`. On SQLite, `schema_translate_map` maps all three schemas to `None`, so one test suite runs on both databases. The one-off job `migrer_vers_postgresql` checks row counts per table and keeps the SQLite file read-only until the owner validates. Every instant column is `timestamptz`, and naive-time defaults are fixed.
- **One role per writer, with grants and RLS.**
  - `role_ingestion` (services `ingestion`, `rebuild`): ingestion tables only.
  - `role_cotes`: INSERT on `cotes_instantanees` only.
  - `role_pronostics`: INSERT on `prediction_runs` and `prediction_chevaux`, with row-level security limiting it to `variante='ml'`.
  - `role_api`: `courses` reads plus the ingestion writes needed for import, backfill and Multi refresh. It may insert `variante='app'` forecasts only, through RLS. It has table-by-table grants on `comptes`, where `droit` is SELECT and INSERT only and `offre` is read-only. On `audit` it has EXECUTE on `audit.inscrire()` and nothing else.
  - `role_backoffice`: SELECT on `courses` for now.
  - `role_migration`: DDL.

  No application role has UPDATE or DELETE on forecasts, snapshots or the audit log. Grant tests run against a real PostgreSQL and are skipped on SQLite with an explicit message.
- **Backups.** A daily `pg_dump`, encrypted with `age` using the public key on the host; the private key stays offline. Copies are stored outside the `postgres` container. A test restore is documented.
- **Edge.** Traefik v3 is the only service published on the internet. It gets a fixed IP on the Docker network, and uvicorn runs with `--forwarded-allow-ips` set to that IP only. Host routing:
  - `api.<domaine>` goes to `api`.
  - `app.<domaine>` serves the web build, and `app.<domaine>/api/*` goes to `api` on the same origin.
  - `admin.<domaine>` serves the back-office build, and `admin.<domaine>/api/*` goes to `backoffice`.

  Hostnames come from `DOMAINE_API`, `DOMAINE_WEB` and `DOMAINE_BACKOFFICE` and are never hardcoded. Development uses the same routes on `*.localhost`. HTTP redirects to HTTPS and HSTS is sent. `allow_origins` comes from `ORIGINES_AUTORISEES`, is never `*`, and may be empty in production.
- **Rate limiting.** The proxy applies coarse per-IP limits. In the application, one FastAPI dependency (`api/deps_limites.py`) handles the `ip`, `numero` and `compte` keys, with counters shared in `comptes.limite_debit`. Over the limit it returns 429 `trop_de_requetes` with `Retry-After`. OTP, payment initiation, photo extraction and Multi refresh get stricter limits. For OTP the per-number limit is the binding one and the per-IP limit stays generous because of carrier NAT (CGNAT). Anonymous (`visiteur`) callers get stricter per-IP limits. Thresholds are configuration, documented in `.env.example`.
- **Temporary access restriction (story 7.8).**
  - Layer 1: an owner IP allowlist on port 8000, set in the iptables `DOCKER-USER` chain (Docker bypasses ufw), by an idempotent script that survives reboots.
  - Layer 2: a middleware (`api/acces_restreint.py`) that requires `ACCES_RESTREINT_SECRET`, sent as HTTP Basic or Bearer and compared with `hmac.compare_digest`. It returns 401 without detail, exempts `/health`, and refuses to start in production without the secret.

  The mobile dev build receives the secret through `--dart-define`. The restriction is lifted only after stories 9.2 and 10.7, by a recorded decision. The payment webhook gets an IP-filtered exception at story 9.5.
- **Secret scan.** `scripts/verifier_secrets_binaires.py` scans the APK, the web bundle and `git ls-files` for `sk-ant-`, PEM private keys, provider key patterns and production `.env` values. It runs before every release.
- **Terms.** `CGU_VERSION`, its date and the three URLs are required configuration (`api` does not start without them). The public, typed route `GET /conditions` returns `{version, date, url_cgu, url_cgv, url_confidentialite, provisoire}`.
- **Audit writer.** The `audit.journal_audit` table is hash-chained. Its only write path is the `audit.inscrire(...)` SQL function: `SECURITY DEFINER`, owned by a non-login role, with a fixed `search_path` and a transaction advisory lock. On the Python side, `inscrire_audit(session, acteur, evenement, cible, detail)` in `data/audit.py` runs inside the caller's transaction. Event types come from one registry, `data/audit_evenements.py`, and an unknown type is refused. The detail never carries an OTP, token, password, TOTP secret or card number.
- **Stack pins.** `alembic==1.20.0`. The PostgreSQL major version, the driver (psycopg 3 or 2), the Traefik v3 version and `age` are verified on the VPS in story 7.1, then pinned in the architecture Stack section.

## UX & Interaction Patterns

- **Web companion.**
  - It uses the two-column layout of `mockups/web-compagnon.html` (race list and detail), with the same components as the mobile app.
  - A permanent notice reads « Web : connexion requise ; l'app Android fonctionne hors ligne ».
  - There is no local cache on the web (`kIsWeb`).
  - The API base URL is relative.
  - It has no web-only feature. Mobile-only features (camera, screen protection, PIN) are listed with the reason each is missing on the web.
- **Play Store listing.** No promise of winnings, a responsible-gaming reminder and a suitable age rating. The first release goes to internal or closed testing only.

## Cross-Story Dependencies

- **Order:**
  - Story 7.8 and the VPS check (the first task of 7.1) start immediately, in parallel.
  - The rest of 7.1 follows, then 7.2 to 7.7 in order.
  - Story 7.9 can start any time after 7.1.
  - Story 7.10 comes after 7.2.
- **Within the epic:** 7.2 needs 7.1 (baseline and start-up script). 7.3 needs the Traefik check from 7.1. 7.4 relies on the IP that uvicorn validates behind the proxy (7.3), and its table lives in `comptes` (7.2). 7.6 needs the 7.3 routing. 7.7 needs the 7.5 scan and exposes its terms version through 7.9.
- **Other epics:**
  - Epics 5 and 6 resume after 7.1.
  - Story 8.1 needs 7.2, 7.4, 7.9 and 7.10. The `SameSite=Strict` cookie of story 8.2 needs the same-origin routing from 7.3.
  - Story 9.0 decides Play Store payment rules for 7.7. Story 9.5 adds the webhook exception to 7.8.
  - Stories 9.2 and 10.7 allow 7.8 to be lifted.
  - Story 10.4 adds the head export and verification for the 7.10 log.
  - Story 11.1 needs 7.2. Story 11.2 decides the fate of `POST /pronostics` (the `app` variant, under RLS meanwhile).
