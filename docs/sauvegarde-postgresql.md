# Sauvegarde PostgreSQL chiffrée et restauration vérifiée (story 7.2-B2a)

Une sauvegarde quotidienne de la base PostgreSQL, chiffrée par `age` vers une
clé publique, copiée hors de l'hôte (stockage objet compatible S3, par
`rclone`), avec rétention ; et un outil de restauration, lancé **hors du VPS**
avec la clé privée hors ligne, qui restaure dans une instance isolée et
prouve la sauvegarde par ses contrôles.

- Job : `python -m app.jobs.sauvegarder_postgresql` (`backend/app/jobs/sauvegarder_postgresql.py`).
- Restauration : `python -m app.jobs.restaurer_postgresql` (`backend/app/jobs/restaurer_postgresql.py`).
- Image : `backend/Dockerfile.sauvegarde` (code de l'application, `postgresql-client-17`,
  `age`, `rclone`, versions épinglées ; base `python:3.12-slim-trixie`,
  **amd64 seulement** : arm64 est en deferred-work).
- Planification (story 7.2-B2b) : service `sauvegarde` du compose PostgreSQL,
  boucle `python -m app.jobs.sauvegarde_quotidienne` (section « Planification »).

## Objectifs

| | Valeur | Commentaire |
|---|---|---|
| RPO | 24 h | un dump par jour ; descendre plus bas demanderait l'archivage des WAL (hors périmètre) |
| RTO visé | < 1 h | pour le volume actuel ; mesuré sur l'essai représentatif (plus bas) |
| Rétention | 7 jours, 4 semaines, 6 mois | décision du propriétaire, 2026-12-27 ; localement et à distance |
| Preuve | restauration mensuelle hors de l'hôte | l'hôte ne peut prouver que l'intégrité du transfert |

## Compte de sauvegarde

`scripts/provisionner_postgresql.py` crée, en plus des six utilisateurs de
7.2-B1, `sauvegarde_user` et écrit `DATABASE_URL_SAUVEGARDE` dans le même
fichier `.env.*` (ignoré par git, mode 0600) :

- membre du seul rôle prédéfini `pg_read_all_data` (INHERIT TRUE, SET FALSE) :
  lecture de toutes les tables et séquences, aucune écriture ;
- **BYPASSRLS** : sous FORCE RLS (révision 0005), `pg_dump` doit voir toutes
  les lignes ou échouer ; un dump filtré par les politiques serait incomplet
  sans le dire ;
- NOSUPERUSER, NOCREATEDB, NOCREATEROLE, `CONNECTION LIMIT 2` (la connexion
  qui exporte l'instantané et celle de `pg_dump`) ; il ne possède rien ;
- la garde des comptes (`verifier_compte_service`) le refuse (BYPASSRLS) : il
  ne peut pas servir un service.

## Clés (une fois, hors ligne)

Sur un poste hors ligne de confiance, jamais sur le VPS :

```sh
age-keygen -o prediction-sauvegarde.age          # clé privée (AGE-SECRET-KEY-1…)
age-keygen -y prediction-sauvegarde.age > prediction-sauvegarde.pub   # clé publique (age1…)
```

- **Clé publique** (`.pub`) : seule à aller sur l'hôte, dans un fichier
  monté en lecture seule et désigné par `SAUVEGARDE_CLE_PUBLIQUE_FICHIER`. Le
  job refuse un fichier qui contient une clé privée.
- **Clé privée** : jamais sur le VPS, dans Git, un compose, une image ou un
  journal. Deux copies hors ligne (par exemple deux clés USB chiffrées gardées
  en deux lieux) et une copie dans le gestionnaire de mots de passe du
  propriétaire. Vérifier les copies à chaque restauration mensuelle.
- **Perte de la clé privée** : les sauvegardes existantes sont illisibles.
  Générer aussitôt une nouvelle paire, remplacer la clé publique sur l'hôte,
  lancer une sauvegarde et la restaurer ; garder l'ancienne clé publique en
  mémoire (empreinte `destinataire` des manifestes) pour savoir quelles
  sauvegardes sont perdues.
- **Fuite de la clé privée** : même procédure ; puis supprimer les
  anciennes sauvegardes distantes une fois la nouvelle restaurée.
- Le manifeste garde l'empreinte de la clé publique (`destinataire`,
  `sha256:…`), jamais la clé.

## Configuration (variables seulement)

