# Copie des données SQLite → PostgreSQL (story 7.2-B3)

Outil unique : `python -m app.jobs.migrer_vers_postgresql` (depuis
`backend/`). Il copie une copie consolidée de la base SQLite dans une base
PostgreSQL vide à `head`, prouve que la copie est identique et reprend après
une interruption. Il ne touche jamais au fichier SQLite. La bascule de
production (arrêt des services, démarrage sur PostgreSQL) relève de 7.2-B4 ;
le service `postgres` du compose et `pg_dump` de 7.2-B2.

Voir aussi [postgresql-dev.md](postgresql-dev.md) (rôles, provisionnement,
garde des comptes).

Périmètre : les schémas `comptes` et `audit` n'ont encore aucune table ;
l'outil copie les 7 tables du schéma `courses`. Une future table dans l'un
de ces schémas exigera d'étendre l'outil (il refuse déjà une source dont les
tables ou colonnes diffèrent des modèles).

> **Révision `0006_incident_elargi` exigée (2026-12-27) :**
> `participations.incident` contient 105 316 valeurs plus longues que
> 16 caractères (`DISQUALIFIE_POUR_ALLURE_IRREGULIERE`, 35 ;
> `DISQUALIFIE_POTEAU_GALOP`, 24). SQLite ne contrôle pas la longueur,
> PostgreSQL la refuse. La révision 0006 passe `incident` en `varchar(64)`
> dans `participations` et `performances_historiques` sur PostgreSQL (rien
> sur SQLite). Une cible migrée avant 0006 est refusée (« base pas à
> `head` »). Voir « Résultats de la copie représentative ».

## Comptes et rôles (7.2-B1)

| Utilisateur LOGIN | Membre de | Options | Usage | Copie 7.2-B3 |
|---|---|---|---|---|
| `migration_user` | `role_proprietaire` | INHERIT FALSE, SET TRUE | migrations Alembic, démarrage de l'api | **seul compte accepté** ; `SET ROLE role_proprietaire` |
| `ingestion_user` | `role_ingestion` | INHERIT TRUE, SET FALSE | services `ingestion`, `rebuild` | doit être déconnecté |
| `cotes_user` | `role_cotes` | INHERIT TRUE, SET FALSE | service `cotes` | doit être déconnecté |
| `pronostics_user` | `role_pronostics` | INHERIT TRUE, SET FALSE | service `pronostics` | doit être déconnecté |
| `api_user` | `role_api` | INHERIT TRUE, SET FALSE | service `api` | doit être déconnecté |
| `backoffice_user` | `role_backoffice` | INHERIT TRUE, SET FALSE | back-office | doit être déconnecté |

Tous NOSUPERUSER, NOBYPASSRLS, NOCREATEDB, NOCREATEROLE, `CONNECTION LIMIT
20`. `role_proprietaire` (NOLOGIN) possède tout et reste soumis à la RLS
forcée de `prediction_runs`, `prediction_chevaux` et `cotes_instantanees`,
avec les seules politiques SELECT et INSERT : la copie n'écrit que par
INSERT. Un super-utilisateur, un compte BYPASSRLS ou un compte de service est
refusé.

## Ce que fait l'outil

