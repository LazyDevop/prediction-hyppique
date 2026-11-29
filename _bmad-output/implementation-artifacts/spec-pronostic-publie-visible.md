---
title: 'Published forecast visible in the app (interim slice of 11.2/11.3)'
type: 'feature'
created: '2026-11-29'
status: 'done'
baseline_commit: '127f430f779a9d82e37a98da9d66299029e0d4bc'
review_loop_iteration: 0
context:
  - '{project-root}/_bmad-output/implementation-artifacts/epic-11-context.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** The `pronostics` service already publishes an ML forecast per race at matin, H-60, H-30, H-15 and H-10 (`prediction_runs` variante `ml` + `prediction_chevaux`), but no route serves it and the app never shows it: the Gratuit results screen says « Pronostic du matin indisponible ».

**Approach:** Owner-approved interim slice (2026-11-29, "Voir vite"): a read-only route returns the most recent published forecast of a race, behind the current 7.8 restriction and without tier filtering; the app shows it with its horizon and publication time, in the Gratuit consultation view and on a dedicated screen reachable from Partants for every tier.

## Boundaries & Constraints

**Always:** Serve one forecast only — the most recent horizon (order matin < h60 < h30 < h15 < h10), never an array of horizons. Fields per runner: `num_pmu`, `nom`, `probabilite`, `rang` (1 = highest probability). Timestamps sent as UTC ISO-8601 with offset; app displays them in the device time zone. Read-only: no write, update or delete on `prediction_runs`/`prediction_chevaux`. Missing forecast shown as unavailable, never invented. The route stays under the existing 7.8 restriction like every other route.

**Ask First:** Any schema change; changing the shape of `GET /courses/{id}/partants` or `GET /courses`; removing the local calculation flow.

**Never:** Serve `probabilite_fondamentale`, value, mise, cote, top2–4, the H-2 snapshot or any `cotes_instantanees` field. Tier filtering, `apercu`, `modele_version`/`en_evaluation` columns, PostgreSQL roles (stories 11.1/11.2/9.2, deferred). Background refresh.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Latest horizon | race has matin, h60, h30 rows | 200, `horizon: "h30"`, runners ranked by probability desc | N/A |
| Morning only | race has matin row only | 200, `horizon: "matin"` | N/A |
| None published | race exists, no `ml` row | 404 « Aucun pronostic publié » | app shows « Pronostic indisponible pour cette course » |
| Unknown race | bad id | 404 « Course introuvable » | app shows same unavailable message |
| Non-ml rows only | `live`/`app`/`rejeu` rows | 404 (ignored) | N/A |
| Degraded run | `degradee = 1` | 200 with `degrade: true`; app adds « données incomplètes » | N/A |
| Network error | API unreachable | app shows unavailable message + « Réessayer » | no crash |

</frozen-after-approval>

## Code Map

- `backend/app/data/models.py:110-166` -- `PredictionRun` (`horizon`, `cree_le` naive UTC, `degradee`), `PredictionCheval` (`probabilite`); read only.
- `backend/app/data/repository.py:240` -- `horizons_publies`, pattern for a new read method next to it.
- `backend/app/api/routes_courses.py:45` -- `get_partants`; add the new route in this router (`repository` module global, monkeypatched in tests).
- `backend/app/schemas/course.py` -- add `PronosticPublieOut` / `ChevalPronosticOut`.
- `backend/tests/test_routes_chevaux.py:22-40` -- temp-SQLite `Repository` + monkeypatch fixture to copy.
- `mobile/lib/data/remote/api_client.dart:13-40,87` -- interface-per-feature convention (`CoursesApi`, `PronosticsApi`); add `PronosticPublieApi`.
- `mobile/lib/providers/pronostic_provider.dart:52` -- `pronosticsApiProvider` pattern; `pronosticContextProvider.courseId` = programme race id.
- `mobile/lib/screens/results_screen.dart:18,44-59` -- `_consultation()` Gratuit view and `messagePronosticIndisponible` (asserted by `mobile/test/paliers/*`).
- `mobile/lib/screens/horse_list_screen.dart:56-65` -- AppBar actions; `duProgramme` flag.
- `mobile/lib/widgets/probability_gauge.dart` -- reuse for probability bars.

## Tasks & Acceptance

