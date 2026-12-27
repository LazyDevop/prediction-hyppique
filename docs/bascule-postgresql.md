# Dossier de bascule SQLite → PostgreSQL 17 (story 7.2-B4, Phase 10)

**Statut : préparation seulement.** Rien n'a été exécuté sur le VPS ni sur
la base de production. La bascule de production exige l'autorisation
explicite du propriétaire, donnée au moment de la fenêtre.

Voir aussi : [migration-sqlite-postgresql.md](migration-sqlite-postgresql.md)
(copie B3, correction des dates), [sauvegarde-postgresql.md](sauvegarde-postgresql.md)
(sauvegarde B2a), [postgresql-dev.md](postgresql-dev.md) (rôles, provisionnement).

## 1. Préconditions (état au 2026-12-27)

| # | Précondition | État |
|---|---|---|
| P1 | Code 7.2 fusionné dans `main` (7.2-C, B1, B3, correctif des dates, B2a) | **Non** : PR #2 à #6 ouvertes, non fusionnées |
| P2 | Service `postgres` dans le compose, une `DATABASE_URL` par service, limites mémoire, healthchecks (B2b) | **Fait dans la branche B2b**, non fusionné : `docker-compose.postgresql.yml` ; essai `b2b-essai` : tous les services sains, chacun avec son utilisateur ([postgresql-dev.md](postgresql-dev.md)) |
| P3 | Arrêt propre des services (SIGTERM) | **Fait dans la branche B2b**, non fusionné : `init: true` partout ; essai : `docker compose stop` en 2,7 s, code 143, aucun 137 |
| P4 | Ressources du VPS vérifiées (RAM, disque, version Docker) | **Non** : sortie du script d'audit en lecture seule pas encore reçue |
| P5 | Fournisseur de stockage objet choisi, identifiants posés, paire de clés `age` générée hors ligne | **Non** |
| P6 | Sauvegarde et restauration démontrées | Oui (PC) : 36/36 contrôles, RTO 49 à 59 s |
| P7 | Copie B3 et correction des dates démontrées sur la copie représentative | Oui (PC) : 50/50 contrôles, correction 29 809 décalages |
| P8 | Répétition complète bout à bout | Oui (PC, ce document §2) |
| P9 | Nouvelle image déployée d'abord **sur SQLite** (changement séparé, avant la fenêtre) | Non fait ; recommandé (§3, étape 0) |
| P10 | PostgreSQL non publié sur Internet (Docker contourne ufw) | **Fait dans la branche B2b** : aucun `ports:` sur `postgres` (vérifié par `tests/test_compose.py` et `docker port` à l'essai) ; à recontrôler par `ss -ltn` sur le VPS |
| P11 | Mode maintenance | **Absent** de l'application : la fenêtre arrête l'api entière (voir §3, étape 2) |

## 2. Répétition (PC de développement, 2026-12-27)

Environnement : Windows 11 + Docker Desktop, projet Docker isolé
`repetition-bascule`, **réseau interne sans Internet** (aucun appel PMU,
vérifié par les erreurs DNS), image `fd035d5` (`backend/Dockerfile`),
PostgreSQL 17 réglé pour 2 Go (`shared_buffers=256MB`, `work_mem=8MB`,
`max_connections=60`, limite mémoire 768 Mo), un utilisateur LOGIN par
service. Source : copie représentative de la production
(`sha256:1260f221…e2e51e`, 1 899 941 888 octets, révision 0001), chargée dans
un volume nommé comme `hippique_data`. Copie de référence inchangée après la
répétition.

### Durées

| Étape | Durée | Commentaire |
|---|---|---|
| Déploiement préalable : nouvelle image sur SQLite, 0001 → 0007 | 12 s (migration 8 s) | hors fenêtre ; lignes par table inchangées |
| Préparation PostgreSQL : provisionnement + base vide à `head` | 5 s | hors fenêtre |
| **Fenêtre** : arrêt des écrivains | 31 s | 30 s perdues (SIGTERM ignoré, P3) |
| Sauvegarde SQLite finale (API backup) + `integrity_check` | 44 s | |
| Correction des dates : simulation | 16 s | comptes identiques aux essais précédents |
| Correction des dates : application | 38 s | 24 229 en quarantaine, 5 580 redatées, 2 conflits |
| Copie consolidée | 25 s | |
| Copie B3 + 50 contrôles | 391 s | 50/50, code 0 |
| Démarrage progressif sur PostgreSQL (api, puis ingestion, cotes, pronostics) | 50 s | api saine en 4 s |
| **Interruption totale** | **596 s (≈ 10 min)** | ≈ 9,5 min une fois P3 corrigé |
| Sauvegarde B2a de la base basculée (services en marche) | 36 s | 195,6 Mo chiffrés, copie distante vérifiée |
| Restauration dans une instance jetable | RTO 59,4 s | 36/36 contrôles |
| Retour arrière vers SQLite | 38 s | ≈ 8 s une fois P3 corrigé |

Estimation sur le VPS (1 vCPU, disque inconnu) : 1,5 à 3 fois plus lent,
soit **15 à 30 min d'interruption**. Prévoir une fenêtre de **60 min**.

### Volumes et données

- Lignes après bascule : courses 67 037, chevaux 66 386, participations
  808 897, historique 802 941 + 24 229 en quarantaine (= 827 170), cotes
  28 094, runs 93 775, lignes de runs 1 142 314. Aucun écart (50 contrôles B3).
- Base PostgreSQL : 1 847 Mo. Sur le disque du VPS, pendant la fenêtre :
  base SQLite (1,9 Go) + sauvegarde finale (1,9 Go) + sauvegarde de la
  correction (1,9 Go) + sauvegarde de la migration au déploiement (1,9 Go) +
  copie consolidée (1,9 Go) + PostgreSQL (1,9 Go) + dump (0,2 Go) :
  **≈ 12 Go libres exigés**.
- Lacunes de données connues, inchangées par la bascule : 37 599 lignes
  d'historique invérifiables et 2 conflits (LYON-PARILLY 2026-06-21), laissés
  tels quels. Les jours sans service pendant la fenêtre (ingestion, cotes,
  pronostics) ne sont pas rattrapés pour les cotes et les pronostics (données
  datées) ; les courses et résultats le sont par l'ingestion suivante.

### Comportement des services

- Chaque service se connecte avec son utilisateur (`ingestion_user`,
  `cotes_user`, `pronostics_user`, `api_user`) ; aucun refus de la garde des
  comptes ; seules erreurs : DNS (réseau isolé, voulu).
- **47 réponses de l'api identiques octet pour octet** entre SQLite et
  PostgreSQL (même image, même base corrigée) : listes de courses sur 6 dates
  de 2021 à 2026, partants, pronostics publiés, tableau de bord. Sans secret :
  401.
- Latence : partants et listes équivalents ou plus rapides sur PostgreSQL ;
  **tableau de bord 40 à 85 % plus lent** (5,6 à 7,2 s contre 3,1 à 5,1 s).
  Non bloquant (outil interne), à optimiser ensuite.
- Écritures réelles après bascule : course + 3 partants (`ingestion_user`),
  pronostic de l'app par `POST /pronostics` (201, `api_user`, RLS et
  scellement actifs).
