---
title: "Sprint Change Proposal — User journeys redesign: discovery before account, three-tab navigation"
date: 2026-11-26
workflow: bmad-correct-course (incremental by artifact group)
trigger: UX redesign approved by the project owner with Sally (UX) on 2026-11-26
supporting:
  - "Prototype: https://claude.ai/artifact/K2rXMwbP1Di9NxwPpmRFYo (Design canvas, interactive)"
approach: Direct adjustment — new Epic 13 + targeted edits; no rollback, no MVP reduction
scope: Major
status: approved and applied on 2026-11-26 — PRD, architecture spine, UX (new spine ux-parcours-2026-11-26, notes on EXPERIENCE.md and 4 mockups), epics.md, draft spec 8.7 and sprint-status.yaml
---

# Sprint Change Proposal — User journeys redesign

> This document **modifies no artifact**. It describes, artifact by artifact, the changes to apply once approved.
>
> **Language.** The proposal is in English. Replacement text for documents written in French (PRD, epics, UX spine) is given in French, so it can be pasted as is. Replacement text for the architecture spine (English) is in English.

## 1. Issue Summary

### 1.1 Trigger

On 2026-11-26 the project owner judged the app's UX "nulle", first of all its user journey: **everything starts with account creation**. A review with Sally (UX) of the code and of the UX contract confirmed it and produced a clickable prototype, approved the same day.

### 1.2 Category

**Strategic change of the product experience.** Not a defect found during implementation: the current journeys follow the UX contract (`EXPERIENCE.md`, 2026-11-15), which itself places login as a gate before the navigation stack.

### 1.3 Problem statement

1. **Value comes after four screens of commitment.** A first-time user meets phone number → SMS code → PIN → PIN confirmation before seeing a single race (`PorteScreen`, story 8.1/8.3 app side, UX-DR14).
2. **The answer is buried behind the engine's steps.** For a paid tier, a race opens on Configuration, then Partants, then « Calculer », then Résultats, where 10 combination blocks precede the ranking (`ouverture_course.dart`, `results_screen.dart`).
3. **The home screen does not help choose.** Meetings are collapsed, rows lack the race name, nothing says which race starts next.
4. **The visual system is not applied.** The Flutter theme holds three colours; screens hard-code `Colors.amber`, `greenAccent`, `grey`; ~15 font sizes; tabular figures appear in one place.

### 1.4 Decisions taken on 2026-11-26

| # | Decision |
|---|---|
| U-1 | **Entry A, discovery before account.** Without an account: programme of the day, runners, and for finished races of today and yesterday the morning forecast against the official arrival. The account is requested only to see a forecast of the day, follow a race, add a race or pay; after signup the app returns to the same screen. |
| U-2 | **Menu 1, three bottom tabs**: Courses / Suivies / Compte. Inside a race: Classement (Pronostic \| Valeur) / Partants / Paris, plus an « Ajuster » sheet and the follow star. |
| U-3 | Public perimeter: **programme + runners + finished races** (option chosen over "one showcase race" and "programme only"). |
| U-4 | Work grouped in a **new Epic 13 « Parcours »**. |
| U-5 | A **theme and design-system story first** (13.1). |
| U-6 | The countdown of an imminent departure stays **white bold, not gold** (DESIGN.md closed list of gold uses unchanged). |
| — | Unchanged: the paid-with-account model of 2026-11-15 (PRD §9.1, §10), tiers and offers, server-side filtering (AD-15), story 7.8 restriction until 9.2 and 10.7. |

## 2. Impact Analysis

### 2.1 Change navigation checklist

| Item | Status | Note |
|---|---|---|
| 1.1 Trigger | [x] | Owner feedback + review of code and UX contract, no single story |
| 1.2 Core problem | [x] | Strategic change of experience (§1.2) |
| 1.3 Evidence | [x] | §1.3, prototype |
| 2.1 Current epic | [x] | Epic 8 app side (built behind fakes) is relocated, not discarded |
| 2.2 Epic-level changes | [x] | New Epic 13; placement edits in 5, 8, 9, 11 |
| 2.3 Remaining epics | [x] | Epic 11 becomes a prerequisite of the Gratuit ranking on open |
| 2.4 Obsolete / new epics | [x] | None obsolete; Epic 13 new |
| 2.5 Order | [x] | 13.1 first; 13.6 with 9.2; 13.8 last |
| 3.1 PRD | [!] | §4.1 below |
| 3.2 Architecture | [!] | §4.2 below |
| 3.3 UX | [!] | §4.4 below |
| 3.4 Other artifacts | [!] | Draft spec `spec-8-7-scan-telephone.md`; sprint-status.yaml; widget tests of reworked screens |
| 4.1 Direct adjustment | Viable | Effort medium-high (app shell and race screen), risk medium |
| 4.2 Rollback | Not viable | Built screens are reused inside the new shell |
| 4.3 MVP review | Not needed | Scope and paid model unchanged |
| 4.4 Path | [x] | Direct adjustment (§3) |

### 2.2 Epic impact