Des fichiers ignorés par git, chargés dans l'environnement du job (story
7.2-B2b : `env_file` du service `sauvegarde`, `secrets/postgresql/sauvegarde.env`
pour l'URL, `secrets/sauvegarde/rclone.env` pour rclone et
`SAUVEGARDE_DISTANT`). Noms seulement ici, jamais de valeur :

| Variable | Rôle |
|---|---|
| `DATABASE_URL_SAUVEGARDE` | URL de `sauvegarde_user` (fichier du provisionnement) ; seules options d'URL admises : `sslmode`, `sslrootcert` (transmises à `pg_dump` par `PGSSLMODE`/`PGSSLROOTCERT`, toute autre est refusée) |
| `SAUVEGARDE_CLE_PUBLIQUE_FICHIER` | chemin du fichier de la clé publique age (UTF-8, BOM toléré) |
| `SAUVEGARDE_DOSSIER` | dossier local des sauvegardes (défaut `/sauvegardes`), hors du conteneur `postgres` |
| `SAUVEGARDE_DISTANT` | chemin rclone `remote:bucket/dossier` |
| `SAUVEGARDE_DELAI_MAX_S` | durée maximale de `pg_dump \| age` (défaut 7200) ; au-delà, les deux processus sont arrêtés, code 1 |
| `SAUVEGARDE_ESPACE_MINIMAL_OCTETS` | espace libre exigé avant la première sauvegarde locale (défaut 1 Gio) ; ensuite 2 × la taille de la dernière |
| `RCLONE_CONFIG_<REMOTE>_TYPE`, `_PROVIDER`, `_ENDPOINT`, `_ACCESS_KEY_ID`, `_SECRET_ACCESS_KEY`, `_REGION`, `_NO_CHECK_BUCKET` | identifiants rclone, par l'environnement seulement (aucun `rclone.conf`) |
| `SAUVEGARDE_HEURE` | heure UTC de la sauvegarde quotidienne, 0 à 23 (défaut 2 ; boucle 7.2-B2b, interpolée par le compose) |
| `SAUVEGARDE_REESSAI_S` | délai entre deux essais après un échec, jusqu'à minuit UTC, 60 à 86 400 (défaut 3600 ; boucle 7.2-B2b) |

Chaque sous-processus reçoit un environnement minimal : `pg_dump` les seules
variables libpq tirées de l'URL (et PATH, HOME, LANG) ; `rclone` les seules
`RCLONE_*` (et PATH, HOME, LANG) ; `age` PATH, HOME, LANG. Ni
`DATABASE_URL_*` chez rclone, ni identifiant rclone chez `pg_dump`.

Le fournisseur du stockage objet est un choix du propriétaire (« Ask First »),
pas encore fait. Lui créer une clé d'accès limitée au seul bucket.

**Verrouillage d'objet (object lock) et rétention** : le job applique la
rétention distante en supprimant les fichiers (`rclone deletefile`), ce qui
est incompatible avec un bucket à verrouillage d'objet. Deux modes :

