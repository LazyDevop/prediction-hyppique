---
title: 'Engine settings per account on the device, and a Réglages row in Profil'
type: 'feature'
created: '2026-11-25'
status: 'done'
baseline_commit: '654432f1da5f66558832e69d0101f6efe9ffd101'
review_loop_iteration: 0
context:
  - '{project-root}/_bmad-output/implementation-artifacts/spec-9-8-fonctions-verrouillees.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Engine settings, bankroll and Kelly fraction are stored once per device, so the next account to log in gets the previous account's values. The Réglages screen is also unreachable on the phone: only the wide web header opens it.

**Approach:** Store the settings under an opaque account id carried by the session (owner decision 2026-11-25), and add a « Réglages » row to Profil that opens the existing screen. App side only.

## Boundaries & Constraints

**Always:**
- Opaque `compteId`: new required field of `SessionOuverte`, saved with the local session, exposed by `EtatAuth` in every gate that has a session. Never the masked number (two accounts can share a mask), never a phone number or email in clear. SMS login and QR pairing give the same id for the same number.
- The demo servers derive the id from the full number, deterministically across restarts, with the existing `cryptography` package. This is demo only: a phone-number hash can be guessed; the real server will issue a random id.
- Key `engine_params.<compteId>` in SharedPreferences. All engine settings, bankroll and Kelly included, move together.
- Account change: the new account's values (or the defaults) apply at once, with no restart. Logout and « Code oublié ? » keep the stored values. Locking by PIN changes nothing.
- No session, or session still loading: defaults, and nothing is written.
- Migration: the old shared key `engine_params` goes to the first account opened after the update if it has no values of its own, then is deleted. Copy first, delete only after the copy succeeded. Unreadable old value: defaults, key deleted, logged.
- A session saved before this version (no `compteId`) is closed at startup: one new SMS login. Race cache and stored settings are kept.
- Profil: section « Réglages », row « Paramètres du moteur » (chevron), between Palier and Sécurité, for every tier; locks stay inside the screen (9.8). Shown in phone layout (Android, narrow web). Hidden in the wide web shell, whose header already has « Réglages ».
- A saved setting still marks the current result stale; loading another account's settings does not send any pronostic.

**Ask First:** Any new dependency; any backend change; changing what the Réglages screen contains.