- **Epic 13 (new)** — carries the redesign: theme, shell, Courses tab, race screen, Ajuster, discovery (server and app), return to origin.
- **Epic 8** — 8.1 (login becomes a sheet), 8.3 (PIN in the signup sheet), 8.4 (Profil becomes the Compte tab), 8.7 (scan under Compte › Appareils), 8.9 (Suivies tab). Server parts unchanged.
- **Epic 9** — 9.2 gains the *public read* class and the `visiteur` tier; 9.4/9.8: offers say whether they open the screen; a visitor's lock goes through the account first.
- **Epic 11** — required for the Gratuit ranking on open; 11.3 targets the Classement tab, expert toggle in the ⋮ menu; 11.4's « Marquer non-partant » lives in Ajuster.
- **Epic 5** — 5.16 Multi access from the Paris tab; 5.21 debrief in Suivies › Terminées.
- **Epic 7** — none. Story 7.8 keeps the API closed until 9.2 and 10.7.

### 2.3 Artifact conflicts

| Artifact | Conflict |
|---|---|
| PRD | UJ-1, UJ-5, UJ-6; FR-1, FR-2, FR-31, FR-32, FR-34, FR-39, FR-41; §6.1; §9.1; §9.3; new FR-54 |
| Architecture spine | AD-15 route classes; AD-21 limits; AD-16 gate and session; AD-9 cache tier; Structural Seed |
| UX | EXPERIENCE.md IA table and navigation paragraph; mockups `accueil`, `configuration-course`, `liste-partants`, `resultats`; UX-DR1, 10, 14, 16, 19, 22 |
| Epics | UX section header; Epic 13 added; stories 5.16, 5.21, 8.1, 8.3, 8.4, 8.7, 8.9, 9.2, 9.4, 9.8, 11.3, 11.4 |

### 2.4 Technical impact

- **Mobile.** New shell (`screens/shell/`) and race screen (`screens/course/`); `PorteScreen` stops gating the stack and keeps only the PIN unlock for a session; `home_screen`, `race_config_screen`, `horse_list_screen`, `results_screen`, `profil_screen` are absorbed progressively. A pending intent (screen + action) survives the signup sheet and the Offres → Paiement flow, in memory only. Widget tests of the moved screens are rewritten.
- **Backend.** The entitlement dependency resolves an anonymous caller to tier `visiteur`; `acces_paliers.json` gains a `visiteur` column (Python and Dart mirrors); a read of finished races (morning forecast + arrival); stricter per-IP limits for anonymous callers at proxy and application.
- **Risk (new, accepted).** Anonymous reads make the API a free relay of PMU data (PRD §9.3). Mitigation: per-IP limits, one race per request, no bulk route, nothing beyond FR-54.
- **Observed gap, out of scope.** Epics 8 and 9 app sides are already built behind fakes (commits 0c2a28a…0b278a0) while `sprint-status.yaml` lists them as *backlog*. To fix at the next sprint planning.

## 3. Recommended Approach

**Direct adjustment.** A new Epic 13 holds the redesign; existing stories receive placement edits only, their logic and acceptance criteria otherwise unchanged.

- **Why not rollback:** the auth, offers, payment, devices and lock screens are sound components; only where they sit changes.
- **Why not an MVP review:** nothing is removed; the paid model and tiers stand.
- **Effort:** medium-high, concentrated in 13.2 (shell) and 13.4 (race screen). **Risk:** medium (navigation rework touches many widget tests; anonymous reads add scraping exposure).
- **Timeline:** 13.1–13.5 and 13.7 can start now behind the existing fakes; 13.6 ships with 9.2; the Gratuit ranking on open waits for 11.2/11.3.

## 4. Detailed Change Proposals

### 4.1 PRD — `prds/prd-prediction-hyppique-2026-08-22/prd.md`

**P1. UJ-5 — Paul s'abonne par Mobile Money depuis son téléphone**