1. **Source** (refus, code 2, rien n'est écrit) :
   - fichier absent, ou `-wal` non vide à côté, ou `-journal` non vide
     (journal de retour arrière « chaud », transaction inachevée) : le
     message donne la commande `.backup` ;
   - pas de table `alembic_version`, ou révision inconnue du code (0001 à
     `head` acceptées) ;
   - une table ou une colonne qui manque ou qui est en trop par rapport aux
     modèles (le message nomme table et colonne) ; une source d'avant la
     révision 0007 est donc refusée (`performances_historiques_quarantaine`
     absente) : la mettre à `head` d'abord (voir « Ordre de la bascule ») ;
   - avant la première écriture : une valeur que PostgreSQL rejetterait
     (texte plus long que la colonne `varchar(n)` de la cible, caractère
     NUL), nommée par table, colonne et nombre de lignes, jamais par valeur ;
   - avant la première écriture : une ligne dont le parent manque (clé
     étrangère orpheline, par exemple une ligne de `prediction_chevaux` sans
     son run), trouvée par `PRAGMA foreign_key_check` (lecture seule, une
     passe par table copiée) ; le message nomme la table, la table parente et
     le nombre de lignes, jamais les valeurs.

   La source est ouverte en `file:…?mode=ro&immutable=1` : aucune écriture
   possible, ni fichier `-shm`/`-wal` créé à côté. Son empreinte (SHA-256 et
   taille) est écrite dans le journal et recalculée en fin de passe
   (contrôle `source.empreinte_inchangee`).
2. **Cible** (refus, code 2) : URL dans `DATABASE_URL_MIGRATION`, avec le
   pilote psycopg 3 (`postgresql+psycopg://…` exigé, vérifié avant toute
   autre chose ; l'URL n'est jamais citée) ; super-utilisateur ou
   BYPASSRLS ; `SET ROLE role_proprietaire` impossible ; autre copie en
   cours (verrou consultatif) ; base pas à `head` ; session ouverte sur la
   base par l'un des cinq utilisateurs de service, ou toute autre session de
   `migration_user` (l'api migre avec ce compte à son démarrage) ; tables
   non vides sans journal ; journal d'une autre source (empreinte
   différente) ; journal incomplet (une table sans sa ligne) ; lignes
   écrites hors de l'outil (compte de la table ≠ lignes du journal).
3. **Copie**, dans l'ordre des clés étrangères : `courses`, `chevaux`,
   `participations`, `performances_historiques`,
   `performances_historiques_quarantaine` (révision 0007, mêmes contrôles que
   les autres tables), `cotes_instantanees`, puis
   `prediction_runs` avec `prediction_chevaux`. Lots ordonnés par id
   (`--taille-lot`, 20 000 par défaut, 100 000 au plus). Pour les
   pronostics, un lot est une plage d'id de runs, écrite avec **toutes** les
   lignes de chevaux de ces runs dans la même transaction (le scellement de
   la révision 0003 refuse un cheval ajouté à un run déjà validé). Les ids
   sont copiés tels quels. Lecture par les modèles SQLAlchemy (instants UTC
   conscients, booléens, dates), écriture par `COPY` dans une table
   temporaire puis `INSERT … SELECT` : PostgreSQL refuse `COPY FROM` sur une
   table sous RLS, et l'INSERT passe par les politiques, les clés étrangères
   et le trigger de scellement comme toute écriture.
4. **Journal** `migration_donnees.journal_import` (créé par l'outil sous
   `role_proprietaire`, gardé après la copie comme preuve, exclu d'Alembic) :
   une ligne par table avec `dernier_id`, `lignes_copiees`, `statut`
   (`a_copier`, `en_cours`, `termine`), `empreinte_source` et les horodatages.
   Chaque lot et sa ligne de journal sont validés dans la même transaction.
5. **Séquences** remises à `max(id)` (`is_called` faux pour une table vide) ;
   une séquence déjà prête n'est pas réécrite.
6. **Contrôles** (aussi seuls avec `--verifier`, sans aucune écriture).

## Prérequis

- Serveur PostgreSQL 16 ou plus récent (essais sur 17), provisionné
  (`scripts/provisionner_postgresql.py`, voir postgresql-dev.md) ; base vide
  migrée à `head` par `migration_user` (démarrage de l'api ou `alembic
  upgrade head` avec `DATABASE_URL=$DATABASE_URL_MIGRATION`).
- Tous les services arrêtés (aucune session de `*_user` sur la base).
- Place disque : la copie consolidée (1,9 Go aujourd'hui) plus la base
  PostgreSQL (du même ordre, index compris). La copie SQLite d'origine et
  ses sauvegardes restent en place.

## Copie consolidée

La base vivante est en WAL : le fichier seul n'est pas cohérent. En faire une
copie par l'API de sauvegarde, services arrêtés ou non (elle est cohérente
même pendant une écriture) :

```sh
sqlite3 /chemin/hippique.db ".backup /chemin/copie-b3.db"
```

Sans le binaire `sqlite3` :

```sh
python -c "import sqlite3,sys,pathlib; s=sqlite3.connect(pathlib.Path(sys.argv[1]).resolve().as_uri()+'?mode=ro', uri=True); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()" /chemin/hippique.db /chemin/copie-b3.db
```

Pour la bascule (7.2-B4), la copie est faite **après** l'arrêt des
écrivains SQLite, sinon les lignes écrites ensuite manqueraient.

## Exécution

Depuis `backend/`, seule l'URL de `migration_user` est lue dans le fichier
du provisionnement (jamais affichée, les cinq autres ne sont pas chargées) :

```sh
export DATABASE_URL_MIGRATION="$(grep '^DATABASE_URL_MIGRATION=' ../.env.postgresql | cut -d= -f2-)"
python -m app.jobs.migrer_vers_postgresql --source /chemin/copie-b3.db
```

PowerShell (rien n'est affiché) :

```powershell
$env:DATABASE_URL_MIGRATION = (Select-String -Path ..\.env.postgresql -Pattern '^DATABASE_URL_MIGRATION=' |
    Select-Object -First 1).Line -replace '^DATABASE_URL_MIGRATION=', ''
python -m app.jobs.migrer_vers_postgresql --source C:\chemin\copie-b3.db
Remove-Item Env:DATABASE_URL_MIGRATION
```

Mémoire : garder `--taille-lot` par défaut (20 000). Pour les pronostics,
un lot de 20 000 runs porte environ 250 000 lignes de chevaux, toutes en
mémoire le temps du lot ; augmenter la taille multiplie la mémoire, à éviter
sur le VPS de 2 Go.

Journal de progression (stderr) : une ligne par lot (table, ids, lignes,
durée), jamais d'URL avec mot de passe ni de contenu de ligne. Rapport
(stdout) : une ligne par contrôle.

| Code | Sens |
|---|---|
| 0 | copie (ou reprise) terminée, tous les contrôles OK |
| 1 | un contrôle échoue, la copie s'est interrompue (relancer), ou un refus survient après le début des écritures de cette passe |
| 2 | refusé avant toute écriture **de cette passe** (message : raison et correction). Une relance peut refuser ainsi après qu'une passe précédente a écrit (lignes écrites hors de l'outil, autre source…) : rien n'est écrit par la passe refusée |

## Lire le rapport

```
OK    courses.lignes : 67037
ECHEC courses.empreinte : source 449d14cf… / cible 0b7e21aa…, premier écart à l'id 5
```

| Contrôle | Compare |
|---|---|
| `journal` | toutes les tables `termine` |
| `<table>.lignes`, `<table>.somme_id` | `count(*)` et `sum(id)` des deux côtés |
| `<table>.empreinte` | SHA-256 de toutes les lignes dans l'ordre des id, chaque valeur normalisée de la même façon des deux côtés (instants en UTC ISO 8601, flottants par `repr`, dates ISO) ; en cas d'écart, le premier id qui diffère |
| `agregat.courses_par_date` | nombre de courses par date |
| `agregat.participations_rang_et_cote_direct` | `sum(rang_arrivee)` et nombre de `cote_direct` non nulles |
| `agregat.performances_somme_rang` | `sum(rang)` des performances |
| `agregat.runs_par_variante_statut` | runs par variante et statut |
| `agregat.chevaux_par_run` | lignes de chevaux par run |
| `agregat.somme_probabilite_par_variante` | `sum(probabilite)` par variante (somme exacte `math.fsum`, arrondie à 6 décimales) |
| `agregat.instantanes_par_cible` | instantanés de cotes par `cible_minutes` |
| `<table>.structure` | chaque index (et son `WHERE` s'il est partiel), contrainte unique, contrainte CHECK et clé étrangère des modèles présent dans PostgreSQL |
| `structure.contraintes_validees` | aucune clé étrangère ni CHECK `NOT VALID` |
| `<table>.sequence` | la prochaine valeur dépasse `max(id)` |
| `source.empreinte_inchangee` | SHA-256 du fichier source identique avant et après |

## Ordre de la bascule (7.2-B4)

Jour de course = date civile à Paris (correctif du 2026-12-26) : l'historique
écrit pendant que l'ingestion tournait dans un conteneur en UTC est daté de
la veille, et doit être corrigé **dans SQLite, avant la copie**. Dans
l'ordre :

1. Arrêter tous les écrivains SQLite (api, scheduler, cotes, pronostics).
2. Mettre la base SQLite à `head` (démarrage de l'api avec la nouvelle image,
   `--sans-serveur`, ou `alembic upgrade head`) : la révision
   `0007_quarantaine_historique` crée la table de quarantaine.
3. Simuler la correction, lire le rapport (comptes, répartition par année,
   exemples), puis l'appliquer :

   ```sh
   DATABASE_URL=sqlite:////chemin/hippique.db python -m app.jobs.corriger_dates_historique
   DATABASE_URL=sqlite:////chemin/hippique.db python -m app.jobs.corriger_dates_historique --appliquer
   ```

   La correction tourne **sur SQLite, avant la copie B3**, écrivains arrêtés
   (elle prend en plus le verrou d'écriture de SQLite pendant toute
   l'opération). Une ligne n'est « décalée » que si la même course existe le
   lendemain (même cheval, même hippodrome, même discipline — connue des
   deux côtés, une discipline absente ne prouve rien —, même distance quand
   les deux sont connues) et aucune ce jour-là. Elle est alors :
   - **doublon** s'il y a exactement une ligne jumelle le lendemain, de même
     discipline et distance, et non décalée elle-même : la ligne datée de la
     veille part en quarantaine (`performances_historiques_quarantaine`,
     `id_conservee` = la jumelle). Un rang ou un nombre de partants différent
     n'empêche pas la quarantaine, il est seulement compté dans le rapport ;
   - **à redater** s'il n'y a aucune jumelle : `date_course` + 1 jour ;
   - **conflit** sinon (course du lendemain ou jumelle d'un autre contenu,
     discipline absente, plusieurs jumelles, chaîne J/J+1/J+2 : toutes ses
     lignes) : comptée, citée en exemple avec son motif, laissée telle
     quelle.

   Le rapport donne les comptes, la répartition par année et jusqu'à 5
   exemples par catégorie (doublons, doublons avec écart de rang ou de
   partants, à redater, conflits par motif, invérifiables), répartis sur les
   années.

   `--appliquer` écrit d'abord une **sauvegarde dédiée**
   `hippique.db.avant-correction-dates-<horodatage UTC>.bak` à côté de la
   base (API backup de SQLite) : aucune rotation, aucune autre sauvegarde
   supprimée ; refus avant toute écriture si le disque n'a pas 1,2 × la
   taille de la base (+ WAL) de libre. Le chemin de la sauvegarde est
   journalisé, que la correction réussisse ou échoue. Puis la correction se
   fait en une transaction, vérifiée avant validation (historique +
   quarantaine = total d'avant, quarantaine augmentée exactement des
   doublons, lignes correctes augmentées exactement des redatées,
   invérifiables et conflits inchangés, aucun décalage prouvé restant, la
   ligne gardée de chaque doublon de cette correction existe) ; sinon tout
   est annulé, le rapport de l'analyse est affiché et le journal dit « base
   inchangée (transaction annulée) », avec « sauvegarde conservée :
   <chemin> » si la sauvegarde avait été écrite. Base SQLite verrouillée
   (« database is locked ») : arrêter les écrivains puis relancer. Une relance ne trouve plus
   rien et n'écrit rien (ni correction ni sauvegarde). Les lignes
   invérifiables (aucune course du cheval à cet hippodrome ni ce jour-là ni
   le lendemain) et les conflits restent tels quels : les redater ou les
   redemander est une décision à part.

   Codes de sortie : **0** simulation faite, correction validée ou rien à
   corriger ; **1** correction refusée ou en échec (vérification, disque,
   SQLite, sauvegarde déjà présente…) : base inchangée, transaction
   annulée ; **3** base pas à `head`, ou (PostgreSQL) compte refusé par la
   garde des comptes (dès la simulation) ou compte sans `role_ingestion`.

   Chemin PostgreSQL : le même job fonctionne sur une base déjà migrée
   (connexion avec un compte membre de `role_ingestion`, jamais un
   superutilisateur ni le propriétaire ; transaction `SERIALIZABLE`, pas de
   sauvegarde par le job : faire un `pg_dump` avant, ce que rappelle un
   avertissement dans le journal et le rapport ; un échec de sérialisation
   se relance). Il n'est pas le chemin
   prévu de la bascule, seulement un recours si une base a été copiée sans
   correction.
4. Faire la copie consolidée (ci-dessus).
5. Lancer la copie vers PostgreSQL (ci-dessous) et la procédure de
   validation.

Sur une copie neuve de la copie représentative (2026-12-27, 827 170 lignes
d'historique, règle durcie : même discipline et même distance) : 29 809
décalages prouvés, dont 24 229 doublons mis en quarantaine (6 170 avec un
rang ou un nombre de partants différent du jumeau, information seule) et
5 580 lignes redatées ; 2 conflits laissés tels quels (course du lendemain
de distance différente, LYON-PARILLY 2026-06-21) ; 37 599 invérifiables.
Simulation 45 s, application 98 s, relance 42 s. Après correction : 802 941
lignes d'historique + 24 229 en quarantaine = 827 170, correctes 759 760 →
765 340 (+ 5 580), relance à 0 décalage à corriger (les 2 conflits restent
comptés) et aucune nouvelle sauvegarde. Sauvegarde dédiée unique à côté de
la base, aucune autre supprimée. Des 26 409 paires « même cheval, même
hippodrome, jours J et J+1 » d'avant, 2 180 restent : 2 173 dont la ligne
du jour J est invérifiable (aucune course connue ce jour-là ni le
lendemain), 5 dont la ligne du jour J a sa course ce jour-là, et les 2
conflits. Rejoué sur une nouvelle copie neuve après la deuxième revue
(discipline exigée des deux côtés, chaîne entière en conflit, exemples par
catégorie) : comptes identiques (ces règles ne font changer de catégorie
aucune ligne réelle), simulation 49 s, application 94 s, relance
41 s, une seule sauvegarde dédiée.

## Procédure de validation

1. Lancer la copie ; exiger N/N contrôles OK (50 depuis la table de
   quarantaine de la révision 0007, 45 avant) et le code
   0, aucune ligne `ECHEC`.
2. Relancer `--verifier` séparément ; exiger le code 0.
3. Comparer les comptes du rapport à ceux de la copie SQLite
   (`SELECT count(*) FROM <table>` dans `sqlite3`), et les noter dans le
   tableau des résultats ci-dessous.
4. Garder le rapport et le journal (`SELECT * FROM
   migration_donnees.journal_import ORDER BY ordre`) comme preuve.
5. Ne supprimer ni la base SQLite ni la copie consolidée ni ses sauvegardes
   tant que le propriétaire n'a pas validé la bascule.

## Reprise après interruption

Relancer **la même commande, avec la même source**. Les lots validés ne sont
pas recopiés : chaque table marquée `termine` est ignorée, la table en cours
reprend après son `dernier_id`, et pour les pronostics après le dernier run
copié (le lot interrompu, runs et chevaux, a été annulé en entier). Si tout
est déjà copié, seuls les séquences (si besoin) et les contrôles tournent.

- **Autre source** (empreinte différente) : refus, code 2. Pour recommencer
  avec une nouvelle copie consolidée, repartir d'une base neuve : supprimer
  et recréer la base PostgreSQL vide (administrateur), la migrer à `head`,
  relancer. L'outil ne vide jamais une table (ni TRUNCATE ni DELETE) et ne
  supprime pas son journal (« Ask First »).
- **Lignes écrites hors de l'outil** pendant une copie inachevée, ou
  **journal incomplet** (ligne d'une table supprimée) : refus, code 2 ;
  même remède (base neuve).
- **Code 1 sur un contrôle** : ne pas basculer. Lire la ligne `ECHEC`
  (table, contrôle, premier id en écart), corriger la cause, repartir d'une
  base neuve.

## Retour arrière

La copie n'écrit que dans PostgreSQL. Tant que les services tournent sur
SQLite, il n'y a rien à défaire : supprimer la base PostgreSQL de test si
besoin. Après la bascule (7.2-B4), revenir à SQLite consiste à arrêter les
services, remettre leurs `DATABASE_URL` sur le fichier SQLite gardé (jamais
modifié par l'outil) et les redémarrer ; les écritures faites entre-temps
dans PostgreSQL ne sont pas reportées dans SQLite (procédure détaillée en
7.2-B4).

## Résultats de la copie représentative

Machine de développement (Windows 11, PostgreSQL 17 dans Docker `pg-test-p4`,
port 55432), 2026-12-26/27. Source : copie de production (révision
`0001_baseline`, WAL), consolidée par l'API backup :
`sha256:1260f221…e2e51e`, 1 899 941 888 octets.

**Base à `head` d'alors, 0005 (`hippique_b3`) : refus, code 2, en 14 s**,
avant toute écriture : `participations.incident : 105316 ligne(s) plus
longues que varchar(16) dans la cible`. C'est ce constat qui a conduit à la
révision 0006.

**Essai antérieur, remplacé par la copie à `head` exacte ci-dessous : base
à `head` (0005) puis `participations.incident` élargi à la main en
`varchar(64)`** (`hippique_b3_elargie`, superutilisateur, base jetable),
avant que la révision 0006 existe ; ce n'était pas une base à `head`
exacte. Il a servi à prouver l'interruption et la reprise :

| Table | Lignes source | Lignes cible | max(id) | Durée de copie |
|---|---|---|---|---|
| courses | 67 037 | 67 037 | 67 037 | 2 s |
| chevaux | 66 386 | 66 386 | 66 386 | 1 s |
| participations | 808 897 | 808 897 | 808 897 | 112 s |
| performances_historiques | 827 170 | 827 170 | 827 213 | 49 s |
| cotes_instantanees | 28 094 | 28 094 | 28 094 | 2 s |
| prediction_runs | 93 775 | 93 775 | 93 775 | } 59 s (5 lots, ~13 s chacun) |
| prediction_chevaux | 1 142 314 | 1 142 314 | 1 142 314 | } |

- Passe 1 : vérifications 9 s, copie jusqu'au 3ᵉ lot de pronostics, puis
  processus **tué** (`Stop-Process -Force`) pendant ce lot : journal à
  `prediction_runs.dernier_id = 40000`, 40 000 runs et 489 910 lignes de
  chevaux en base, aucune ligne du lot tué.
- Passe 2 (même commande) : reprise après le run 40 000, copie terminée en
  32 s, séquences remises, **45/45 contrôles OK**, code 0, 218 s au total
  (dont ~3 min de contrôles).
- `--verifier` seul : **45/45 OK**, code 0, 177 s.
- Copie complète sans interruption estimée : ~4 min de copie + ~3 min de
  contrôles. Fichier source et dossier inchangés (aucun `-shm`/`-wal` créé).
- Les deux bases de cette mesure ont été supprimées ensuite (elles gardaient
  des droits CONNECT des utilisateurs de service, qui empêchent un `DROP
  ROLE` dans `tests/test_postgresql_comptes.py`).

**Base exactement à `head` (`0006_incident_elargi`), 2026-12-27**
(`hippique_b3_head`, provisionnée par le script, migrée par `migration_user`,
aucune modification à la main) : copie d'une traite, sans interruption.

- Vérifications 6 s, copie 170 s (courses 1 s, chevaux 1 s, participations
  62 s, performances 38 s, cotes 2 s, pronostics 59 s), séquences, puis
  contrôles ~190 s : **45/45 contrôles OK, code 0, 366 s au total**.
- `--verifier` seul : **45/45 OK**, code 0, 190 s.
- Comptes cible identiques à la source (tableau ci-dessus). Codes d'incident
  longs copiés tels quels : `DISQUALIFIE_POUR_ALLURE_IRREGULIERE` 105 139,
  `DISQUALIFIE_POTEAU_GALOP` 177.
- Empreinte du fichier source identique avant et après ; `-wal` toujours vide.
- Relancé le même jour après les correctifs de revue (nouveaux refus de la
  source, dont `PRAGMA foreign_key_check`) sur une base neuve : vérifications
  12 s, **45/45 OK, code 0, 356 s** ; `--verifier` 45/45 en 187 s ; empreinte
  de la source inchangée.
- Base supprimée après chaque mesure (même raison que plus haut).

**Base à `head` (`0007_quarantaine_historique`), historique corrigé,
2026-12-27** (`hippique_dates_paris`, provisionnée par le script, migrée par
`migration_user`) : source = copie de travail de la copie représentative,
mise à `head` puis corrigée par `corriger_dates_historique --appliquer`
(`sha256:a8102c17…9283d6`, 1 902 772 224 octets).

- `performances_historiques` 802 939 lignes, `performances_historiques_quarantaine`
  24 231 lignes (copiée en 0,8 s) ; **50/50 contrôles OK, code 0, 387 s au
  total** ; `--verifier` seul **50/50 OK**, code 0, 180 s.
- Empreinte de la source identique avant et après ; base supprimée ensuite.

**Même essai après la revue (règle durcie, sauvegarde dédiée), 2026-12-27**
(`hippique_dates_paris_v2`, provisionnée par le script, migrée par
`migration_user`) : source = copie neuve de la copie représentative, mise à
`head` puis corrigée (`sha256:ef4759a0…fba8c2b`, 1 902 772 224 octets).

- `performances_historiques` 802 941 lignes, `performances_historiques_quarantaine`
  24 229 lignes ; **50/50 contrôles OK, code 0, 360 s au total** ;
  `--verifier` seul **50/50 OK**, code 0, 190 s.
- Empreinte de la source identique avant et après ; base supprimée ensuite.

**Même essai après la deuxième revue, 2026-12-27** (`hippique_dates_paris_v3`,
même procédure, nouvelle copie neuve corrigée, `sha256:682b080f…`) :
802 941 + 24 229 lignes ; **50/50 contrôles OK, code 0, 371 s** ;
`--verifier` seul **50/50**, code 0, 194 s ; `alembic check` sans
différence ; empreinte de la source inchangée ; base supprimée ensuite.

Gabarit pour la copie sur la vraie cible :

| Date | Source (empreinte, taille) | Cible (hôte/base) | Révision | Durée copie | Durée contrôles | Contrôles OK | Code |
|---|---|---|---|---|---|---|---|
| 2026-12-27 (essai) | `sha256:1260f221…e2e51e`, 1 899 941 888 o | pg-test-p4 / hippique_b3_head | 0006_incident_elargi | 170 s | 190 s | 45/45 | 0 |
| 2026-12-27 (essai, après revue) | idem | pg-test-p4 / hippique_b3_head | 0006_incident_elargi | ~170 s | ~185 s | 45/45 | 0 |
| 2026-12-27 (essai, historique corrigé) | `sha256:a8102c17…9283d6`, 1 902 772 224 o | pg-test-p4 / hippique_dates_paris | 0007_quarantaine_historique | ~200 s | ~185 s | 50/50 | 0 |
| 2026-12-27 (essai, historique corrigé, après revue) | `sha256:ef4759a0…fba8c2b`, 1 902 772 224 o | pg-test-p4 / hippique_dates_paris_v2 | 0007_quarantaine_historique | ~170 s | ~190 s | 50/50 | 0 |
| | | | | | | /50 | |
