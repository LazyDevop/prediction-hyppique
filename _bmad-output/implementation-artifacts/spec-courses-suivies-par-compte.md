---
title: 'Followed races per account on the device'
type: 'feature'
created: '2026-11-25'
status: 'done'
baseline_commit: '152ecc2cefb0a287cc29eb2d866f77c3b549c961'
review_loop_iteration: 0
context:
  - '{project-root}/_bmad-output/implementation-artifacts/spec-8-9-suivre-une-course.md'
  - '{project-root}/_bmad-output/implementation-artifacts/spec-reglages-par-compte.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Followed races are stored once per device, so the next account to log in sees and changes the previous account's list.

**Approach:** Store each followed race under the opaque `compteId`, with a local cache migration that gives the existing list to the first account opened, as was decided for engine settings. App side only.

## Boundaries & Constraints

**Always:**
- Cache version 2 → 3: `course_suivie` gains `compte_id` and its primary key becomes (`compte_id`, `cle_course`). Other tables and all existing rows are kept. `onCreate` v3 and upgrades 1→3 and 2→3 give the same schema. The upgrade can be replayed on a half-migrated database and loses no row.
- Existing rows keep an empty `compte_id` until the first account with a session is loaded; they then move to it in one transaction. If that account already has a row for the race, its own row is kept and the unassigned one is dropped. No other account ever receives them. If the move fails, the rows stay unassigned and are not shown or written; it is retried at the next load.
- `suivie`, `modifiee_le`, `synchronise` and the display snapshot survive the move unchanged.
- Reading and writing always name an account. A write started by account A lands under A even if B logs in before it finishes.
- Account change: A's rows leave the screen at once; the star stays disabled until B's rows are read; a late read for A is ignored. Pending snapshots of A are dropped. Coming back to A, even after a restart, shows A's list. Reads wait for earlier writes of the same account.
- Logout and « Code oublié ? » keep stored rows. A PIN lock changes nothing and does not reload.
- No session: no rows, star disabled, nothing written.
- The 90-day purge still covers all accounts, unassigned rows included.
- Web unchanged: no star, no section.

**Ask First:** Any new dependency; any backend change; deleting an account's rows on logout.

**Never:** Server sync (8.8); account data in the programme cache; rows keyed by the masked number; changes to the star or section look.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Two accounts | A follows R1, B logs in | B sees nothing; B's star is off | N/A |
| Return | A logs in again, after a restart | A sees R1 | N/A |
| Same race | A and B follow R1, B unfollows | A still follows R1 | N/A |
| Upgrade | v2 rows, A opens, then B | A has them, B none | N/A |
| Upgrade, conflict | unassigned R1 and A's own R1 | A's own row kept | N/A |
| Move fails | transaction error | rows stay unassigned, none shown | logged, retried |
| Interrupted upgrade | rerun 2→3 | same schema, all rows | N/A |
| v1 cache | upgrade 1→3 | programme and history kept | N/A |
| Fast switch | A's write or read pending, B logs in | write under A, read ignored | N/A |
| PIN lock | lock then unlock | same list, no reload | N/A |
| No session | toggle called | nothing written | N/A |
| Cache unavailable | read fails | star usable for the session, per account | as today |

</frozen-after-approval>

## Code Map

- `mobile/lib/data/local/database_helper.dart:37` -- `versionCache`, `_creerSchema`, `_migrerSchema` (additive, replayable steps), `_creerCourseSuivie`, purge, read and write. A primary key change means rebuilding the table in a transaction.
- `mobile/lib/data/local/courses_suivies_store.dart` -- interface; both methods gain the account id.
- `mobile/lib/providers/courses_suivies_provider.dart` -- `build` with `_generation`, write queue `_ecritures`, pending snapshots. Watch `compteIdProvider` only.
- `mobile/lib/models/course_suivie.dart` -- `toCacheMap` / `fromCacheMap`; the account id can stay out of the model.
- `mobile/lib/providers/auth_provider.dart:343` -- `compteIdProvider`, unchanged by a PIN lock.
- `mobile/lib/providers/params_provider.dart` -- same first-account rule, read only.
- `mobile/test/data/courses_suivies_cache_test.dart`, `test/screens/followed_race_test.dart`, `test/web/`, `test/paliers/`, `test/reglages/` -- fakes of the store to update.

## Tasks & Acceptance

**Execution:**
- [x] `mobile/lib/data/local/database_helper.dart`, `courses_suivies_store.dart` -- schema v3, migration, account-scoped access, one-time move.
- [x] `mobile/lib/providers/courses_suivies_provider.dart` -- state per account.
- [x] `mobile/test/` -- every matrix row, on sqflite_common_ffi for the schema; existing tests updated without weakening them; one test pumping the real app A, B, A.

**Acceptance Criteria:**
- Given `flutter test` and `flutter analyze`, when run, then all pass with no new issues.
- Given the emulator, when `677123456` follows a race, logs out, and `677000000` logs in, then the section is absent; when `677123456` returns, the race is there.

## Spec Change Log

## Verification

**Commands:**
- `cd mobile && flutter test && flutter analyze` -- expected: all pass.

**Manual checks (if no CLI):**
- Emulator: second criterion.

## Notes

- 2026-12-01 (dev, after review): `flutter analyze` no issues; `flutter test` 574 passed. Three review layers, 7 patches. Not checked on the emulator yet.
- The heir of the pre-v3 rows is saved in SharedPreferences (`courses_suivies_heritier`) before the move, like `reglages_heritier`; if that write fails, nothing moves and the heir's next read retries.

## Suggested Review Order

**Schema v3 and migration**

- Entry point: cache version 3 and the replayable `course_suivie` rebuild.
  [`database_helper.dart:59`](../../mobile/lib/data/local/database_helper.dart#L59)

- Table rebuild covering every half-migrated state.
  [`database_helper.dart:168`](../../mobile/lib/data/local/database_helper.dart#L168)

**One-time move of old rows**

- Heir saved to disk first, so no other account ever receives the rows.
  [`database_helper.dart:227`](../../mobile/lib/data/local/database_helper.dart#L227)

- Moves run one at a time; own row wins on conflict, one transaction.
  [`database_helper.dart:253`](../../mobile/lib/data/local/database_helper.dart#L253)

**Account-scoped access**

- Reads and writes name the account; empty id reads nothing, writes nothing.
  [`database_helper.dart:296`](../../mobile/lib/data/local/database_helper.dart#L296)

- Store interface carries the account id.
  [`courses_suivies_store.dart:11`](../../mobile/lib/data/local/courses_suivies_store.dart#L11)

**Provider state per account**

- Watches only `compteIdProvider`; generation drops late reads of a previous account.
  [`courses_suivies_provider.dart:54`](../../mobile/lib/providers/courses_suivies_provider.dart#L54)

- Per-account write queue, removed when its chain finishes.
  [`courses_suivies_provider.dart:129`](../../mobile/lib/providers/courses_suivies_provider.dart#L129)

**Tests**

- Real app A, B, A, including a restart, on the real cache.
  [`courses_suivies_par_compte_test.dart:441`](../../mobile/test/suivies/courses_suivies_par_compte_test.dart#L441)

- Interrupted upgrades replayed against a fresh schema.
  [`courses_suivies_cache_test.dart:231`](../../mobile/test/data/courses_suivies_cache_test.dart#L231)

- Heir persistence across a failed move and a restart.
  [`courses_suivies_cache_test.dart:454`](../../mobile/test/data/courses_suivies_cache_test.dart#L454)