OLD (État d'entrée / Parcours / Climax) :
> **État d'entrée :** app installée depuis le Play Store, aucun compte.
> **Parcours :** il saisit son numéro → reçoit un code par SMS → choisit un code PIN → voit le pronostic du matin (palier Gratuit) → sur la course de 15 h, un aperçu indique « Le classement a changé à H-30 pour 3 chevaux — palier Turfiste » → il ouvre les offres → choisit le pass semaine Turfiste → paie par MTN MoMo et valide sur son téléphone → l'app affiche « Paiement en attente de confirmation » puis « Pass semaine actif jusqu'au … ».
> **Climax :** les instantanés H-60, H-30 et H-15 se débloquent sur la course en cours, sans redémarrer l'app.

NEW :
> **État d'entrée :** app installée depuis le Play Store, aucun compte.
> **Parcours :** il ouvre l'app et voit les prochains départs, sans rien saisir → ouvre la course de 15 h et lit les partants → touche « Voir le pronostic du matin » → saisit son numéro, accepte les conditions, reçoit un code par SMS, choisit son code PIN → revient sur la même course, où s'affiche le classement du matin (palier Gratuit) → un aperçu indique « Le classement a changé à H-15 pour 2 chevaux — palier Turfiste » → il ouvre les offres, où celles qui débloquent cet écran sont signalées → choisit le pass semaine Turfiste → paie par MTN MoMo et valide sur son téléphone → l'app affiche « Paiement en attente de confirmation » puis « Pass semaine actif jusqu'au … » → elle lui propose d'ajouter un email de secours.
> **Climax :** l'app le ramène sur la course de 15 h, où les instantanés H-60, H-30 et H-15 sont débloqués, sans redémarrer l'app.

Edge case unchanged.

**P2. UJ-1 — Marc prépare sa réunion du dimanche**

OLD (Parcours / Résolution) :
> **Parcours :** il rafraîchit le programme du jour (accueil) → sélectionne la réunion et la course cible → les partants et leur historique sont préremplis depuis le backend (données PMU déjà en base) → il ajuste manuellement le terrain qu'il a vu annoncé et corrige la cote d'un cheval → il lance le calcul.
> **Résolution :** il consulte la grille de combinaisons (quinté ordre/désordre) déjà classée par probabilité, note les dossards, ferme l'app. […]

NEW :
> **Parcours :** il ouvre la course cible depuis les prochains départs de l'onglet Courses → le classement s'affiche aussitôt, calculé sur le pronostic publié le plus récent que son palier autorise → dans « Ajuster », il indique le terrain qu'il a vu annoncé ; dans l'onglet Partants, il corrige la cote d'un cheval → le classement se recalcule sur l'appareil, étiqueté « ajusté ».
> **Résolution :** dans l'onglet Paris, il consulte les combinaisons du quinté (ordre et désordre) déjà classées par probabilité, note les dossards, ferme l'app. […]

Rest of UJ-1 unchanged.

**P3. UJ-6 — Parcours**

OLD : « il le scanne avec l'app de son téléphone, déjà connectée, et approuve »
NEW : « il le scanne avec l'app de son téléphone, déjà connectée (Compte › Appareils › Connecter un ordinateur), et approuve »

**P4. FR-1 — Consultation du programme du jour** — ADD consequences:
> - Le programme est consultable sans compte (FR-54).
> - Les courses sont triées par heure de départ, les prochaines en tête, avec le temps restant ; un filtre par hippodrome est disponible.
> - Une course terminée montre son arrivée officielle.

**P5. FR-2 — Configuration manuelle ou préremplie** — ADD consequence:
> - La configuration n'est pas une étape du parcours : une course du programme s'ouvre directement sur son classement. Hippodrome, distance, terrain, niveau et non-partants se modifient depuis « Ajuster », qui relance le calcul sur l'appareil.

**P6. NEW FR-54 — Découverte sans compte** (in §4.12, after FR-38; add to the §4 index):
> #### FR-54: Découverte sans compte
> Sans compte, l'utilisateur consulte le programme du jour, les partants de chaque course (dossard, nom, âge, poids, cote, 5 dernières performances) et, pour les courses terminées du jour et de la veille, le pronostic du matin face à l'arrivée officielle.
>
> **Consequences (testable):**
> - Aucun pronostic d'une course non encore courue n'est servi sans compte ; aucun instantané, aucune value, aucun historique au-delà des 5 dernières performances.
> - Le compte n'est demandé qu'au moment où l'utilisateur veut voir un pronostic du jour, suivre une course, ajouter une course ou payer ; la demande dit pourquoi.
> - Après l'inscription, l'app revient à l'écran d'origine et affiche le contenu demandé.
> - Côté serveur : débit limité par adresse IP, une course par requête, aucune route de masse ; aucune donnée personnelle n'est conservée pour un visiteur.

**P7. FR-31 and FR-32** — ADD consequence to FR-31:
> - Aucune porte de connexion ne précède le programme : l'inscription et la connexion se font dans une feuille ouverte à la demande (FR-54).

FR-32, OLD first sentence: « Après la première connexion, l'utilisateur choisit un code PIN de 4 à 6 chiffres qui déverrouille l'app sur cet appareil. »
NEW : « À la première connexion, dans le même parcours, l'utilisateur choisit un code PIN de 4 à 6 chiffres qui déverrouille l'app sur cet appareil. Le verrouillage ne s'applique qu'à un appareil qui a une session. »

**P8. FR-39 — matrix** — ADD a first column « Visiteur » (sans compte):

| Exigences | Visiteur | Gratuit | Turfiste | Expert |
|---|---|---|---|---|
| FR-1, FR-4 (programme, partants) ; FR-51 (pronostic du matin, consultation) | programme et partants ; pronostic du matin des seules courses terminées, avec l'arrivée (FR-54) | oui | oui | oui |
| every other row except the last | non | (unchanged) | (unchanged) | (unchanged) |
| §4.12 (compte, appareils), FR-41 à FR-43 (offres) | création du compte ; offres après création du compte | oui | oui | oui |

Also ADD to the FR-39 consequences: « Le palier `visiteur` est celui d'un appelant sans compte ; il est résolu par le même mécanisme que les autres paliers (architecture AD-15). »

**P9. FR-34 — Profil et email de secours** — ADD consequence:
> - L'ajout d'un email de secours est proposé juste après le premier paiement confirmé, sans bloquer le retour à l'écran d'origine.

**P10. FR-41 — Offres** — ADD consequences:
> - Ouvert depuis un verrou, l'écran des offres signale celles qui ouvrent cet écran et dit des autres qu'elles ne l'ouvrent pas ; une offre déjà incluse dans le palier actif est indiquée comme telle.
> - Après la confirmation du paiement, l'app ramène l'utilisateur à l'écran d'où il venait, débloqué.

**P11. §6.1 In Scope — mobile app bullet**

OLD : « App mobile Flutter, Android : tous les écrans du cahier mobile §7 (accueil, configuration course, liste partants, fiche cheval, import photo, résultats, réglages) et ceux de §4.12-§4.13 (connexion, code PIN, profil, Mes appareils, offres, paiement), moteur dupliqué en Dart, cache SQLite, fonctionnement hors ligne pour le calcul (§4.6). »
NEW : « App mobile Flutter, Android : navigation à trois onglets (Courses, Suivies, Compte) ; écran Course (Classement, Partants, Paris) ; feuilles Ajuster, Ajouter une course et Compte ; fiche cheval, import photo, réglages ; et ceux de §4.12-§4.13 (connexion, code PIN, Mes appareils, offres, paiement) ; moteur dupliqué en Dart, cache SQLite, fonctionnement hors ligne pour le calcul (§4.6). »

**P12. §9.1 and §9.3**

§9.1 — ADD at the end:
> **Compte obligatoire pour tout contenu du jour, pas pour découvrir** (décision du porteur de projet du 2026-11-26) : le programme, les partants et le pronostic des courses terminées sont consultables sans compte (FR-54).

§9.3 — ADD a paragraph after « Effet de la monétisation » :
> **Effet de la découverte sans compte (2026-11-26)** : servir le programme et les partants sans compte expose l'API comme relais gratuit des données PMU. Parade : débit limité par adresse IP, une course par requête, aucune route de masse, rien de servi au-delà de FR-54. Risque assumé par le porteur de projet.

### 4.2 Architecture spine — `architecture/architecture-prediction-hyppique-2026-09-04/ARCHITECTURE-SPINE.md`

**A1. AD-15 — Routes are classified** — REPLACE the class list:

OLD : « *public* (OTP request/verify, pairing token, payment webhook — signature-verified, health); *account + tier* (every race, forecast, extraction, import and backfill route, filtered by the FR-39 matrix); […] »

NEW : « *public* (OTP request/verify, pairing token, payment webhook — signature-verified, health); *public read — discovery* (`GET /courses`, `GET /courses/{id}/partants`, and the read of finished races of today and yesterday with their morning forecast and official arrival — route name fixed by story 13.6; PRD FR-54): the **same** routes as for accounts, answered with no token at tier `visiteur`; *account + tier* (every other race, forecast, extraction, import and backfill route, filtered by the FR-39 matrix); […] »

ADD to **Server filter**: « A caller without a valid access token resolves to tier `visiteur` through the same dependency; its response is built from the `visiteur` column of `fixtures/acces_paliers.json`. No forecast of an unraced race, no snapshot and no history beyond the last 5 performances reach tier `visiteur`. »

ADD to **Prevents**: « a visitor reading the forecast of a race not yet run; anonymous bulk harvesting of races. »

**A2. AD-21 — Limits** — ADD:
> Anonymous callers (tier `visiteur`) get stricter per-IP limits than signed-in ones, at the proxy and in the application dependency; no anonymous route returns the runners of more than one race. The story 7.8 restriction stays in force until stories 9.2 and 10.7.

**A3. AD-16** — ADD a bullet after **Blocked device — restricted session**:
> - **Visitor mode [ADOPTED 2026-11-26].** The app starts without a session and shows the discovery content of PRD FR-54; the device local id is created at install as today, but no `appareil` row exists until an account signs in, so a visitor never uses a device slot. Login and signup are a sheet opened on demand, never a gate before the navigation stack; the PIN unlock gate applies only to a device that has a session. The app keeps a **pending intent** (screen + action: see the forecast, follow a race, unlock a feature) in memory only, replayed after signup or after a confirmed payment; if the app is killed the intent is lost, and a later payment confirmation still activates the entitlement as AD-17 says.

**A4. AD-9 — Tier of cached data** — ADD:
> Data received as a visitor is cached with `palier_recu = visiteur`. When a session opens, the race on screen is re-read at the new tier without waiting for a manual refresh.

**A5. Structural Seed** — under `mobile/lib/`, REPLACE `screens/ + providers/  # driving adapters (UI)` with:
```text
      screens/ + providers/  # driving adapters (UI)
        shell/               # three tabs: Courses, Suivies, Compte (Epic 13)
        course/              # race screen: Classement, Partants, Paris; Ajuster sheet (Epic 13)
```

### 4.3 Epics and stories — `epics.md`

**E1. UX Design Requirements — header paragraph** — REPLACE « Depuis le 2026-10-18, le contrat UX `DESIGN.md` + `EXPERIENCE.md` (final) fait foi pour toute l'application. » with:
> Depuis le 2026-10-18, le contrat UX `DESIGN.md` + `EXPERIENCE.md` (final) fait foi pour toute l'application, **sauf la navigation, l'entrée sans compte et l'écran Course**, régis depuis le 2026-11-26 par la spec courte `ux-designs/ux-parcours-2026-11-26/` et la maquette du parcours (lien), qui l'emportent en cas d'écart.

**E2. Epic List** — ADD after Epic 12:
> ### Epic 13: Parcours — découvrir, ouvrir une course, décider
> Sans compte, l'utilisateur découvre le programme, les partants et nos pronostics passés face à l'arrivée ; il crée son compte au moment où il veut un pronostic du jour, et revient là où il était. Trois onglets (Courses, Suivies, Compte) ; une course s'ouvre sur son classement, déjà calculé, avec ses partants et ses paris à un geste ; « Ajuster » remplace l'étape de configuration.
> **FRs couvertes:** FR-54 ; FR-1, FR-2 (révisées) ; FR-31, FR-32 (feuille de compte) ; FR-34 (email après paiement) ; FR-41 (retour à l'origine) ; UX-DR25 à UX-DR31.
> **Notes d'implémentation:** AD-15 (classe *publique en lecture*, palier `visiteur`), AD-16 (mode visiteur, intention en attente), AD-9 (`palier_recu = visiteur`), AD-21 (limites des anonymes). **Ordre :** 13.1 → 13.2 → 13.3 → 13.4 → 13.5 ; 13.7 dès la 13.2 (derrière les faux serveurs existants) ; 13.6 avec la story 9.2 ; 13.8 après 13.7 et le côté app des stories 9.4 et 9.5. Le classement à l'ouverture pour le palier Gratuit attend les stories 11.2 et 11.3 ; d'ici là, l'écran indique l'heure de publication du pronostic du matin (FR-53).

**E3. Epic 13 stories** (full text, ADD at the end of the epics before « Couverture des exigences du lancement payant »):

> ## Epic 13: Parcours — découvrir, ouvrir une course, décider
>
> ### Story 13.1: Thème et design system
> En tant que turfiste, je veux une app lisible et cohérente d'un écran à l'autre, afin de lire les chiffres d'un coup d'œil.
> **Acceptance Criteria:**
> **Given** les tokens de `DESIGN.md` **When** l'app démarre **Then** un `ThemeData` unique les porte (couleurs, rayons, espacements) avec une échelle d'environ 5 tailles de texte, et toute valeur numérique utilise les chiffres tabulaires (UX-DR31).
> **Given** `mobile/lib/screens/` et `mobile/lib/widgets/` **When** les tests tournent **Then** un test échoue si un fichier y construit une couleur (`Color(0x…)`, `Colors.…`) ou une taille de texte hors du thème ; les écrans existants sont migrés.
> **And** les contrastes de UX-DR12 restent respectés (texte ≥ 4.5:1).
>
> ### Story 13.2: Navigation à trois onglets
> En tant que turfiste, je veux trois onglets toujours à portée de pouce, afin d'aller à l'essentiel sans chercher.
> **Acceptance Criteria:**
> **Given** l'app ouverte, avec ou sans compte **When** elle s'affiche **Then** une barre en bas propose Courses, Suivies et Compte, l'onglet actif dit par son libellé et un trait, pas par la couleur seule, cibles ≥ 48dp (UX-DR25)
> **And** le retour système revient à l'onglet Courses avant de quitter l'app.
> **Given** `PorteScreen` **When** aucune session n'existe **Then** la pile s'affiche sans porte (PRD FR-54, AD-16 mode visiteur) ; une session verrouillée garde le Déverrouillage par PIN (story 8.3).
> **Given** la web app compagnon **When** elle est large **Then** les trois sections forment la colonne de gauche et la course ouverte la droite (UX-DR22), sans fonctionnalité propre au web.
>
> ### Story 13.3: Onglet Courses — prochains départs
> En tant que turfiste, je veux voir d'abord les courses qui partent bientôt, afin de choisir vite.
> **Acceptance Criteria:**
> **Given** le programme du jour (cache d'abord, FR-1) **When** l'onglet s'affiche **Then** les courses à venir sont triées par heure de départ avec le temps restant (« dans 9 min »), le nom du prix, code, hippodrome, discipline, distance, partants ; un filtre par hippodrome ; un sélecteur de date (UX-DR26)
> **And** une section « Terminées » montre l'arrivée officielle et ouvre « pronostic face à l'arrivée » (story 13.7).
> **Given** le bouton « + » **When** il est touché **Then** une feuille propose « Photo ou PDF d'un programme » (Epic 4) et « Saisir une course à la main » ; sous Turfiste, un `locked-feature` (story 9.8).
>
> ### Story 13.4: Écran Course — Classement, Partants, Paris
> En tant que turfiste, je veux qu'une course s'ouvre sur sa réponse, afin de décider sans étapes.
> **Acceptance Criteria:**
> **Given** une course ouverte **When** l'écran s'affiche **Then** l'en-tête dit code, hippodrome, nom, heure de départ et temps restant, avec l'étoile « Suivre » (story 8.9), et trois onglets Classement / Partants / Paris (UX-DR27)
> **And** aucune étape « Configuration » ni bouton « Calculer » ne précède le classement : le jeu actif est le pronostic publié s'il existe (story 11.3), sinon, pour un palier payant, le moteur local aux réglages par défaut, et la source est toujours dite (UX-DR21).
> **Given** l'onglet Classement **When** il est rendu **Then** « Pronostic » liste les chevaux par probabilité (rang, dossard, nom, probabilité, cote) ; un toucher ouvre le détail (dans les 3, cote du marché, 5 dernières) ; « Valeur » liste les chevaux à value positive avec la mise suggérée (Turfiste) ; un seul `teaser-banner` ; le rappel de jeu responsable.
> **Given** l'onglet Paris **When** le palier est Expert **Then** une puce par type de pari (les 10 types, FR-11, FR-12) et « Multi » (story 5.16) ; sinon un `locked-feature`.
> **And** Résultats, Liste des partants et Configuration ne sont plus atteints que par l'écran Course ; leurs tests sont repris.
>
> ### Story 13.5: Feuille Ajuster
> En tant que turfiste, je veux corriger le terrain ou marquer un non-partant en un geste, afin que le classement suive la réalité.
> **Acceptance Criteria:**
> **Given** l'écran Course, palier Turfiste ou plus **When** « Ajuster » est touché **Then** une feuille propose terrain (échelles gazon et PSF distinctes, FR-2), niveau, distance et non-partants ; « Recalculer » recalcule sur l'appareil, hors ligne compris (FR-13) (UX-DR28)
> **And** la source devient « Ajusté sur votre téléphone » avec ce qui a changé ; sur un pronostic publié, les non-partants passent par la renormalisation de la story 11.4.
> **Given** un palier inférieur **When** « Ajuster » est touché **Then** un `locked-feature` (story 9.8).
>
> ### Story 13.6: Découverte sans compte — serveur
> En tant que porteur de projet, je veux qu'un visiteur lise le programme, les partants et nos pronostics passés, et rien d'autre, afin de montrer le produit sans le donner.
> **Acceptance Criteria:**
> **Given** `fixtures/acces_paliers.json` (story 9.2) **When** il est mis à jour **Then** il porte une colonne `visiteur` (PRD FR-39), validée par les miroirs Python et Dart.
> **Given** un appel sans jeton à `GET /courses`, `GET /courses/{id}/partants` ou à la lecture des courses terminées **When** il répond **Then** la dépendance de la story 9.2 résout le palier `visiteur` ; la réponse porte programme, partants (5 dernières performances au plus) et, pour une course terminée du jour ou de la veille seulement, le pronostic du matin et l'arrivée ; tout autre champ est **absent** (test sur la réponse brute) (FR-54, AD-15)
> **And** aucune route anonyme ne renvoie les partants de plus d'une course ; les limites par IP des anonymes sont plus strictes que celles des comptes (AD-21, test).
> **Given** la restriction de la story 7.8 **When** cette story est livrée **Then** elle reste en place jusqu'à la décision de levée prévue par la story 7.8.
>
> ### Story 13.7: Découverte sans compte — app
> En tant que visiteur, je veux découvrir l'app sans rien saisir et créer mon compte au moment utile, afin de juger avant de m'engager.
> **Acceptance Criteria:**
> **Given** l'app sans session **When** une course est ouverte **Then** l'onglet Partants est lisible, et l'onglet Classement montre « Le pronostic du matin est gratuit » avec « Créer mon compte gratuit » et « Voir d'abord la course d'hier » (UX-DR29).
> **Given** une action qui demande un compte (voir le pronostic, suivre, ajouter une course, un verrou) **When** elle est touchée **Then** la feuille de compte s'ouvre avec sa raison écrite ; numéro et case des conditions → code (story 8.1) → PIN choisi et confirmé (story 8.3) ; « Plus tard » referme sans rien perdre (UX-DR14)
> **And** à la fin, l'intention en attente est rejouée : la course d'origine affiche le classement, la course est suivie, ou les offres s'ouvrent sur ce qui débloque l'écran (AD-16).
> **Given** une course terminée **When** « pronostic face à l'arrivée » est ouvert **Then** un tableau rang / pronostic du matin / arrivée, les chevaux du pronostic arrivés dans les 3 premiers dits par le texte, sans couleur de réussite ni d'échec.
>
> ### Story 13.8: Retour à l'origine après paiement, email de secours
> En tant que turfiste, je veux revenir là où j'étais une fois le paiement confirmé, afin de profiter tout de suite de ce que j'ai acheté.
> **Acceptance Criteria:**
> **Given** Offres ouvert depuis un verrou **When** il s'affiche **Then** les offres qui ouvrent cet écran sont encadrées, les autres disent « N'ouvre pas cet écran », une offre déjà incluse est indiquée et non sélectionnable (FR-41, UX-DR30).
> **Given** un paiement confirmé (story 9.5) **When** l'utilisateur touche « Revenir à la course » **Then** l'écran d'origine s'affiche débloqué (onglet Valeur, Paris ou feuille Ajuster selon le verrou d'origine), sans redémarrage.
> **Given** le premier paiement confirmé d'un compte sans email vérifié **When** l'état « actif » s'affiche **Then** « Ajouter un email de secours » est proposé, sans bloquer le retour (FR-34).

**E4. Placement edits to existing stories** (acceptance criteria otherwise unchanged):

| Story | OLD | NEW |
|---|---|---|
| 8.1 | « l'écran Connexion, porte placée avant la pile de navigation (UX-DR14, `mockups/connexion.html` étapes 1 et 2) » | « la feuille de compte, ouverte à la demande (UX-DR14, story 13.7) » |
| 8.3 | PIN choisi après la connexion | PIN choisi et confirmé dans la feuille de compte ; le Déverrouillage, porte avant la pile, ne s'applique qu'à un appareil qui a une session |
| 8.4 | « Profil, par l'icône compte de l'Accueil » | « l'onglet Compte (UX-DR16) » |
| 8.7 | « le téléphone connecté, Profil → « Scanner un QR code » » | « le téléphone connecté, Compte › Appareils › « Connecter un ordinateur » » |
| 8.9 | « l'écran d'une course (en-tête de la Liste des partants et de Résultats) » ; « l'Accueil […] une section « Courses suivies » en tête » | « l'en-tête de l'écran Course (story 13.4) » ; « l'onglet Suivies : « À venir » puis « Terminées » » ; ADD: « un visiteur qui touche l'étoile ouvre la feuille de compte, puis la course est suivie (story 13.7) » |
| 9.2 | classes *publique*, *compte + palier*, *interne* | ADD the class *publique en lecture* and the `visiteur` tier, detailed by story 13.6 |
| 9.4 | Offres « ouvertes sur les offres qui le débloquent » | ADD: « les autres disent qu'elles n'ouvrent pas cet écran ; une offre déjà incluse est indiquée (story 13.8) » |
| 9.8 | `locked-feature` → Offres | ADD: « pour un visiteur, le verrou ouvre d'abord la feuille de compte, puis Offres (story 13.7) » |
| 5.16 | CTA « Multi » en tête de Résultats | puce « Multi » de l'onglet Paris de l'écran Course ; le `multi-badge` de la ligne de course reste |
| 5.21 | section « Mes pronostics Multi » de l'Accueil | onglet Suivies, section « Terminées » |
| 11.3 | « Résultats » ; « il active le mode expert dans Résultats » | « l'onglet Classement de l'écran Course » ; « il active le mode expert depuis le menu ⋮ de l'écran Course » |
| 11.4 | « action « Marquer non-partant » de la Liste des partants » | « la feuille Ajuster (story 13.5) » |

### 4.4 UX — `ux-designs/ux-prediction-hyppique-2026-08-22/` and `epics.md` UX-DR list

**U1. Reference documents.**
- `EXPERIENCE.md`: ADD under « Information Architecture » the note « **Remplacé le 2026-11-26** pour la navigation, l'entrée sans compte et l'écran Course : voir `../ux-parcours-2026-11-26/` et la maquette. Le reste de cette spine (Multi, paiement, appareils, accessibilité, états) reste en vigueur. » The navigation paragraph that follows the IA table receives the same note.
- Mockups `accueil.html`, `configuration-course.html`, `liste-partants.html`, `resultats.html`: ADD a banner « Remplacée le 2026-11-26 par la maquette du parcours ».
- NEW short UX spec `ux-designs/ux-parcours-2026-11-26/` written by Sally from the prototype (handoff §5.2).
- `DESIGN.md`: unchanged (decision U-6: the gold closed list stays; the imminent countdown is white bold).

**U2. Rewritten UX-DR** (epics.md):
- **UX-DR1** → « Accès au Multi — puce « Multi » de l'onglet Paris de l'écran Course ; `multi-badge` sur la ligne de chaque course éligible ; badge « Multi indisponible » expliqué au tap. »
- **UX-DR10** → « Pronostics Multi retenus et débrief dans l'onglet Suivies, section « Terminées » (`debrief-row`) : 90 jours, « En attente du résultat » → « N chevaux capturés sur 4 · arrivée dans la sélection : oui / non » → « Arrivée corrigée » ; sans couleur de réussite/échec. »
- **UX-DR14** → « Compte — feuille ouverte à la demande, jamais porte avant la pile, avec sa raison écrite : numéro + case des conditions (non cochée, bloquante) → `otp-field` → `pin-pad` (choix puis confirmation) ; « Plus tard » referme sans rien perdre ; même message que le numéro ait un compte ou non ; états code expiré, trop d'essais, trop de demandes ; web : `qr-pairing` ou code SMS. »
- **UX-DR16** → « Onglet Compte — sans compte : « Créer mon compte gratuit » et « J'ai déjà un compte » ; avec compte : mon offre (palier, date de fin, « Voir les offres »), Sécurité (code PIN, Mes appareils, Connecter un ordinateur, email de secours), Calcul (réglages du moteur, bankroll et mise), Aide (lire un pronostic, jeu responsable), section Duo, conditions acceptées, Se déconnecter. »
- **UX-DR19** → côté téléphone : « Compte › Appareils › Connecter un ordinateur », then scan and approval sheet as today.
- **UX-DR22** → « Web compagnon — les trois sections en colonne de gauche, la course ouverte à droite ; mêmes composants ; pas de mode hors ligne et la page le dit ; aucune fonctionnalité propre au web. »

**U3. New UX-DR** (epics.md, after UX-DR24):
- **UX-DR25** Navigation — trois onglets en bas (Courses, Suivies, Compte), onglet actif dit par le libellé et un trait, cibles ≥ 48dp ; aucune porte avant la pile sans session.
- **UX-DR26** Onglet Courses — prochains départs triés avec temps restant (blanc gras quand le départ est proche, jamais or), filtre par hippodrome, date, « Terminées » avec l'arrivée, « + » Ajouter une course.
- **UX-DR27** Écran Course — en-tête (code, hippodrome, étoile), nom, départ et temps restant ; onglets Classement / Partants / Paris ; Classement : source toujours dite (UX-DR21), « Pronostic » ou « Valeur », détail au toucher, un seul `teaser-banner`, rappel de jeu responsable ; le cheval classé n°1 en or (usage déjà permis).
- **UX-DR28** Feuille Ajuster — terrain (gazon et PSF distincts), niveau, distance, non-partants, « Recalculer » ; source « Ajusté sur votre téléphone ».
- **UX-DR29** Visiteur — partants lisibles ; à la place du classement, « Le pronostic du matin est gratuit » + « Créer mon compte gratuit » + « Voir d'abord la course d'hier » ; « pronostic face à l'arrivée » en tableau, sans couleur de réussite ; l'étoile et les verrous ouvrent la feuille de compte.
- **UX-DR30** Offres et retour — offres qui ouvrent l'écran encadrées, « N'ouvre pas cet écran » pour les autres, offre déjà incluse indiquée ; après paiement, « Revenir à la course » ; email de secours proposé.
- **UX-DR31** Thème — un `ThemeData` unique, environ 5 tailles de texte, chiffres tabulaires, aucune couleur ni taille en dur.

### 4.5 Other artifacts

- `implementation-artifacts/spec-8-7-scan-telephone.md` (draft): replace every « Profil → « Scanner un QR code » » and « section Sécurité, after « Mes appareils » » with « Compte › Appareils › « Connecter un ordinateur » ».
- `implementation-artifacts/sprint-status.yaml`: ADD
  ```yaml
  epic-13: backlog
  13-1-thème-et-design-system: backlog
  13-2-navigation-à-trois-onglets: backlog
  13-3-onglet-courses-prochains-départs: backlog
  13-4-écran-course-classement-partants-paris: backlog
  13-5-feuille-ajuster: backlog
  13-6-découverte-sans-compte-serveur: backlog
  13-7-découverte-sans-compte-app: backlog
  13-8-retour-à-l-origine-après-paiement-email-de-secours: backlog
  epic-13-retrospective: optional
  ```

## 5. Implementation Handoff

### 5.1 Scope classification: Major

The PRD, the architecture spine and the UX contract change (new FR, new route class, new navigation); a new epic enters the backlog.

### 5.2 Handoff and sequence

1. **PM (John)** — apply §4.1 to the PRD and record decisions U-1 to U-6.
2. **Architect (Winston)** — apply §4.2 to the spine.
3. **UX (Sally)** — write the short spec `ux-designs/ux-parcours-2026-11-26/` from the prototype; apply §4.4 notes to EXPERIENCE.md and mockups.
4. **PM / SM** — apply §4.3 to `epics.md`, §4.5 to the draft spec 8.7 and `sprint-status.yaml`.
5. **Dev (Amelia)** — start with 13.1, then 13.2; 13.7 behind the existing fakes from 13.2 on.

### 5.3 Success criteria

- A first-time user sees the programme and a race's runners without typing anything, and reaches the morning forecast of that race in one signup flow that returns to it.
- A paid user opening a race sees its ranking with no configuration step and no « Calculer ».
- No anonymous response carries a forecast of an unraced race, a snapshot, value or history beyond 5 performances (raw-response tests).
- No colour or font size is hard-coded in `screens/` or `widgets/`.

### 5.4 Open points

- Gratuit ranking on open depends on stories 11.2 and 11.3.
- Sprint-status statuses of Epics 8 and 9 app sides to be corrected at the next sprint planning (§2.4).