**Never:** Server sync (8.8); followed races per account (`course_suivie` is still shared by the device's accounts); the global Réglages icon in Liste des partants and Résultats; changes to `installation_id`.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Two accounts | A sets bankroll 500, logs out; B logs in | B sees 100 | N/A |
| Return | A logs in again, even after a restart | A sees 500 | N/A |
| Same mask | two full numbers with the same masked form | separate settings | N/A |
| SMS then QR | same number | same settings | N/A |
| Migration | old key, first login A, then B | A inherits, B defaults, old key gone | N/A |
| Migration, A has values | old key and A's key | A's values kept, old key deleted | N/A |
| Migration write fails | copy fails | old key kept, A's values usable this session | logged |
| Corrupt value | unreadable JSON for A | defaults for A, other accounts untouched | logged |
| Old session | no `compteId` stored | Connexion at startup, race cache kept | N/A |
| Logged out | update called with no session | nothing written | N/A |
| Profil, Gratuit | tap « Paramètres du moteur » | Réglages opens with its locks | N/A |
| Double tap | two quick taps on the row | one screen | N/A |
| Wide web | Profil in the right column | no such row | N/A |

</frozen-after-approval>

## Code Map

- `mobile/lib/providers/params_provider.dart` -- single key `_prefsKey`, synchronous Notifier (keep it synchronous). Watch only the account id, so a PIN lock does not rebuild it.
- `mobile/lib/providers/auth_provider.dart` -- `EtatAuth`, `_etatPin`, `_ouvrirSession`, `build`, `deverrouiller`, `revenirAuPremierPlan`: each builds `EtatAuth` and must carry the id.
- `mobile/lib/data/local/session_store.dart` -- `SessionLocale`, `copier`, secure and memory stores; `lire` already erases a session with a missing field (`TypeError`).
- `mobile/lib/data/remote/auth_api.dart:39,169`, `appairage_api.dart:138` -- the only two places that build `SessionOuverte`.
- `mobile/lib/providers/results_provider.dart:43` -- account change already clears results; `:82` reads the settings.
- `mobile/lib/screens/profil_screen.dart` -- `_contenu`, `_ouvrir` (double-tap guard), `LigneReglage(navigation: true)`.
- `mobile/lib/screens/settings_screen.dart` -- unchanged; resynchronises its fields on provider change.
- `mobile/lib/screens/web_shell.dart:332` -- header « Réglages »; opens Profil in the right column.
- `mobile/test/providers/params_provider_test.dart`, `mobile/test/paliers/`, `mobile/test/auth/` -- tests that read `engine_params` or build sessions.

## Tasks & Acceptance

**Execution:**
- [x] `mobile/lib/data/remote/auth_api.dart`, `appairage_api.dart` -- `compteId` and its shared demo derivation.
- [x] `mobile/lib/data/local/session_store.dart`, `mobile/lib/providers/auth_provider.dart` -- persist and expose the id.
- [x] `mobile/lib/providers/params_provider.dart` -- key per account, migration.
- [x] `mobile/lib/screens/profil_screen.dart`, `web_shell.dart` -- the row, hidden in the wide shell.
- [x] `mobile/test/` -- every matrix row; existing tests updated without weakening them; one test pumping the real app: A changes the bankroll, logs out, B logs in, A returns.

**Acceptance Criteria:**
- Given `flutter test` and `flutter analyze`, when run, then all pass with no new issues.
- Given the emulator and `677123456`, when Profil → « Paramètres du moteur » changes the bankroll and another number logs in, then that number's values are not affected, and the first number finds its own again.

## Spec Change Log

## Verification

**Commands:**
- `cd mobile && flutter test && flutter analyze` -- expected: all pass.

**Manual checks (if no CLI):**
- Emulator: the second acceptance criterion.

## Notes

- 2026-11-25 (dev): `flutter analyze` no issues; `flutter test` 525 passed. Three review layers, 7 patch groups applied.
- 2026-11-25 owner decision after review: fix number entry in Réglages in this slice. `settings_screen.dart` therefore changes, unlike the Code Map says: a field is no longer rewritten while typing, comma and point are accepted, an empty or unreadable entry changes nothing and the value in use is shown again when leaving the field. This last change was not reviewed by the three layers.
- Emulator, by hand: `677123456` typed 500; `677000000` (demo Turfiste pass) saw 100; `677123456` found 500 again. The old-session closing was seen too. Migration of the old key was not checked on the emulator.
- Known limit: if the heir marker cannot be written and nothing is saved before a restart, the first account opened inherits the old settings.

## Suggested Review Order

**Settings per account**

- Per-account store and crash-safe migration of the old key.
  [`params_provider.dart:38`](../../mobile/lib/providers/params_provider.dart#L38)

- Who may inherit the old value.
  [`params_provider.dart:88`](../../mobile/lib/providers/params_provider.dart#L88)

- Synchronous notifier watching only the account id.
  [`params_provider.dart:183`](../../mobile/lib/providers/params_provider.dart#L183)

**Account id**

- Demo derivation, shared by SMS and QR.
  [`auth_api.dart:121`](../../mobile/lib/data/remote/auth_api.dart#L121)

- Id kept with the local session.
  [`session_store.dart:15`](../../mobile/lib/data/local/session_store.dart#L15)

- Id exposed to the app.
  [`auth_provider.dart:343`](../../mobile/lib/providers/auth_provider.dart#L343)

**Screens**

- Profil row.
  [`profil_screen.dart:172`](../../mobile/lib/screens/profil_screen.dart#L172)

- Number entry no longer rewritten while typing.
  [`settings_screen.dart:49`](../../mobile/lib/screens/settings_screen.dart#L49)

**Tests**

- Matrix rows and the real-app A, B, A path.
  [`reglages_par_compte_test.dart:1`](../../mobile/test/reglages/reglages_par_compte_test.dart#L1)
