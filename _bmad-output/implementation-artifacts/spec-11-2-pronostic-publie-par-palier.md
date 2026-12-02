---
title: 'Story 11.2 — published forecast served with the race, per tier'
type: 'feature'
created: '2026-11-30'
status: 'done'
baseline_commit: '3810eb5a5a1b87f2ef651be221291b126387e1d0'
review_loop_iteration: 0
context:
  - '{project-root}/_bmad-output/implementation-artifacts/epic-11-context.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** The published forecast is only served by the interim route `GET /courses/{id}/pronostic-publie`, unfiltered: every caller gets H-10, nothing travels with the race, and no teaser tells a lower tier what it misses.

**Approach:** Owner decision (2026-11-30, "P"): deliver 11.2 now, before accounts. One FastAPI dependency resolves the caller's tier; until stories 8.1/9.2 it reads env `PALIER_PAR_DEFAUT` (default `expert`), and those stories only replace its body. The server builds `pronostic_publie` (+ optional `apercu`) per tier on `/partants`, on each race of `/courses`, and on the interim route. Owner decision G (2026-11-30): `POST /pronostics` is kept unchanged and moves to account + tier class, keyed by `compte`, with story 8.1.

## Boundaries & Constraints

**Always:** Horizons per tier: `visiteur` → `matin` only and only for a finalised race; `gratuit` → `matin`; `turfiste` → `matin,h60,h30,h15`; `expert` → all. Served object = newest allowed `publie` row (horizon order, then `cree_le`), never an array of horizons. A field the tier does not allow is absent from the raw JSON. `apercu` = `{chevaux_changes, horizon, palier_requis}` only, for the newest `publie` row the tier cannot see, when a served forecast exists, at least one horse changed and the tier is not `visiteur`; never a name, dossard or probability. No value, stake, odds, H-2 or `probabilite_fondamentale`. Timestamps UTC with offset. The tier rule lives in one place (`deps_droits.py`). Read-only.

**Ask First:** Changing `docker-compose.yml`; deploying; any schema change.

**Never:** Accounts, tokens, sessions, `fixtures/acces_paliers.json` (8.1/8.2/9.1–9.3). Changing `POST /pronostics`. App display of the new payload (11.3).

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Expert | matin, h30, h10 published | `pronostic_publie.horizon = h10`, no `apercu` | N/A |
| Turfiste | same | `h30` served; `apercu {horizon: h10, palier_requis: expert, chevaux_changes: n}`; no H-10 field in raw JSON | N/A |
| Gratuit | same | `matin` served; `apercu` of h10 | N/A |
| Missing snapshot | Turfiste, matin + h60 only (h30/h15 missed) | `h60` with its `publie_le` | N/A |
| No forecast | no `publie` row, or only `indisponible` | `pronostic_publie` and `apercu` null | N/A |
| Gratuit, no matin | only h60 | no forecast, no `apercu` | N/A |
| Visiteur | race not finalised / finalised | nothing / `matin` | N/A |
| Bad env value | `PALIER_PAR_DEFAUT=foo` | API refuses to start, message names the variable | N/A |
| Interim route, Turfiste | h10 exists | serves h30 (404 if nothing allowed) | N/A |

</frozen-after-approval>

## Code Map

- `backend/app/api/routes_courses.py:47` -- `/partants` returns a bare list → becomes `{partants, pronostic_publie, apercu}`; `/courses` :19 (`CourseOut` gains the two optional fields); interim route :94.
- `backend/app/schemas/course.py:79-105` -- `ChevalPronosticOut`/`PronosticPublieOut` (interim shape, keep); add `PronosticPublieCourseOut` (horizon, modele_version, donnees_le, en_evaluation, publie_le, degrade, chevaux[num_pmu, probabilite, rang]) and `ApercuOut`.
- `backend/app/data/repository.py:346` -- `dernier_pronostic_publie(course_id)`: add `horizons` filter and return `modele_version`, `donnees_le`, `en_evaluation`; add a batched read for a list of course ids (`/courses`). `ORDRE_HORIZONS` :26. `list_courses_for_date` :490.
- `backend/app/api/acces_restreint.py:117` -- pattern for a startup refusal naming the variable, never the value.
- `backend/app/main.py:25-46` -- startup wiring, routers.
- `mobile/lib/data/remote/api_client.dart:101` -- `getPartants` parses a list → read `partants` from the envelope. Only caller: `course_repository.dart:92`.
- `backend/tests/test_main.py:97` -- reads `/partants` as a list.
- `_bmad-output/planning-artifacts/architecture/.../ARCHITECTURE-SPINE.md:469` -- Deferred line on `POST /pronostics`.

