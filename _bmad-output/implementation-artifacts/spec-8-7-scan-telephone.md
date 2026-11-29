---
title: 'Story 8.7, phone side — scan a pairing QR code and approve it, behind a fake'
type: 'feature'
created: '2026-11-25'
status: 'draft'
review_loop_iteration: 0
context:
  - '{project-root}/_bmad-output/planning-artifacts/ux-designs/ux-prediction-hyppique-2026-08-22/EXPERIENCE.md'
  - '{project-root}/_bmad-output/planning-artifacts/ux-designs/ux-prediction-hyppique-2026-08-22/DESIGN.md'
  - '{project-root}/_bmad-output/implementation-artifacts/spec-web-compagnon-8-7.md'
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** The web pairing screen shows a QR code, but the phone cannot scan or approve it (story 8.7, FR-37, UJ-6).

**Approach:** Compte › Mes appareils › « Connecter un ordinateur » opens a camera screen, then an approval sheet naming the browser. App side only, behind a new port with a local demo implementation.

## Boundaries & Constraints

**Always:**
- New dependency `mobile_scanner`, pinned exactly to 7.5.0 (approved with this spec). Android `CAMERA` permission already exists. Barcode reading stays on the device.
- New port for the phone side, separate from `AppairageApi`: read a scanned payload (browser name, remaining validity), approve, refuse. Same demo rule (`demoAutoriseeProvider`); the row is absent when no implementation exists.
- Action « Connecter un ordinateur » at the top of Mes appareils (reached from Compte › Sécurité › Mes appareils; until story 13.2 ships the Compte tab, from today's Profil). Phone app only: never on web, wide or narrow.
- Scanner screen: preview, one instruction « Visez le QR code affiché sur l'ordinateur », back. Only QR codes are read. A code is handled once; the camera stops while it is handled, when the app leaves the foreground, when the PIN lock shows, and on dispose.
- A QR that is not ours: « Ce QR code n'est pas celui de l'ordinateur à connecter », scanning continues, the message is not repeated on every frame. Its content is never opened, displayed or logged.
- Camera refused: « Caméra refusée » with how to allow it in Android settings, and « Réessayer ». Camera missing or failing: message and « Réessayer ».
- Approval sheet: « Connecter {navigateur} à votre compte ? », « Approuver » (cta-primary), « Refuser » (cta-ghost). Nothing is approved without that tap; closing the sheet or going back decides nothing. Never green/red for the outcome.
- Approved: « Connexion approuvée — continuez sur l'ordinateur ». The phone never claims that the computer is connected: the device limit is checked when the browser joins. Refused: « Connexion refusée ». Both return to Mes appareils, which reloads.
- Expired, used or unknown: « QR code expiré — affichez-en un nouveau sur l'ordinateur » with « Scanner à nouveau ». The server decides expiry, not the phone clock.
- Network failure on read or approve: message and « Réessayer »; a retry never approves twice. Session change or logout while open: closes without approving.
- TalkBack: the sheet is a modal with its title first; messages are polite live regions.
- Demo: the phone and the browser run separate fakes that share nothing. The phone demo accepts any QR with our format, names it « Chrome sur Windows », and the web screen keeps its own « simuler l'approbation ». The screen says « Mode démo : l'ordinateur ne reçoit pas cette approbation ». A link « Mode démo : simuler un scan » serves devices without a usable camera. An approval adds « Chrome sur Windows » to the demo Mes appareils when the limit allows.

**Ask First:** Any other dependency; any backend change; raising Android minSdk.

**Never:** Server routes, SMS alert, real link between phone and browser, opening a scanned URL, photo-gallery QR import, iOS.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Approve | valid QR, « Approuver » | approved message, back to Mes appareils, device listed | N/A |
| Refuse | « Refuser » | refused message, no device added | N/A |
| Dismiss | back on the sheet | nothing decided, scanner again | N/A |
| Foreign QR | URL or text | message, scanning continues | content unused |
| Same frame many times | valid QR ×20 | one sheet | N/A |
| Expired or used | read or approve | expired message, « Scanner à nouveau » | N/A |
| Network error | approve | « Réessayer », one approval at most | message |
| Double tap | « Approuver » twice | one call | N/A |
| Camera refused | permission denied | explanation, « Réessayer » | no crash |
| Background / PIN lock | while scanning | camera stopped, restarts after unlock | N/A |
| Limit reached | approve at device limit | approved message, no device added | N/A |
| Web | Mes appareils on web | no action | N/A |

</frozen-after-approval>

## Code Map

- `mobile/lib/data/remote/appairage_api.dart` -- QR format `analyseur-hippique:appairage:{id}:{jeton}`; `FauxAppairageApi` is the web side.
- `mobile/lib/data/remote/compte_api.dart:401` -- `rattacher` replaces the *current* device; a paired browser must be added beside it.
- `mobile/lib/providers/auth_provider.dart:39` -- `_fauxServeursProvider` (shared fakes), `estWebProvider`, `compteIdProvider`, gates.
- `mobile/lib/screens/mes_appareils_screen.dart` -- where the action lives; reloads on return. `profil_screen.dart` (`_ouvrir`, double-tap guard) is the pattern to copy.
- `mobile/lib/widgets/{auth_styles,cadre_auth,settings_row,device_row}.dart` -- `BandeauStatut`, `CtaFantome`, `LienAuth`, rows.
- `mobile/android/app/src/main/AndroidManifest.xml` -- CAMERA present.
- `mobile/lib/screens/porte_screen.dart` -- the gates in front of the stack.

## Tasks & Acceptance

**Execution:**
- [ ] `mobile/pubspec.yaml` -- `mobile_scanner: 7.5.0`.
- [ ] `mobile/lib/data/remote/approbation_api.dart` -- port, typed results, demo implementation; strict payload parsing.
- [ ] `mobile/lib/data/remote/compte_api.dart`, `mobile/lib/providers/auth_provider.dart` -- add a paired device; provider.
- [ ] `mobile/lib/screens/scan_qr_screen.dart` -- camera behind a replaceable widget, so tests need no plugin.
- [ ] `mobile/lib/screens/mes_appareils_screen.dart` -- the action.
- [ ] `mobile/test/appairage/` -- every matrix row; one test pumping the real app from Mes appareils to the scanner and back.

**Acceptance Criteria:**
- Given `flutter test`, `flutter analyze`, `flutter build apk --debug` and `flutter build web`, when run, then all succeed.
- Given the emulator and `677123456`, when Mes appareils → « Connecter un ordinateur » → simulated scan → « Approuver », then Mes appareils lists « Chrome sur Windows ».

## Spec Change Log

- 2026-11-26 — Entry point moved from Profil → « Scanner un QR code » to Mes appareils → « Connecter un ordinateur » (Compte › Appareils), per `planning-artifacts/sprint-change-proposal-2026-11-26.md` §4.5, approved by the project owner. Rest of the intent unchanged.

## Verification

**Commands:**
- `cd mobile && flutter test && flutter analyze && flutter build apk --debug && flutter build web` -- expected: all succeed.

**Manual checks (if no CLI):**
- Emulator: second criterion, and refusing the camera permission. Reading a real QR needs a physical phone.
