---
name: Analyseur Hippique — Parcours
status: final
created: 2026-11-26
updated: 2026-11-26
supersedes: "../ux-prediction-hyppique-2026-08-22/EXPERIENCE.md — Information Architecture, paragraphe de navigation, entrée Connexion/Déverrouillage, écrans Accueil, Configuration course, Liste des partants, Résultats"
design: ../ux-prediction-hyppique-2026-08-22/DESIGN.md
sources:
  - ../../sprint-change-proposal-2026-11-26.md
  - ../../prds/prd-prediction-hyppique-2026-08-22/prd.md
  - ../../architecture/architecture-prediction-hyppique-2026-09-04/ARCHITECTURE-SPINE.md
  - imports/prototype-parcours.dc.html
---

# Analyseur Hippique — Spine des parcours

## Foundation

Cette spine **remplace** `EXPERIENCE.md` (2026-11-15) pour trois sujets seulement : la navigation, l'entrée sans compte et l'écran Course. Tout le reste de l'ancienne spine reste en vigueur : Multi, paiement, appareils, appairage, états du compte, accessibilité, voix. En cas d'écart sur les trois sujets, celle-ci l'emporte ; ailleurs, l'ancienne.

- **Visuel** : `DESIGN.md` reste la seule référence (tokens, liste fermée des usages de `{colors.gold}`, police système). La maquette du parcours ([lien](https://claude.ai/artifact/K2rXMwbP1Di9NxwPpmRFYo), copie dans `imports/`) fait foi pour la **structure et le comportement**, pas pour ses polices.
- **Plateformes** : Android (produit complet) et web compagnon, mêmes surfaces.
- **Principe** : la valeur avant l'engagement. On montre d'abord, on demande un compte au moment où l'utilisateur veut quelque chose de précis, puis on le ramène où il était.

## Information Architecture

Trois onglets en bas, toujours visibles hors feuilles modales :

| Onglet | Contenu | Sans compte |
|---|---|---|
| **Courses** | Date (sélecteur), bouton « + » Ajouter une course, filtre par hippodrome, « Prochains départs », « Terminées » | Tout visible ; en tête, lien « Notre pronostic d'hier face à l'arrivée » |
| **Suivies** | « À venir » (courses suivies), « Terminées » (pronostic face à l'arrivée, débrief Multi) | Explication + « Créer mon compte gratuit » |
| **Compte** | Mon offre, Sécurité (code PIN, Mes appareils, Connecter un ordinateur, email de secours), Calcul (réglages du moteur, bankroll et mise), Aide (lire un pronostic, jeu responsable), Duo, conditions acceptées, Se déconnecter | « Vous naviguez sans compte » + « Créer mon compte gratuit » + « J'ai déjà un compte » |

**Écran Course** (empilé au-dessus des onglets, barre masquée) : en-tête (retour, code · hippodrome, étoile « Suivre »), nom du prix, « Départ 14:35 · dans 9 min · discipline · distance », puis trois onglets internes :

| Onglet | Contenu |
|---|---|
| **Classement** | Source du jeu actif (UX-DR21) + « Ajuster » ; bascule Pronostic / Valeur ; liste ; un seul aperçu (`teaser-banner`) ; rappel de jeu responsable |
| **Partants** | Par numéro : dossard, nom, âge/sexe, cote, 5 dernières ; toucher → fiche cheval (édition dès Turfiste) |
| **Paris** | Puces Couplé (gagnant, ordre, placé), 2 sur 4, Trio / Tiercé, Quarté (ordre, désordre), Quinté (ordre, désordre) — les 10 types de FR-11 et FR-12 —, puis Multi ; liste des combinaisons les plus probables ; Expert seulement |

**Feuilles modales** (un seul niveau à la fois) : Compte (inscription/connexion), Ajuster, Ajouter une course, Import photo. Offres et Paiement sont des écrans empilés.

**Écran « Pronostic face à l'arrivée »** : empilé, depuis Terminées ou le lien visiteur.

**Retour système** : écran empilé → écran précédent ; onglet Suivies ou Compte → onglet Courses ; onglet Courses → quitte l'app. Une feuille se ferme en premier.

**Web compagnon** : les trois sections forment la colonne de gauche, la course ouverte occupe la droite ; mêmes composants, aucune fonctionnalité propre.

**Plus de portes avant la pile sans session** (architecture AD-16). Le Déverrouillage par code PIN reste une porte, seulement pour un appareil qui a une session.

## Voice and Tone

Hérite de l'ancienne spine. Ajouts :

| Contexte | Texte |
|---|---|
| Classement, visiteur | « Le pronostic du matin est gratuit » · « Créez votre compte en une minute pour voir le classement des 12 partants, et celui de toutes les courses du jour. » |
| Feuille Compte, titre | « Créer votre compte gratuit » / « Se connecter » ; sous-titre = la raison de la demande (« Pour retrouver cette course dans Suivies. ») |
| Feuille Compte, refus | « Plus tard » (jamais « Annuler » ni « Non merci ») |
| Offres depuis un verrou | Titre = ce que l'écran débloque (« Valeur et mise suggérée ») ; « Ouvre : … », « N'ouvre pas cet écran », « Déjà inclus dans votre offre » |
| Après paiement | « Revenir à la course » ; « Ajouter un email de secours » |
| Ajuster | Source « Ajusté sur votre téléphone · terrain souple · 1 non-partant » |
| Pronostic face à l'arrivée | « Notre pronostic du matin, publié avant la course, face à l'arrivée officielle. » · « Un pronostic peut aussi se tromper ; on vous montre les deux. » |

## Component Patterns

| Composant | Comportement |
|---|---|
| `tab-bar` | 3 items icône + libellé ; actif dit par le libellé en `{colors.text}` et un trait supérieur, inactif en `{colors.muted}` ; jamais l'or |
| `race-row` | Heure (gros, chiffres tabulaires), temps restant, nom du prix, « code · hippodrome · discipline · distance · partants », étoile pleine si suivie ; toute la ligne est la cible |
| `countdown` | « dans N min » sous 60 min, sinon « à HH:MM » ; **départ à moins de 15 min : `{colors.text}` en gras, jamais `{colors.gold}`** (décision U-6) |
| `filter-chip` | Sélectionné = fond `{colors.text}`, texte `{colors.bg}` ; aucun or |
| `segmented-tabs` (écran Course) | 3 segments ; actif inversé comme `filter-chip` ; un segment verrouillé porte l'icône cadenas + son nom, reste touchable |
| `rank-row` | Rang, `dossard-badge`, nom, barre de probabilité, probabilité (gros) et cote ; le n°1 a la bordure et la barre `{colors.gold}` (usage déjà permis) ; toucher → détail en accordéon (dans les 3, cote du marché, 5 dernières), un seul ouvert à la fois |
| `value-row` | Dossard, nom, « Modèle X % · marché Y % », value en `{colors.green}` + texte signé, mise en unités |
| `account-sheet` | Étapes numéro (+ case des conditions à l'inscription, bloquante) → code → PIN choisi puis confirmé ; « Plus tard » ; reprend `otp-field` et `pin-pad` |
| `adjust-sheet` | Terrain (puces), niveau, distance, non-partants (cases), « Recalculer » (`cta-primary`) |
| `add-sheet` | « Photo ou PDF d'un programme », « Saisir une course à la main » ; sous Turfiste, mention du palier et toucher → Offres |
| `result-vs-arrival` | Tableau rang / pronostic / arrivée ; chevaux du pronostic arrivés dans les 3 premiers en gras **et** dits par la légende ; aucune couleur de réussite |
| `offer-card` (ajout) | Trois états depuis un verrou : ouvre l'écran (bordure 2px `{colors.text}`), n'ouvre pas, déjà inclus (non sélectionnable) |

## State Patterns

| Surface | État | Rendu |
|---|---|---|
| Course · Classement | Visiteur | Carte d'invitation (Voice and Tone) + « Voir d'abord la course d'hier » ; partants lisibles |
| | Gratuit, pronostic du matin publié | Classement du matin ; aperçu de l'instantané plus récent |
| | Gratuit, pas encore publié | « Pronostic du matin publié à 8 h 00 » (FR-53), jamais de chiffre inventé |
| | Turfiste/Expert, sans pronostic publié | Moteur local aux réglages par défaut, source « Moteur de scoring — pas de pronostic publié pour cette course » |
| | Ajusté | Source « Ajusté sur votre téléphone · … » ; non-partants grisés dans Partants avec « · non-partant » |
| | Hors ligne | Dernier jeu en cache avec son heure ; Ajuster fonctionne |
| Course · Valeur | Sous Turfiste | Bascule visible avec cadenas ; toucher → verrou |
| | Aucun cheval à value | « Aucun cheval n'est plus probable que sa cote ne le dit. » |
| Course · Paris | Sous Expert | `locked-feature` « Paris combinés et Multi — palier Expert » |
| Suivies | Vide (compte) | « Touchez l'étoile d'une course pour la retrouver ici. » |
| Courses | Programme vide | « Aucune course pour ce jour. » + Rafraîchir ; jamais d'erreur technique brute |
| | Erreur réseau sans cache | « Programme indisponible hors connexion. » + Réessayer |
| Feuille Compte | Interrompue (« Plus tard », retour) | Rien n'est créé ; l'intention en attente est abandonnée |

## Interaction Primitives

- **Intention en attente.** Toute action qui demande un compte (voir un pronostic du jour, suivre, ajouter une course, toucher un verrou) mémorise écran + action, ouvre la feuille Compte, puis rejoue l'action à la fin : la course affiche son classement, la course est suivie, ou Offres s'ouvre sur ce qui débloque l'écran. Un verrou touché par un visiteur passe donc par le compte, puis par Offres.
- **Retour à l'origine après paiement.** « Revenir à la course » rouvre l'écran d'origine sur ce qui vient d'être débloqué (onglet Valeur, Paris ou feuille Ajuster). Le contenu se met à jour sans redémarrage.
- **Ouverture d'une course = classement déjà calculé.** Aucun bouton « Calculer » sur le parcours principal ; un recalcul vient seulement d'« Ajuster » ou d'une correction dans Partants.
- **Rafraîchissement** : tirer pour rafraîchir sur Courses et sur l'écran Course ; jamais en arrière-plan.

## Accessibility Floor

Hérite de l'ancienne spine (cibles ≥ 48dp, texte ≥ 4.5:1, rien porté par la couleur seule, chiffres non tronqués à 200 %). Ajouts :
- Onglet actif annoncé « Courses, onglet, 1 sur 3, sélectionné ».
- Un segment verrouillé est lu « Paris, verrouillé, palier Expert ».
- La feuille Compte prend le focus sur son titre ; sa raison est lue juste après.
- `rank-row` est un bouton qui annonce « déplié » ou « replié ».

## Typographie (application de UX-DR31)

Police système (DESIGN.md). Cinq tailles seulement `[ASSUMPTION: dérivées de la maquette, à confirmer à la story 13.1]` : **24** titre d'écran et de course · **18** chiffre clé (probabilité, heure) · **15** corps · **13** méta · **12** libellé de section (majuscules). Toute valeur numérique en chiffres tabulaires. Aucune couleur ni taille en dur dans les écrans : tout passe par le thème.

## Key Flows

**F1. Paul découvre, puis crée son compte (UJ-5).**
1. Il ouvre l'app : l'onglet Courses montre les prochains départs, sans rien demander.
2. Il ouvre la course de 15 h et lit les partants.
3. Dans Classement, il touche « Créer mon compte gratuit ».
4. Feuille Compte : numéro, case des conditions → code SMS → PIN choisi puis confirmé.
5. **Climax :** la feuille se ferme sur la même course, classement du matin affiché.
6. Il touche l'aperçu « H-15 · Turfiste » → Offres, pass semaine encadré → MTN MoMo → « Revenir à la course », débloquée → l'app propose l'email de secours.

**F2. Marc ajuste au guichet (UJ-1, UJ-2).**
1. Courses → la course du quinté → classement H-10 aussitôt.
2. « Ajuster » : terrain souple, un non-partant → « Recalculer ».
3. **Climax :** le classement se réordonne sur le téléphone, source « Ajusté sur votre téléphone ».
4. Onglet Paris → Quinté → il note les dossards.

**F3. Un visiteur vérifie avant de croire.**
1. Courses → « Notre pronostic d'hier face à l'arrivée ».
2. **Climax :** il voit le pronostic publié le matin à côté de l'arrivée, sans maquillage.
3. « Voir le pronostic d'aujourd'hui » → feuille Compte → retour sur une course du jour avec son classement.