- *rétention par le job* (défaut) : pas de verrouillage d'objet sur le bucket ;
- *rétention par le bucket* : lancer le job avec `--sans-retention-distante`
  (il ne supprime plus rien au distant) et confier la durée de conservation à
  la règle de cycle de vie du bucket (par exemple 190 jours), avec le
  verrouillage d'objet si le fournisseur le permet. La rétention locale reste
  celle du job. Ce mode protège mieux contre un hôte compromis (les
  identifiants rclone ne peuvent plus effacer l'historique).

### Dossier de l'hôte

Le conteneur tourne en uid 10001 (`sauvegarde`). Le dossier de l'hôte monté
sur `/sauvegardes` doit lui appartenir et être fermé aux autres :

```sh
sudo install -d -o 10001 -m 0700 /srv/sauvegardes
```

Avec le compose PostgreSQL (7.2-B2b), `/sauvegardes` est le volume nommé
`hippique_sauvegardes` : un volume neuf reprend le dossier de l'image
(uid 10001, 0700), rien à préparer.

## Planification (story 7.2-B2b)

Service `sauvegarde` de `docker-compose.postgresql.yml`
(`python -m app.jobs.sauvegarde_quotidienne`) : une boucle dans le conteneur,
ni cron de l'hôte (configuration non versionnée), ni Ofelia (socket Docker,
équivalent root sur l'hôte).

- Le job ci-dessous est lancé en sous-processus **une fois par jour UTC, à
  `SAUVEGARDE_HEURE`** (défaut 2 h UTC : après les courses du soir, avant
  l'ingestion de 6 h UTC). Changer l'heure est « Ask First ».
- **Faite = copie hors de l'hôte vérifiée** (correctif P13) : le job écrit
  le marqueur `/sauvegardes/.derniere-copie-distante.json`
  (`{"instant": "<UTC>Z", "fichier": "<dump>", "sha256": "<hex>"}`, écriture
  atomique, mode 0600) dès que la paire de **sa** passe est vérifiée au
  distant, avant le rattrapage et la rétention : une passe manuelle compte
  aussi. La boucle prend la date UTC de `instant` comme dernière réussite,
  jamais le manifeste local (écrit avant la copie distante). Marqueur absent,
  illisible, invalide ou daté après aujourd'hui (horloge décalée, fichier
  restauré : signalé) : aucune réussite. La boucle ne lit jamais le distant.
- **Rattrapage** : après l'heure, sans marqueur du jour, la sauvegarde part
  aussitôt au démarrage ; avec, la boucle attend le lendemain.
- **Le marqueur est relu à chaque tour** (lecture locale, au plus toutes
  les 60 s) : une passe manuelle
  (`$DC run --rm sauvegarde python -m app.jobs.sauvegarder_postgresql`)
  faite pendant que la boucle attend un nouvel essai compte aussitôt
  (nouvel essai annulé, `.dernier-echec` retiré, prochaine passe le
  lendemain).
- **Après chaque job**, quel que soit son code, la boucle regarde si
  **ce job** a écrit le marqueur (`instant` ≥ l'instant du lancement) :
  alors la sauvegarde du jour de `instant` est faite, même si minuit est
  passé pendant le job (lancé à 23:50, fini à 00:05 : prochaine passe à
  02:00, pas aussitôt), et un code ≠ 0 dû au rattrapage ou à la rétention
  ne refait pas de dump. Sinon c'est un échec, même avec un code 0.
- **Échec** : nouvel essai toutes les `SAUVEGARDE_REESSAI_S` (défaut
  3600 s) jusqu'à minuit UTC, puis l'heure normale du lendemain. L'instant
  de l'échec est écrit (atomiquement) dans `/sauvegardes/.dernier-echec`,
  relu au démarrage : **un échec persisté retarde le nouvel essai de
  `SAUVEGARDE_REESSAI_S` même à travers un redémarrage** (échec il y a
  20 min : nouvel essai 40 min après le redémarrage) ; pour sauvegarder tout
  de suite, lancer une passe manuelle (ci-dessus). Un échec daté de plus de
  60 s dans le futur (horloge reculée, fichier restauré) est ignoré et
  signalé ; un échec d'un jour UTC précédent est ignoré et retiré. Le
  fichier est retiré dès que le marqueur est du jour. Si `.dernier-echec`
  ne peut être écrit ou retiré, l'erreur est journalisée et la boucle
  continue (nouvel essai gardé en mémoire). Un échec d'écriture du
  marqueur par le job est un échec (étape « marqueur », code 1 ; copies
  locale et distante gardées).
- Dossier `SAUVEGARDE_DOSSIER` absent ou illisible : ERREUR qui le nomme
  (une fois tant que rien ne change), aucune réussite comptée.
- Les deux fichiers cachés ne sont ni des sauvegardes ni des moitiés de
  paire : la rétention, les orphelines et le rattrapage les ignorent. Leurs
  temporaires (`.<marqueur>.*.tmp`, écriture interrompue) sont supprimés au
  début de la passe suivante, sous le verrou.
- **Durabilité** : les écritures sont synchronisées (fsync du fichier),
  mais le renommage ne l'est pas au niveau du dossier. Une panne de l'hôte
  juste après peut seulement faire perdre le nouveau marqueur : c'est le
  côté sûr (au pire une sauvegarde de plus).
- **Battement** à chaque tour (au plus 60 s, pendant l'attente comme pendant
  le job) ; healthcheck `--age-max 7200`. Seule une boucle **bloquée** (plus
  de battement) rend le conteneur `unhealthy`. Une sauvegarde **en échec ne
  le rend pas** `unhealthy` : la boucle continue de battre et réessaie ;
  l'échec n'est visible que dans les journaux (pas d'alerte :
  deferred-work).
- **Dépendance** : `sauvegarde` n'attend que `postgres` sain, pas l'api. Sur
  un volume neuf, le premier rattrapage peut donc partir avant que l'api
  ait migré la base. S'il échoue (base pas encore prête), il réessaie 1 h
  plus tard : c'est attendu. S'il réussit sur une base vide, c'est la
  sauvegarde du jour ; la suivante part le lendemain à l'heure.
- **Arrêt** : `init: true` relaie SIGTERM à la boucle, qui envoie SIGINT au
  job en cours (verrou libéré, `pg_dump | age` arrêtés ; `.partiel`
  nettoyés à la passe suivante), puis kill après 15 s.
- Décisions : `prochaine_action(maintenant, reussie_le, heure, echec_le,
  reessai_s)`, fonction pure testée (`tests/test_sauvegarde_quotidienne.py`).

```sh
docker compose logs sauvegarde                        # « Sauvegarde du <jour> réussie »
docker compose exec sauvegarde ls -la /sauvegardes    # paires .dump.age + .json, marqueurs cachés
docker compose exec sauvegarde cat /sauvegardes/.derniere-copie-distante.json   # dernière copie distante vérifiée
docker compose exec sauvegarde cat /sauvegardes/.dernier-echec   # échec persisté (absent : aucun)
```

Service arrêté : lire le volume en lecture seule par un conteneur jetable
(aucune écriture, aucun service touché ; `<projet>` = nom du projet compose,
`<image de sauvegarde>` = l'image du service `sauvegarde`, uid 10001 propriétaire du volume) :

```sh
docker run --rm -v <projet>_hippique_sauvegardes:/sauvegardes:ro --entrypoint sh <image de sauvegarde> \
    -c 'ls -la /sauvegardes; cat /sauvegardes/.derniere-copie-distante.json /sauvegardes/.dernier-echec 2>/dev/null'
```

Clé publique : `secrets/sauvegarde/sauvegarde.pub` (mode 0644, lisible par
l'uid 10001), montée en lecture seule sur `/cles/sauvegarde.pub` ; un
fichier absent fait échouer le démarrage du service (jamais de dossier créé
à sa place).

## Le job

```sh
docker build -f backend/Dockerfile.sauvegarde --build-arg GIT_COMMIT=$(git rev-parse --short HEAD) \
    -t prediction-hyppique-sauvegarde backend
docker run --rm --env-file /chemin/.env.sauvegarde \
    -v /srv/sauvegardes:/sauvegardes -v /chemin/prediction-sauvegarde.pub:/cles/sauvegarde.pub:ro \
    -e SAUVEGARDE_CLE_PUBLIQUE_FICHIER=/cles/sauvegarde.pub prediction-hyppique-sauvegarde
```

Étapes, journalisées (étape, durée, taille, empreinte ; jamais d'URL avec
mot de passe, de clé ni d'identifiant rclone) :

0. Verrou exclusif du dossier : fichier `.sauvegarde.verrou` créé
   atomiquement (pid, heure UTC), retiré à la fin. Une seconde passe sur le
   même dossier est refusée (code 1, message qui nomme le fichier). Un verrou
   de plus de 12 h est signalé comme périmé mais jamais retiré
   automatiquement : vérifier qu'aucune sauvegarde ne tourne (`docker ps`),
   puis le supprimer à la main. Puis nettoyage des `.partiel` d'une passe
   interrompue, et garde d'espace disque : refus, sans rien écrire, si
   l'espace libre est sous 2 × la taille de la dernière sauvegarde locale
   (ou `SAUVEGARDE_ESPACE_MINIMAL_OCTETS` s'il n'y en a pas).
1. Transaction REPEATABLE READ en lecture seule, instantané exporté
   (`pg_export_snapshot`). Dans cet instantané : lignes par table (toutes les
   tables hors catalogue, journal d'import compris), révision Alembic,
   empreintes des agrégats métier de 7.2-B3 (si la base est à head) et des
   colonnes (type, longueur, nullabilité, défaut).
2. `pg_dump --format=custom --compress=zstd:6 --snapshot=…` (le même instant)
   chiffré à la volée par `age -R <clé publique>` dans
   `prediction_<UTC>.dump.age.partiel`, mode 0600. Le code et le message
   d'`age` sont lus en premier (si age s'arrête, `pg_dump` reçoit SIGPIPE :
   conséquence, pas cause) ; les deux sont journalisés. Au-delà de
   `SAUVEGARDE_DELAI_MAX_S`, ou sur toute erreur, les deux processus sont
   arrêtés et attendus.
3. En-tête age et taille vérifiés, SHA-256 calculé, manifeste
   `prediction_<UTC>.json` (heure UTC, taille, SHA-256, version du serveur et
   de `pg_dump`, commit de l'outil `outil_commit` — `GIT_COMMIT` de l'image,
   sinon `inconnu` —, révision, lignes par table, empreintes, empreintes des
   clés publiques), puis renommages. Si le renommage du manifeste échoue, le
   dump renommé est retiré : la passe ne laisse jamais de moitié de paire. Un
   `.partiel` n'est jamais une sauvegarde ; il est supprimé à la passe
   suivante. Une sauvegarde est complète quand son dump ET son manifeste
   existent.
4. `rclone copyto` du dump, SHA-256 recalculé sur la copie distante relue
   (`rclone cat`), **puis seulement** le manifeste, vérifié de même. Sur tout
   écart ou échec, la moitié de paire que la passe vient d'écrire au distant
   est retirée (`rclone deletefile`), code 1, aucune rétention. Une fois les
   deux vérifiés, le marqueur `.derniere-copie-distante.json` est écrit
   (correctif P13, voir « Planification ») ; s'il ne peut l'être : code 1,
   étape « marqueur », aucune rétention.
5. Rattrapage : les sauvegardes locales complètes gardées par la rétention
   qui manquent au distant (copie d'une passe précédente en échec) y sont
   copiées et vérifiées de même (après contrôle de leur SHA-256 local contre
   leur manifeste).
6. Rétention, localement puis à distance (sauf `--sans-retention-distante`),
   **seulement après** ces vérifications ; la sauvegarde qui vient d'être
   vérifiée n'est jamais supprimée. Les moitiés de paire orphelines (dump sans
   manifeste ou l'inverse) plus anciennes que la plus ancienne sauvegarde
   complète gardée sont supprimées aussi, et journalisées.

Sans la clé privée, l'hôte prouve seulement que le fichier est écrit et
transféré intact ; seule une restauration prouve qu'il est valable. Le
SHA-256 du manifeste protège contre une **corruption accidentelle** (disque,
transfert, stockage), pas contre quelqu'un qui a un accès en écriture au
bucket : il peut remplacer dump et manifeste ensemble. L'authenticité
(signature par une clé hors ligne) est en deferred-work.

Code 0 si tout est fait, 1 sinon : verrou présent, espace insuffisant, dump
en échec (rien d'écrit, rien de supprimé), copie distante ou rattrapage en
échec (copie locale gardée, aucune rétention), rétention en échec.

### Rétention

`a_conserver(liste, aujourd_hui)` (fonction pure, testée) garde :

- la plus récente sauvegarde de chacun des **7 jours** les plus récents qui en ont une ;
- pour chacune des **4 semaines ISO** les plus récentes, celle du dimanche
  (la plus récente), sinon la plus récente de la semaine ;
- pour chacun des **6 mois** les plus récents, celle du 1er du mois, sinon la
  plus récente du mois.

Jours, semaines et mois sont ceux qui ont une sauvegarde : un arrêt de
plusieurs jours ne fait rien perdre. Dates UTC ; une semaine ISO peut
chevaucher deux années (semaine 53 de 2026 : du 28 décembre au 3 janvier).
Une sauvegarde datée dans le futur (horloge décalée) est gardée.

```sh
python -m app.jobs.sauvegarder_postgresql --simulation   # affiche ce qui serait supprimé ; ne sauvegarde ni ne supprime rien
```

## Restauration (hors du VPS, au moins une fois par mois)

Sur le poste du propriétaire, avec l'image de sauvegarde, la clé privée hors
ligne et une instance PostgreSQL 17 jetable :

```sh
docker network create restauration
docker run -d --name pg-restauration --network restauration -e POSTGRES_PASSWORD=<jetable> postgres:17
docker run --rm --network restauration --env-file /chemin/.env.rclone \
    -v /chemin/prediction-sauvegarde.age:/cles/cle.age:ro -v "$PWD":/rapports \
    -e PGPASSWORD=<jetable> prediction-hyppique-sauvegarde \
    python -m app.jobs.restaurer_postgresql \
      --fichier distant:bucket/prediction/prediction_<UTC>.dump.age \
      --cle-privee /cles/cle.age \
      --cible postgresql://postgres@pg-restauration:5432/restauration_<date> --hote-isole-confirme \
      --rapport /rapports/restauration_<date>.txt
```

- `--fichier` : chemin local ou rclone ; le manifeste est pris à côté.
- `--cle-privee` : lue par `age -d -i`, jamais copiée.
- `--cible` : super-utilisateur de l'instance isolée et nom de la base à
  créer. Refus (code 2), avant toute écriture :
  - si l'hôte n'est ni `127.0.0.1`, ni `localhost`, ni `::1` sans
    `--hote-isole-confirme` ;
  - **toujours** si l'instance contient déjà une base autre que
    `postgres`/`template0`/`template1`, ou un utilisateur LOGIN de
    l'application (`migration_user`, `…_user`, `sauvegarde_user`) : un tunnel
    SSH vers la production (127.0.0.1 local) est ainsi refusé. Restaurer
    seulement dans une instance neuve et jetable ;
  - si la base existe déjà. Jamais la production.
- `--comparer <url>` : compare aussi l'empreinte de chaque ligne (7.2-B3) avec
  une base source **au repos** (par exemple la base d'origine d'un essai) ;
  sur une base vivante, les lignes écrites depuis le dump diffèrent.

Étapes avant toute écriture :

1. manifeste validé : objet JSON, `format` = 1 exactement, champs présents et
   typés (`sha256` 64 hexadécimaux, `taille` entier, `revision` texte,
   `lignes` et `agregats` objets, `colonnes`…), sinon refus (code 2) qui nomme
   le champ ;
2. révision du manifeste **égale à head de ce code**, sinon refus (code 2) :
   la matrice des droits, les politiques et les agrégats vérifiés sont figés
   à head ; restaurer avec le code de cette révision (`outil_commit` du
   manifeste : `git checkout <commit>` puis reconstruire l'image) ;
3. version majeure du serveur cible au moins celle du manifeste, sinon refus
   (code 2) ;
4. SHA-256 et taille contre le manifeste (un fichier corrompu est refusé,
   code 1) ;
5. clé publique dérivée de la clé privée (`age-keygen -y`) comparée à
   l'empreinte du manifeste : une mauvaise clé est refusée (code 1) avant
   tout déchiffrement ;
6. déchiffrement dans un dossier temporaire 0700 (supprimé à la fin),
   `pg_restore --list`.

Puis
les six rôles NOLOGIN (`creer_roles`, sans utilisateur LOGIN ni mot de passe),
la base `OWNER role_proprietaire` fermée à PUBLIC, `pg_restore
--single-transaction --exit-on-error`.

Contrôles, une ligne de rapport chacun :

| Contrôle | Vérifie |
|---|---|
| `lignes` | lignes de chaque table égales au manifeste, aucune table en plus ou en moins |
| `revision` | révision Alembic égale au manifeste |
| `structure.colonnes` | types, longueurs, nullabilité et défauts égaux au manifeste |
| `proprietaire` | toute relation, fonction et schéma hors catalogue, et la base, à `role_proprietaire` |
| `droits.tables_et_sequences` | droits exacts des cinq rôles sur les 8 tables de `courses` et leurs séquences (matrice 0002, 0007) ; rien pour PUBLIC ni pour un autre rôle |
| `droits.quarantaine_sans_update_delete` | ni UPDATE, ni DELETE, ni TRUNCATE sur la quarantaine, propriétaire compris |
| `droits.schemas_et_version` | USAGE sur `courses` aux cinq rôles, rien sur `comptes` et `audit`, SELECT sur `alembic_version` |
| `droits.par_defaut` | droits par défaut de `role_proprietaire` dans `courses` (0002) |
| `rls.active_et_forcee` | RLS active et forcée sur `prediction_runs`, `prediction_chevaux`, `cotes_instantanees`, et seulement elles |
| `rls.politiques` | les 16 politiques attendues (nom, commande, rôles) |
| `scellement.trigger` | trigger `pronostic_scelle` présent et actif |
| `scellement.insertion_refusee` | un INSERT d'un cheval dans un run restauré est refusé par `pronostic_scelle` lui-même (23514 **et** message du trigger ; une autre violation CHECK ne suffit pas), puis annulé |
| `<table>.structure`, `structure.contraintes_validees`, `<table>.sequence` | index, uniques, checks, clés étrangères validées, séquences (7.2-B3) |
| `agregat.*` | empreintes des agrégats métier égales au manifeste (7.2-B3) |
| `<table>.empreinte` | avec `--comparer` : empreinte de chaque ligne égale à la source |

Le rapport est **toujours** écrit (stdout et `--rapport`), succès, échec ou
refus : étape en échec, durées des étapes terminées, et **RTO** mesuré du
début du téléchargement (ou de la lecture du fichier local) au dernier
contrôle, ou jusqu'à l'échec. Code 0 si tout concorde, 1 sinon (y compris un
rapport impossible à écrire), 2 refus. La base restaurée reste pour
inspection : la supprimer ensuite (`DROP DATABASE`), et supprimer le
conteneur jetable (après un échec de `pg_restore`, jeter toute l'instance :
rôles et base partielle restent).

## Essai représentatif (2026-12-27)

Sur ce PC (Docker Desktop, Windows), jamais sur le VPS ni sur la production :

- **Source** : copie de production à head, dates corrigées (`hippique.db`,
  1,9 Go), chargée par l'outil 7.2-B3 dans une base neuve provisionnée de
  `pg-test-p4` (PostgreSQL 17.12) : 50/50 contrôles OK, 424 s.
- **Stockage distant** : un point S3 local et isolé. MinIO était prévu, mais
  ses images officielles ne sont plus téléchargeables (`minio/minio` absent
  de Docker Hub, `quay.io/minio/minio` exige une connexion) ; l'essai a donc
  utilisé `rclone serve s3` (le même rclone épinglé, protocole S3), dans un
  conteneur jetable sur un réseau Docker dédié. Avec un serveur qui refuse
  `CreateBucket` sur un bucket existant, poser
  `RCLONE_CONFIG_<REMOTE>_NO_CHECK_BUCKET=true` (utile aussi avec une clé
  limitée au bucket).
- **Restauration** : dans un conteneur `postgres:17` jetable, avec la clé
  privée générée pour l'essai (hors du dépôt) ; la première base restaurée
  est supprimée avant la restauration avec `--comparer` (l'outil refuse une
  instance qui contient déjà une base).

Mesures du 2026-12-27 après la boucle de revue 1 (image `trixie`, commit
`c13fe39`). Chaque durée est mesurée par l'outil et écrite dans son journal
ou son rapport :

| Mesure | Valeur | Ce que couvre la durée |
|---|---|---|
| Tables, lignes sauvegardées | 10 tables, 3 033 682 lignes (révision `0007_quarantaine_historique`) | |
| Taille du `.dump.age` (zstd:6, chiffré) | 195 653 599 octets (187 Mio) | |
| Lecture de l'état | 7,8 s | dans l'instantané : comptes de lignes, empreintes des agrégats et des colonnes |
| `pg_dump \| age` | 143,8 s | de l'export au dernier octet chiffré écrit sur disque (fsync compris) |
| Dump (étape) | 151,8 s | lecture de l'état + `pg_dump \| age` + ouverture et fermeture de la transaction |
| Copie distante vérifiée | 2,6 s (dump) puis 0,1 s (manifeste) | `rclone copyto` + relecture complète par `rclone cat` et SHA-256 |
| Sauvegarde complète (job) | 155,2 s, code 0 | du verrou à la fin de la rétention (157 s vus de l'hôte, démarrage du conteneur compris) |
| Téléchargement | 0,7 s | `rclone copyto` du manifeste et du dump (point S3 local : réseau non représentatif) |
| Empreinte + clé + déchiffrement | 0,9 s | SHA-256 contre le manifeste, `age-keygen -y`, `age -d` |
| `pg_restore --single-transaction` | 40,6 s | création des rôles et de la base comprise |
| Contrôles | 7,0 s | les 36 contrôles du rapport |
| **RTO mesuré** | **49,2 s** (36/36 contrôles OK, code 0) ; objectif < 1 h tenu | du début du téléchargement au dernier contrôle |
| Avec `--comparer` | 44/44 OK, RTO 337,9 s (dont contrôles 305,1 s) | ajoute l'empreinte de chacune des 3 millions de lignes, lues dans la source et la base restaurée |

Le chargement de la source par l'outil 7.2-B3 a pris 424 s (50/50 contrôles
OK). Le RTO réel ajoute le téléchargement depuis le fournisseur choisi
(environ 187 Mio aujourd'hui) et la mise en route de l'instance.

Lignes par table du manifeste : `courses` 67 037, `chevaux` 66 386,
`participations` 808 897, `performances_historiques` 802 941,
`performances_historiques_quarantaine` 24 229, `cotes_instantanees` 28 094,
`prediction_runs` 93 775, `prediction_chevaux` 1 142 314, plus
`public.alembic_version` et `migration_donnees.journal_import`.

Aucun mot de passe, clé ni identifiant rclone dans les journaux de l'essai ni
dans les rapports (recherche des valeurs elles-mêmes), ni dans le dépôt
(`git grep`).

Les tests d'intégration tournent dans l'image contre `pg-test-p4`, ce point
S3 et une instance `postgres:17` jetable pour les restaurations
(`TEST_RESTAURATION_URL` ; la restauration refuse l'instance de
`pg-test-p4`, qui contient des bases et les utilisateurs de l'application) :
`tests/test_sauvegarde_postgresql.py` (36), `tests/test_sauvegarde_retention.py`
(49), `tests/test_postgresql_comptes.py` (41) : 126 passés, 0 ignoré.
Commande (depuis le dossier qui contient les fichiers d'environnement rclone
et de l'instance jetable, `PGPASSWORD` ; `git` et `pytest` installés dans le
conteneur de test seulement) :

```sh
docker run --rm --network <réseau du point S3 et de l'instance> --add-host host.docker.internal:host-gateway \
  --env-file .env.rclone --env-file .env.pgjetable -e TEST_SAUVEGARDE_DISTANT=<remote>:sauvegardes \
  -e TEST_RESTAURATION_URL=postgresql://postgres@<instance jetable>:5432/postgres \
  -e TEST_POSTGRES_URL=postgresql+psycopg://postgres:test@host.docker.internal:55432/postgres \
  -v "$PWD/backend:/src" -w /src --user root prediction-hyppique-sauvegarde \
  sh -c "apt-get update -qq && apt-get install -y -qq git && pip install -q pytest && \
         su sauvegarde -s /bin/sh -c 'python -m pytest -q -rs tests/test_sauvegarde_postgresql.py \
           tests/test_sauvegarde_retention.py tests/test_postgresql_comptes.py'"
```

## Risques et limites

- **L'hôte ne prouve pas la validité** : sans la clé privée, il prouve
  l'intégrité du fichier écrit et transféré, pas qu'il se restaure. D'où la
  restauration mensuelle hors de l'hôte, à noter (date, sauvegarde, rapport).
- **RPO de 24 h** : une panne du disque juste avant le dump perd la journée.
- **Instantané et rétention en UTC** : la sauvegarde de 01:30 heure de Paris
  porte la date UTC de la veille en hiver.
- **Compte BYPASSRLS** : `sauvegarde_user` lit tout ; son mot de passe ne sort
  pas du fichier `.env.*` du provisionnement, et la garde des comptes
  l'empêche de servir un service.
- **Identifiants rclone sur l'hôte** : ils permettent de supprimer les copies
  distantes. Préférer une clé limitée au bucket ; pour s'en protéger, le mode
  *rétention par le bucket* (`--sans-retention-distante` + cycle de vie +
  verrouillage d'objet), voir Configuration.
- **Authenticité** : le SHA-256 du manifeste ne détecte que la corruption
  accidentelle ; un accès en écriture au bucket permet de remplacer la paire.
  Signature hors ligne : deferred-work.
- **Pas d'alerte** : un échec du job n'est visible que dans ses journaux
  (le conteneur reste `healthy`) ; seul un blocage de la boucle le rend
  `unhealthy` (7.2-B2b) ;
  surveillance de fraîcheur et alerte : deferred-work.

## Image : versions épinglées et mise à jour

- `postgresql-client-17` : version exacte `PG_CLIENT_VERSION`. Le dépôt PGDG
  principal ne garde que la dernière mineure ; les précédentes passent sur
  `apt-archive.postgresql.org` (`trixie-pgdg-archive`), déclaré aussi dans
  l'image : la version épinglée reste donc installable. La clé PGDG est
  vérifiée par son empreinte (`B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8`)
  avant usage. Quand une nouvelle mineure sort (et que le serveur y passe) :
  `apt-cache madison postgresql-client-17` dans l'image de base, changer
  `PG_CLIENT_VERSION`, reconstruire, relancer les tests de l'image et une
  restauration.
- `age`, `rclone` : archives officielles vérifiées par SHA-256 épinglé ;
  changer version et somme ensemble.
- Base `python:3.12-slim-trixie` : la construction échoue si le codename
  n'est plus `trixie` (paquets `pgdg13`).
- **Journal d'import** `migration_donnees.journal_import` (7.2-B3) : présent
  dans chaque dump tant qu'il n'est pas archivé (voir deferred-work).
- **`--comparer` contre une base vivante** : les écarts sont attendus pour
  les lignes écrites après le dump.