## Tasks & Acceptance

**Execution:**
- [x] `backend/app/api/deps_droits.py` (new) -- tier constants, `HORIZONS_PAR_PALIER`, `palier_requis(horizon)`, dependency `palier_appelant()` from `PALIER_PAR_DEFAUT`, startup validation; `construire_pronostic(course, palier, repo)` → (pronostic, apercu).
- [x] `backend/app/data/repository.py` -- horizon filter, new fields, batched read by course ids.
- [x] `backend/app/schemas/course.py` -- new schemas; `PartantsOut`; `CourseOut` optional fields.
- [x] `backend/app/api/routes_courses.py` + `main.py` -- three routes take the dependency; startup validation called.
- [x] `mobile/lib/data/remote/api_client.dart` -- envelope parsing; test via fake transport.
- [x] `backend/tests/test_pronostic_par_palier.py` -- one test per matrix row on raw JSON; OpenAPI walk: no `probabilite_fondamentale`, no H-2/snapshot field (`cible_minutes`, `pris_le`, …) outside `pronostic_publie`/`apercu`; adapt `test_main.py`, `test_routes_pronostic_publie.py`.
- [x] `deferred-work.md` + spine :469 -- decision G recorded; `PALIER_PAR_DEFAUT` to be replaced by 8.1/9.2, matrix moved to `acces_paliers.json` in 9.2.