**Execution:**
- [x] `backend/app/schemas/course.py` -- add `ChevalPronosticOut(num_pmu, nom, probabilite, rang)` and `PronosticPublieOut(course_id, horizon, publie_le: datetime tz-aware UTC, degrade, chevaux)`.
- [x] `backend/app/data/repository.py` -- add `dernier_pronostic_publie(course_id)` returning the latest-horizon `ml` run with its chevaux and names (join on `participations.num_pmu` → `chevaux.nom_normalise`), or `None`.
- [x] `backend/app/api/routes_courses.py` -- `GET /courses/{course_id}/pronostic-publie` per the matrix.
- [x] `backend/tests/test_routes_pronostic_publie.py` -- one test per matrix row + an assertion that the raw JSON has no forbidden field.
- [x] `mobile/lib/models/pronostic_publie.dart` -- immutable model + `fromJson`; `publieLe` kept in UTC; display converts via `versHeureLocaleProvider`.
- [x] `mobile/lib/data/remote/api_client.dart` + `mobile/lib/providers/pronostic_provider.dart` -- `PronosticPublieApi.getPronosticPublie(courseId)` (404 → `null`), `pronosticPublieApiProvider`, `pronosticPublieProvider` (autoDispose family by courseId).
- [x] `mobile/lib/widgets/pronostic_publie_view.dart` -- header « Pronostic du matin (8 h 00) » or « Pronostic de 14 h 35 · H-30 », optional « données incomplètes », ranked rows (rang, n°, nom, gauge + %), loading, unavailable + Réessayer.
- [x] `mobile/lib/screens/results_screen.dart` -- `_consultation()` shows `PronosticPublieView` when `courseId != null` instead of the bare unavailable text; locks stay.
- [x] `mobile/lib/screens/pronostic_publie_screen.dart` + `horse_list_screen.dart` -- AppBar action « Pronostic publié » when `duProgramme`, all tiers.
- [x] `mobile/test/` -- widget tests for the view (each header form, unavailable, retry) with a fake API and an injected time zone; keep `test/paliers/*` green.

**Acceptance Criteria:**
- Given a programme race with an H-30 forecast, when a Gratuit user opens « Voir le pronostic du matin », then the ranked published forecast shows with « · H-30 » and its local time.
- Given any tier on Partants of a programme race, when tapping « Pronostic publié », then the same view opens.
- Given an imported or manual race (no courseId), then no « Pronostic publié » action appears and Gratuit keeps the unavailable message.

## Design Notes

Horizon label: `matin` → « Pronostic du matin (HH h MM) »; `hNN` → « Pronostic de HH h MM · H-NN ». Ranks are computed server-side so app and dashboard agree. `nom` is added beyond the 11.2 payload because this slice has no guaranteed partants list on the dedicated screen; 11.2 may drop it when the forecast travels with `/partants`.

## Verification

**Commands:**
- `cd backend && python -m pytest -q` -- expected: all pass
- `cd mobile && flutter analyze && flutter test` -- expected: no issues, all pass

**Manual checks:**
- Running web app (localhost:5555): open a race of today → Partants → « Pronostic publié » shows a horizon and a local time.

## Suggested Review Order

**Choosing the forecast to serve**

- Entry point: latest horizon wins; empty or non-finite runs skipped, unknown horizons logged.
  [`repository.py:253`](../../backend/app/data/repository.py#L253)

- Single horizon order shared by selection and tests.
  [`repository.py:26`](../../backend/app/data/repository.py#L26)

- Read-only route under the 7.8 restriction; 404 for unknown race or no forecast.
  [`routes_courses.py:94`](../../backend/app/api/routes_courses.py#L94)

- Response contract: ranks server-side, UTC timestamp, no forbidden field.
  [`course.py:88`](../../backend/app/schemas/course.py#L88)

**App: fetching and displaying**

- 404 maps to null (unavailable), other errors bubble up (retry).
  [`api_client.dart:150`](../../mobile/lib/data/remote/api_client.dart#L150)

- Per-race provider; local-time conversion injectable for tests.
  [`pronostic_provider.dart:60`](../../mobile/lib/providers/pronostic_provider.dart#L60)

- Header, ranked rows, unavailable vs connection-error states.
  [`pronostic_publie_view.dart:26`](../../mobile/lib/widgets/pronostic_publie_view.dart#L26)

- Gratuit results now show the published forecast for programme races.
  [`results_screen.dart:49`](../../mobile/lib/screens/results_screen.dart#L49)

- « Pronostic publié » action on Partants, every tier.
  [`horse_list_screen.dart:76`](../../mobile/lib/screens/horse_list_screen.dart#L76)

**Tests**

- Matrix rows, horizon vs creation order, empty and non-finite runs, raw JSON keys.
  [`test_routes_pronostic_publie.py:1`](../../backend/tests/test_routes_pronostic_publie.py#L1)

- View states, header forms, tiers, injected time zone.
  [`pronostic_publie_view_test.dart:1`](../../mobile/test/widgets/pronostic_publie_view_test.dart#L1)

- HTTP mapping through a fake transport.
  [`api_client_test.dart:1`](../../mobile/test/data/api_client_test.dart#L1)