- Mémoire mesurée : postgres 556 Mo (après la copie), pronostics 347 à 414 Mo
  (CPU ≈ 90 % au démarrage), api 128 à 152 Mo, ingestion 57 à 62 Mo, cotes
  49 à 54 Mo ; **≈ 1,2 Go pour les conteneurs**, plus Traefik et le système :
  **serré sur 2 Go** (à vérifier sur le VPS, P4).

### Risques relevés

| Risque | Gravité | Parade |
|---|---|---|
| SIGTERM ignoré : services tués (137) au milieu d'une écriture | Moyenne | `init: true` (B2b) ; les transactions protègent la cohérence, mais un lot en cours est perdu |
| Mémoire du VPS (2 Go) : OOM pendant la copie B3 ou en régime | Haute | limites par service, `--taille-lot` par défaut, mesurer P4 avant ; à défaut, VPS 4 Go |
| `GET /courses/{id}/partants` peut **écrire** (récupération de l'historique manquant) | Moyenne | arrêter l'api entière pendant la fenêtre ; aucun « mode lecture seule » ne suffit |
| UPDATE après bascule non traçables par id (résultats, cotes de participations) | Haute pour le retour arrière | §5 : fenêtre de retour simple avant toute écriture, sinon relance de l'ingestion des jours touchés |
| Port PostgreSQL publié par erreur (Docker contourne ufw) | Haute | aucun `ports:` sur `postgres` en production ; contrôle `ss -ltn` après démarrage |
| Disque plein pendant la fenêtre | Haute | ≈ 12 Go libres vérifiés avant (P4) ; les outils refusent avant d'écrire |
| Construction de l'image lente (10 min sur réseau lent) | Faible | image construite et poussée sur le VPS **avant** la fenêtre |

## 3. Runbook détaillé

Conventions : `$DC` = `docker compose` dans `/opt/prediction-hyppique`.
Le mode est choisi par `COMPOSE_FILE` (jamais `-f`, qui empêcherait le
chargement de l'override du VPS) :

```sh
SQLITE=docker-compose.yml:docker-compose.override.yml
PG=docker-compose.yml:docker-compose.override.yml:docker-compose.postgresql.yml
DC_SQLITE="env COMPOSE_FILE=$SQLITE docker compose"
DC="env COMPOSE_FILE=$PG docker compose"
```

L'override du VPS doit aussi nommer l'image du service `sauvegarde`
(`--no-build`) : à faire en B4. Secrets : `secrets/postgresql/*.env` et
`secrets/sauvegarde/` ([postgresql-dev.md](postgresql-dev.md), « Compose en
mode PostgreSQL »). Chaque étape a un critère de sortie ; un critère non
atteint = **arrêt et retour arrière** (§5). Noter l'heure de chaque étape.

**Étape 0 (J-2 à J-1, hors fenêtre) — déploiement préalable sur SQLite.**
Déployer l'image 7.2 sur SQLite seul (sans PostgreSQL) : l'api migre la base
de 0001 à 0007 (sauvegarde automatique avant). Critère : `/health` 200,
journal « Lignes par table, inchangées », bilans du lendemain normaux. Ce
changement se retire seul (retour à l'image `b957da5` + sauvegarde du
démarrage) et sépare le risque « nouveau code » du risque « nouvelle base ».

**Étape 1 (J-1) — préparation.** Vérifier `docker compose version` :
**2.24.4 ou plus récent** (balises `!override` et `!reset` de la surcouche ;
une version plus ancienne refuse le fichier). Charger les images (backend et
sauvegarde) ; `admin.env` et fichiers d'amorçage (postgresql-dev.md) ;
`$DC up -d --wait postgres` ; provisionner :
`$DC run --rm --user "$(id -u):$(id -g)" provisionnement` (fichiers
`secrets/postgresql/*.env` mode 0600, jamais affichés) ; base vide à `head` :
`$DC run --rm --no-deps api python scripts/demarrer_api.py --sans-serveur`
(migre avec `DATABASE_URL_MIGRATION`). Lecture seule de la révision :
`$DC exec postgres psql -U postgres -d hippique -Atc "SELECT version_num FROM
public.alembic_version"`. Critère : `alembic_version` =
`0007_quarantaine_historique` ; `docker port` du conteneur postgres vide et
`ss -ltn` sans 5432 public ; espace disque ≥ 12 Go. Les services SQLite
(`$DC_SQLITE`) tournent toujours.

**Fenêtre (créneau conseillé : entre 00 h 30 et 05 h, heure de Paris, après
la dernière course, avant l'ingestion de 06 h UTC, hors veille de grosse
réunion).**

1. **Maintenance.** Prévenir les testeurs. Pas de mode maintenance dans
   l'application : l'arrêt de l'api rend l'application indisponible (Traefik
   répond 502/503). Critère : heure T0 notée.
2. **Arrêt des écritures.** `$DC_SQLITE stop api ingestion cotes pronostics rebuild`
   (quelques secondes avec `init: true` ; rebuild : vérifier aussi
   `rebuild_file_terminee`). Critère : `docker ps`
   n'en montre aucun ; `pragma wal_checkpoint(TRUNCATE)` = `(0,0,0)`.
3. **Sauvegarde SQLite finale.** API backup vers
   `hippique.db.finale-avant-bascule.bak`, `integrity_check` = `ok`, SHA-256
   noté. **Jamais supprimée.** Copie hors VPS si possible.
4. **Correction des dates.** Simulation : comptes attendus (sur la copie du
   26/12 : 29 809 / 24 229 / 5 580 / 2 / 37 599 ; en production, plus de
   lignes possibles depuis). Puis `--appliquer` : code 0, relance = 0 à
   corriger.
5. **Export.** Copie consolidée `copie-b3.db` (API backup), SHA-256 noté.
6. **Import PostgreSQL.** `$DC run --rm outils python -m
   app.jobs.migrer_vers_postgresql --source /app/data/copie-b3.db`
   (`migration.env` : `migration_user`). Critère : **50/50 OK, code 0**.
7. **Contrôle des volumes.** Comptes du rapport = comptes de la copie SQLite
   (8 tables). Relever `max(id)` de chaque table : **point de bascule** (base
   du delta, §5).
8. **Relations.** Inclus dans les 50 contrôles : clés étrangères présentes et
   validées, aucun orphelin, séquences > `max(id)`, empreintes de toutes les
   lignes.
9. **Migrations.** `alembic_version` = `head` ; `alembic check` sans
   différence.
10. **Comptes LOGIN.** Chaque service n'a que son URL ; aucun ne se connecte
    en `postgres` ni en `migration_user` (sauf l'api pour migrer) ;
    `pg_stat_activity` par utilisateur.
11. **Reconfiguration.** `COMPOSE_FILE=$PG` dans le `.env` du projet (ou
    `$DC` partout désormais) : chaque service lit son
    `secrets/postgresql/<service>.env` ; `hippique.db` reste dans le volume,
    plus lu par personne (ou renommé `hippique.db.gelee-<date>`).
12. **Démarrage progressif.** `$DC up -d --wait api` (`/health` 200), puis
    `$DC up -d --wait ingestion`, `cotes`, `pronostics`, `rebuild`, à 10 s
    d'intervalle (chacun attend l'api saine ; sur le VPS, `rebuild` est
    dans le profil `rebuild` et ne démarre que s'il est demandé), puis
    `sauvegarde` ; `$DC ps`
    tout `healthy` ; journaux sans refus de la garde des comptes. Heure T1
    notée.
13. **Tests fonctionnels.** Sans secret : 401. Avec le secret : `/health`,
    `/courses?date=<aujourd'hui>`, `?date=<hier>`, partants et pronostic
    publié de 3 courses récentes, tableau de bord ; l'app mobile affiche les
    courses du jour.
14. **Pronostics, historique, instantanés.** Prochain passage des cotes
    (H-60) : lignes `cotes_instantanees` nouvelles ; pronostics ML du matin
    écrits (`prediction_runs` variante `ml`) ; historique d'un partant
    présent ; bilan du lendemain produit.
15. **Sauvegarde B2a** immédiate de la base basculée : le service
    `sauvegarde` la lance seul au démarrage s'il est après 02 h UTC et
    qu'aucun manifeste du jour n'existe ; sinon `$DC run --rm sauvegarde
    python -m app.jobs.sauvegarder_postgresql`. Puis restauration hors VPS
    dans les 24 h (36/36).

## 4. Checklists

### Avant la bascule (toutes cochées, sinon NO-GO)

- [ ] PR #2 à #6 fusionnées ; B2b (compose, URLs par service, `init: true`,
      limites mémoire, healthchecks, aucun port PostgreSQL publié) fusionné.
- [ ] Image construite depuis `main`, présente sur le VPS, étiquetée par commit.
- [ ] Étape 0 faite depuis au moins un jour de courses complet, sans anomalie.
- [ ] Audit VPS en lecture seule reçu : RAM libre ≥ 1,3 Go services arrêtés,
      disque libre ≥ 12 Go, Docker et compose à jour.
- [ ] Fournisseur de stockage objet choisi ; clés `age` générées hors ligne
      (privée en 2 copies hors ligne + gestionnaire de mots de passe) ;
      sauvegarde test faite et restaurée.
- [ ] Répétition rejouée sur la dernière copie de production (comptes de la
      correction des dates notés comme référence).
- [ ] Sauvegardes SQLite historiques recensées, aucune suppression prévue.
- [ ] Créneau choisi (pas de course en cours) ; propriétaire disponible pendant
      la fenêtre et 2 h après ; testeurs prévenus.
- [ ] **Autorisation écrite du propriétaire pour la fenêtre.**

### Après la bascule

- [ ] 50/50 contrôles B3, code 0 ; comptes notés dans
      migration-sqlite-postgresql.md (gabarit).
- [ ] Services `running`, aucun redémarrage en boucle ; aucun refus de garde.
- [ ] Tests fonctionnels (étape 13) OK ; app mobile OK.
- [ ] Port 5432 absent de `ss -ltn` public ; `docker stats` sous les limites.
- [ ] Sauvegarde B2a faite, copie distante vérifiée ; restauration hors VPS
      36/36 sous 24 h.
- [ ] J+1 : ingestion de 06 h UTC, cotes H-60 à H-2, pronostics ML, bilan
      faits ; aucune erreur nouvelle.
- [ ] J+7 : déclarer la bascule validée (fin de la fenêtre de retour) ; ne
      **rien** supprimer côté SQLite avant décision du propriétaire.

## 5. Retour arrière

Principe : **une seule base reçoit les écritures à un instant donné.** Jamais
de double écriture. SQLite n'est pas modifié après l'étape 5 (la copie B3 lit
une copie consolidée, en lecture seule).

| Moment | Écritures dans PostgreSQL ? | Procédure | Perte |
|---|---|---|---|
| R0 : avant l'étape 12 (aucun service sur PostgreSQL) | Non | `$DC stop sauvegarde`, remise en mode SQLite (ci-dessous), `$DC_SQLITE up -d`. Rien à défaire ; supprimer la base PostgreSQL si besoin | Aucune |
| R1 : services démarrés, delta vide | Non (vérifié par `max(id)` = point de bascule et `n_tup_upd` = 0) | `$DC stop api ingestion cotes pronostics rebuild sauvegarde`, remise en mode SQLite (ci-dessous), `$DC_SQLITE up -d` ; 38 s mesurées (≈ 8 s avec `init: true`) | Aucune |
| R2 : écritures faites (fenêtre de retour, jusqu'à J+7) | Oui | ci-dessous | Voir ci-dessous |
| Au-delà de J+7 | Oui, en volume | Pas de retour vers SQLite : restaurer PostgreSQL depuis B2a | — |

**Remise en mode SQLite (tout retour arrière).** Arrêter aussi `sauvegarde`
(le mode SQLite ne le connaît pas : il continuerait seul). Puis **éditer le
`.env` du projet** pour remettre `COMPOSE_FILE=$SQLITE`
(`docker-compose.yml:docker-compose.override.yml`) : sinon un simple
`docker compose …` lancé plus tard, sans `$DC_SQLITE`, repasserait en mode
PostgreSQL. `postgres` peut rester arrêté (`$DC stop postgres`) : ses données
restent dans `hippique_pgdata`.

**R2, en détail** (mesuré en répétition : 8 lignes écrites après bascule,
toutes repérées et exportées, absentes de SQLite après retour) :

1. Arrêter tous les services, `sauvegarde` compris, sauf `postgres`
   (`$DC stop api ingestion cotes pronostics rebuild sauvegarde` ; écritures
   figées dans PostgreSQL).
2. Sauvegarde B2a de PostgreSQL (preuve et point de reprise) :
   `$DC run --rm sauvegarde python -m app.jobs.sauvegarder_postgresql`.
3. **Inventaire du delta** : pour chaque table, lignes `id > point de bascule`
   exportées en CSV (`\copy … to stdout with csv header`) ; `n_tup_upd` et
   `n_tup_del` de `pg_stat_user_tables` pour les modifications.
4. **Insertions** (courses, partants, cotes instantanées, pronostics) :
   rejouables dans SQLite avec les mêmes id si l'id est libre (aucun outil
   PostgreSQL → SQLite n'existe ; à écrire et tester avant d'en avoir
   besoin, sinon accepter la perte). Les pronostics et les instantanés de
   cotes **ne se reconstituent pas** depuis le PMU : ils sont perdus si non
   rejoués.
5. **Modifications** (résultats, cotes de référence/directes, `finalisee`) :
   **non traçables par id.** Remède : relancer l'ingestion des jours écoulés
   depuis T1 sur SQLite (le PMU redonne programmes, partants et résultats).
6. Remise en mode SQLite (`.env` édité, ci-dessus), `$DC_SQLITE up -d` ;
   contrôles fonctionnels (étape 13).
7. Garder la base PostgreSQL (ne pas la supprimer) jusqu'à décision.

Conséquence : **prendre la décision de retour le plus tôt possible.** Point
de contrôle GO/NO-GO à T1 + 30 min (avant le premier passage des cotes du
jour), puis à J+1 après le premier jour de courses complet.

## 6. Critères GO / NO-GO

**GO pour ouvrir la fenêtre** : toutes les cases « Avant la bascule » cochées.

**GO pour continuer, à chaque étape** (sinon retour arrière R0/R1) :

| Étape | NO-GO si |
|---|---|
| 3 | `integrity_check` ≠ `ok`, ou sauvegarde absente |
| 4 | code ≠ 0, ou comptes de la simulation très différents de la référence sans explication |
| 6 | un contrôle `ECHEC`, ou code ≠ 0 |
| 7 | un compte ≠ source |
| 12 | un service refusé par la garde, redémarre en boucle, ou dépasse sa limite mémoire |
| 13 | une réponse en erreur 5xx, une liste de courses vide pour un jour qui en a |
| Durée | fenêtre dépassée de plus de 30 min sans fin prévisible |

**GO pour valider (J+7)** : aucun incident ouvert ; sauvegardes quotidiennes
présentes et une restauration 36/36 ; bilans quotidiens cohérents avec ceux
d'avant la bascule.

## 7. Recommandation (2026-12-27)

**NO-GO aujourd'hui.** La bascule elle-même est prête techniquement. La
répétition l'a menée de bout en bout sans écart de données (50/50 contrôles,
47 réponses de l'api identiques, sauvegarde et restauration 36/36, retour
arrière en 38 s). Mais six préconditions bloquantes manquent :

1. **P1** : le code n'est pas dans `main` (PR #2 à #6).
2. **P2/P3/P10** : B2b est fait dans sa branche (compose PostgreSQL, URLs
   par service, `init: true`, limites mémoire, aucun port publié, essai
   `b2b-essai` réussi) mais pas encore fusionné ; l'override du VPS doit
   encore nommer l'image `sauvegarde`.
3. **P4** : ressources du VPS inconnues ; 1,2 Go mesuré pour les conteneurs
   sur 2 Go au total.
4. **P5** : pas de copie hors VPS possible tant que le fournisseur n'est pas
   choisi. Basculer sans sauvegarde distante revient à garder un seul
   exemplaire des données sur le VPS.
5. **P9** : nouvelle image pas encore éprouvée en production sur SQLite.
6. Outil de rejeu du delta PostgreSQL → SQLite absent : le retour arrière
   R2 perdrait les pronostics et instantanés écrits après bascule. Acceptable
   si le propriétaire l'accepte par écrit ; sinon, à écrire avant.

Passage à **GO** quand 1 à 5 sont levés, le point 6 tranché, et la
répétition rejouée sur une copie de production fraîche.