**Acceptance Criteria:**
- Given no `PALIER_PAR_DEFAUT`, when any route is called, then behaviour is Expert (today's production unchanged except the envelope).
- Given `GET /courses?date=` with 50 races, then forecasts are read in a constant number of queries, not one per race.


### Review Findings

Code review of commits d73e959 and 152ecc2, 2026-12-02. Every matrix row has a raw-JSON test; both ACs hold.

- [x] [Review][Decision] Resolved 2026-12-02 (owner, B1): accepted — no published app, only the owner's devices; release rule: update the app before or with the backend. `/courses/{id}/partants` changes shape (list → `{partants, pronostic_publie, apercu}`): an app build installed before this change casts the body to a list and breaks on every runners screen once the backend is deployed. Only the new client accepts both shapes; no deployment order is written down. [backend/app/api/routes_courses.py:57]
- [x] [Review][Decision] Resolved 2026-12-02 (owner, C1): symmetric count kept, no teaser when 0 horses changed, frozen text and Design Notes amended. Teaser count and rules differ from the frozen text — `chevaux_changes` counts over both runs (a served horse missing from the hidden run counts), the Design Notes count horses of the hidden run only; a teaser is sent even with `chevaux_changes == 0`; no teaser for visitors (owner decision 2026-12-01) is not in the frozen "Always" text. [backend/app/api/deps_droits.py:126-147]
- [x] [Review][Patch] Mobile turns an unexpected `/partants` body (not a list or map, `partants` missing or not a list) into "no runners", or a TypeError on a non-list `partants`; raise a `FormatException` instead [mobile/lib/data/remote/api_client.dart]
- [x] [Review][Patch] Tier in force is never logged at startup (default `expert` when `PALIER_PAR_DEFAUT` is unset) [backend/app/api/deps_droits.py]
- [x] [Review][Patch] Test helper `cles` is defined but never used; use it to assert no internal field appears in raw responses [backend/tests/test_pronostic_par_palier.py:113]
- [x] [Review][Patch] `postman_collection.json` still shows `/partants` as a bare list [backend/postman_collection.json]
- [x] [Review][Defer] `routes_pronostics`, `routes_dashboard` and `routes_analyse` are not filtered by tier; they sit behind the 7.8 secret today — audit them with accounts and tiers (8.1/9.2) [backend/app/main.py] — deferred, pre-existing

## Spec Change Log

- Review 2 (2026-12-02, owner decisions B1, C1): frozen "Always" text and Design Notes amended — teaser only when at least one horse changed and never for `visiteur`; `chevaux_changes` counted over both forecasts. `/partants` envelope accepted; release order: app before or with the backend.

- Owner decision (2026-12-01, after delivery): no `apercu` for tier `visiteur` (it only sees finished races, where a teaser is pointless). Applied as a patch in `deps_droits.construire_depuis_runs`, test `test_visiteur_course_finalisee_matin`.

## Design Notes

`chevaux_changes` = number of horses, over both forecasts, whose rank differs between the served and the hidden one (a horse present in only one of them counts as changed); no `apercu` when it is 0. `publie_le` and `degrade` are added beyond AD-14's payload so 11.3 can write « Pronostic de 14 h 35 · H-30 ». `nom` is dropped from the new object: `/partants` carries names.

## Verification

**Commands:**
- `cd backend && .venv/Scripts/python.exe -m pytest -q` -- expected: all pass (catboost tests skip locally)
- `cd mobile && flutter analyze && flutter test` -- expected: no issues, all pass

## Suggested Review Order

**Tier rule (single place)**

- Entry point: horizons per tier; every route goes through this table.
  [`deps_droits.py:39`](../../backend/app/api/deps_droits.py#L39)

- Served forecast and teaser built from published runs; symmetric rank-change count.
  [`deps_droits.py:105`](../../backend/app/api/deps_droits.py#L105)

- Tier read once at startup; unknown value refuses to start, naming only the variable.
  [`deps_droits.py:79`](../../backend/app/api/deps_droits.py#L79)

- Visitor sees `matin` only on a finalised race.
  [`deps_droits.py:93`](../../backend/app/api/deps_droits.py#L93)

**Serving with the race**

- `/partants` becomes `{partants, pronostic_publie, apercu}`.
  [`routes_courses.py:57`](../../backend/app/api/routes_courses.py#L57)

- `/courses`: one batched forecast read for the whole date.
  [`routes_courses.py:20`](../../backend/app/api/routes_courses.py#L20)

- Interim route now tier-filtered; 404 when nothing is allowed.
  [`routes_courses.py:106`](../../backend/app/api/routes_courses.py#L106)

- Payload contract: no name, UTC timestamps, teaser with counts only.
  [`course.py:23`](../../backend/app/schemas/course.py#L23)

**Reading**

- Published runs of many races in a constant number of queries.
  [`repository.py:346`](../../backend/app/data/repository.py#L346)

- Shared recency key: horizon order, then `cree_le`, then id.
  [`repository.py:396`](../../backend/app/data/repository.py#L396)

**App and startup**

- App reads the envelope or the old bare list during rollout.
  [`api_client.dart:106`](../../mobile/lib/data/remote/api_client.dart#L106)

- Startup check wired before the app is built.
  [`main.py:22`](../../backend/app/main.py#L22)

**Tests**

- Matrix rows on raw JSON, teaser counts, degraded and null `donnees_le`.
  [`test_pronostic_par_palier.py:130`](../../backend/tests/test_pronostic_par_palier.py#L130)

- Constant query count for 50 races.
  [`test_pronostic_par_palier.py:414`](../../backend/tests/test_pronostic_par_palier.py#L414)

- OpenAPI walk: no internal or H-2 field.
  [`test_pronostic_par_palier.py:430`](../../backend/tests/test_pronostic_par_palier.py#L430)
