# PostgreSQL en développement (stories 7.2-A et 7.2-B1)

Le serveur tourne toujours sur SQLite en production. Depuis la story 7.2-A, le
code et la chaîne Alembic tournent aussi sur PostgreSQL 17, avec trois schémas
(`courses`, `comptes`, `audit`) et un rôle par écrivain (AD-19). Ce document
explique comment lancer la suite de tests contre un PostgreSQL local, et
(story 7.2-B1) comment provisionner les rôles et les utilisateurs LOGIN d'un
serveur. Le service `postgres` du compose vient avec la story 7.2-B2b, la
bascule avec 7.2-B4. La copie des données (7.2-B3) est décrite dans
[migration-sqlite-postgresql.md](migration-sqlite-postgresql.md), la sauvegarde
chiffrée et la restauration vérifiée (7.2-B2a) dans
[sauvegarde-postgresql.md](sauvegarde-postgresql.md).

## Ce qui change selon la base

| | SQLite | PostgreSQL |
|---|---|---|
| Tables de courses | espace de noms unique (`schema_translate_map` : `courses`, `comptes`, `audit` → `None`) | schéma `courses` |
| SQL brut (`text()`) | tables sans schéma | idem, via `search_path=courses,public` |
| `alembic_version` | dans la base | `public.alembic_version` (`version_table_schema` explicite), lisible par les cinq rôles |
| Révision `0002_schemas_roles_droits` | ne fait rien | schémas `comptes` et `audit` (vides), rôles NOLOGIN, droits, RLS |
| Révision `0003_pronostics_scelles` | ne fait rien | trigger `pronostic_scelle` : aucun cheval ajouté à un run déjà validé |
| Sauvegarde avant migration (`demarrer_api.py`) | copie `.bak` | refusée : arrive avec 7.2-B2b (aucune migration sans sauvegarde) |
| Sauvegarde quotidienne (7.2-B2a) | — | `pg_dump` chiffré par `age`, copié par `rclone` ([sauvegarde-postgresql.md](sauvegarde-postgresql.md)) |
| Instants (`InstantUTC`, story 7.2-C) | `DATETIME`, texte UTC naïf inchangé | `timestamptz`, session en `timezone=UTC` ; lus en UTC conscient sur les deux |
| Révision `0004_instants_timestamptz` | ne fait rien | huit colonnes `timestamp` → `timestamptz` (`AT TIME ZONE 'UTC'`) |
| Révision `0005_proprietaire_force_rls` | ne fait rien | RLS sur `cotes_instantanees`, RLS forcée sur les pronostics et les instantanés, propriétaire limité à SELECT et INSERT |
| Révision `0007_quarantaine_historique` | crée `performances_historiques_quarantaine` | idem, à `role_proprietaire` ; SELECT pour les cinq rôles, INSERT pour `role_ingestion` seul, ni UPDATE ni DELETE |
| Migration (`alembic/env.py`) | inchangée | `SET ROLE role_proprietaire` avant toute révision, sinon refus |
| Garde des comptes (`verifier_compte_service`) | rien | au démarrage de chaque service et job, et de l'api avant uvicorn |
| Démarrage de l'api | `DATABASE_URL` seule | migre avec `DATABASE_URL_MIGRATION` (exigée, différente), sert avec `DATABASE_URL` |

Toutes les différences de connexion sont dans `backend/app/data/base_donnees.py`
(`creer_moteur`).

## Lancer un PostgreSQL 17 local

Docker Desktop doit tourner. Le conteneur n'est publié que sur la boucle
locale :

```sh
docker run -d --name pg-test -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 postgres:17
```

Le mot de passe `test` ne vaut que pour ce conteneur local jetable, publié
sur la seule boucle locale : jamais pour une base qui garde des données.

Les anciens conteneurs `prediction-hyppique-*` (politique `unless-stopped`)
restent arrêtés s'ils l'étaient avant l'arrêt de Docker : le vérifier avec
`docker ps` après le démarrage de Docker Desktop.

## Lancer la suite

Depuis `backend/` :

```sh
# SQLite seulement : les tests PostgreSQL sont ignorés, avec leur raison.
python -m pytest -q -rs

# Toute la suite sur PostgreSQL, tests de droits compris.
TEST_POSTGRES_URL=postgresql+psycopg://postgres:test@localhost:55432/postgres python -m pytest -q
```

PowerShell : `$env:TEST_POSTGRES_URL = "postgresql+psycopg://postgres:test@localhost:55432/postgres"`
avant `python -m pytest -q`.

Avec `TEST_POSTGRES_URL`, les aides de `tests/conftest.py`
(`creer_base_migree`, `repository_migre`) rendent une base PostgreSQL neuve,
copiée (`CREATE DATABASE … TEMPLATE`) d'un gabarit migré à `head` une fois
par session. Les bases créées par un test sont supprimées à sa fin, le
gabarit en fin de session. Les tests propres au fichier SQLite (sauvegardes
`.bak`, ancienne mise au format) restent sur SQLite.

L'utilisateur de `TEST_POSTGRES_URL` doit être super-utilisateur : le
`postgres` du conteneur convient. Comme en production, la session de tests
provisionne d'abord les rôles NOLOGIN (`creer_roles` du script de
provisionnement) et chaque base appartient à `role_proprietaire`. Les rôles
(`role_proprietaire`, `role_ingestion`, `role_cotes`, `role_pronostics`,
`role_api`, `role_backoffice`) sont globaux au serveur : ils restent après la
session, sans droit de connexion. `tests/test_postgresql_comptes.py` crée en
plus les sept utilisateurs LOGIN (mots de passe aléatoires, fichier de sortie
dans un dépôt git temporaire), qui restent eux aussi.

Les tests se connectent en super-utilisateur : `tests/conftest.py` pose,
par une fixture de session (variable remise en état à la fin),
`GARDE_COMPTE_POSTGRESQL=desactivee-pour-tests`, qui désactive la garde des
comptes (avec un avertissement), sauf dans les tests qui la vérifient. La
variable n'est prise en compte que si pytest est chargé (`"pytest" in
sys.modules`) et qu'`APP_ENV` ne vaut ni `production` ni `prod` ; sinon elle
est ignorée (erreur journalisée) et la garde s'applique.

## Tests de droits

`tests/test_postgresql_droits.py` reprend la matrice de la spec : un rôle
endossé par `SET ROLE`, puis une écriture permise ou refusée (droit absent ou
politique RLS). Sans `TEST_POSTGRES_URL`, le module est ignoré avec le
message « PostgreSQL non configuré ».

## Règles d'exploitation (audit du 2026-12-26)

Constatées sur PostgreSQL 17, pas seulement lues dans le code :

- **Le propriétaire des tables réécrit un pronostic publié.** Un utilisateur
  de migration non super-utilisateur, propriétaire des tables, a pu faire
  `UPDATE courses.prediction_runs` : la RLS n'est pas forcée et le
  propriétaire y échappe. Corrigé en 7.2-B1 : le propriétaire est le rôle
  NOLOGIN `role_proprietaire`, soumis à la RLS forcée (0005), et la garde
  des comptes refuse qu'un service se connecte en propriétaire ou en
  super-utilisateur (voir « Comptes et propriétaire »).
- **L'utilisateur de migration n'a pas besoin de CREATEROLE** une fois les
  rôles créés (une fois par serveur, par l'administrateur). Depuis 7.2-B1,
  il ne possède rien : il endosse `role_proprietaire`, propriétaire de la
  base et de tous les objets.
- **Un rôle préexistant membre d'un autre rôle arrête la migration**
  (`pg_read_all_data`, rôle d'administration…) : il hériterait de droits hors
  de la matrice.
- **Supprimer une course qui a des pronostics est refusé** (clé étrangère sans
  cascade) : aucun DELETE sur `courses` ne peut emporter un pronostic publié.
- **`role_api` et `role_ingestion` peuvent modifier `courses.heure_depart`**
  (mise à jour du programme) : l'heure de gel des pronostics publiés en
  dépend. À surveiller dans le journal d'audit (7.10).
- **Un pronostic est scellé dès son commit** (révision `0003_pronostics_scelles`). La RLS ne
  vérifiait que la variante du run parent : un rôle pouvait ajouter des
  chevaux à un run déjà publié. Le trigger `pronostic_scelle` refuse toute
  ligne de `prediction_chevaux` dont le run n'a pas été écrit par la
  transaction en cours (SAVEPOINT compris), propriétaire compris. Un run et
  ses chevaux s'écrivent donc toujours en une transaction, comme le fait
  `Repository`.
- **Jamais de downgrade de 0002 ni de 0003 en production** : ils retirent la
  RLS, les droits ou le scellement.

## Comptes et propriétaire (story 7.2-B1)

### Modèle

- `role_proprietaire` (NOLOGIN) possède la base, les schémas, les tables,
  les séquences et les fonctions. Il est soumis à la RLS forcée sur
  `prediction_runs`, `prediction_chevaux` et `cotes_instantanees`, avec les
  seules politiques `proprietaire_lecture` (SELECT) et
  `proprietaire_insertion` (INSERT) : sous ce rôle, un UPDATE ou un DELETE
  de ces tables n'atteint aucune ligne. INSERT reste permis pour la copie
  depuis SQLite (7.2-B3).
- `migration_user` est membre de `role_proprietaire` avec `INHERIT FALSE,
  SET TRUE` : sans `SET ROLE`, il n'a aucun droit. `alembic/env.py` fait
  `SET ROLE role_proprietaire` avant toute révision (et le démarrage de
  l'api avant de lire l'état de la base) ; un utilisateur qui ne peut pas
  l'endosser est refusé, avec un message qui nomme le script. Les droits par
  défaut de 0002 (`ALTER DEFAULT PRIVILEGES`) suivent donc toujours ce même
  rôle.
- Un utilisateur par service, membre de son seul rôle avec `INHERIT TRUE,
  SET FALSE` : `ingestion_user`, `cotes_user`, `pronostics_user`, `api_user`,
  `backoffice_user`. Tous les utilisateurs LOGIN sont NOSUPERUSER,
  NOBYPASSRLS, NOCREATEDB, NOCREATEROLE, `CONNECTION LIMIT 20`.
- `cotes_instantanees` est sous RLS : lecture pour les cinq rôles, insertion
  pour `role_cotes` seul.

Ce que la RLS forcée n'empêche pas : TRUNCATE et `ALTER TABLE … DISABLE /
NO FORCE ROW LEVEL SECURITY` restent des droits du propriétaire, que seule
l'étape de migration endosse. Une révision future qui doit réécrire des
pronostics le fait explicitement (retirer, modifier, remettre).

### Provisionner un serveur (administrateur, une fois)

Depuis `backend/`, avec l'URL d'un super-utilisateur dans
`POSTGRES_ADMIN_URL` (jamais dans un fichier versionné) :

```sh
POSTGRES_ADMIN_URL=postgresql://postgres:<mot de passe>@127.0.0.1:5432/postgres \
python scripts/provisionner_postgresql.py --sortie ../.env.postgresql \
    --hote postgres --port 5432 --base hippique
```

- Vérifie tout d'abord, sans rien changer : cible ignorée par git (`.env.*`)
  et pas un lien symbolique, super-utilisateur, PostgreSQL 16 ou plus
  récent, base absente ou appartenant à `role_proprietaire`, aucun des sept
  utilisateurs membre d'un autre rôle que le sien (à corriger à la main :
  `REVOKE … FROM …`). Un refus ne touche ni au serveur ni au fichier.
- Le fichier de `--sortie` est la référence. Il est écrit (atomiquement,
  mode 0600) AVANT tout changement sur le serveur, avec
  `DATABASE_URL_MIGRATION`, `_INGESTION`, `_COTES`, `_PRONOSTICS`, `_API`,
  `_BACKOFFICE` et (7.2-B2a) `_SAUVEGARDE` ; toute ancienne définition de ces variables (avec
  `export`, espaces ou guillemets) est remplacée, les autres lignes sont
  gardées. `--hote` et `--port` sont ceux que verront les services (le nom
  du service du compose, pas `127.0.0.1`) ; un hôte IPv6 est mis entre
  crochets.
- Puis crée ou ramène aux bons attributs les six rôles NOLOGIN et les sept
  utilisateurs LOGIN (dont `sauvegarde_user` : membre de `pg_read_all_data`,
  BYPASSRLS, `CONNECTION LIMIT 2`, voir
  [sauvegarde-postgresql.md](sauvegarde-postgresql.md)), et réapplique à chacun le vérificateur SCRAM du
  mot de passe du fichier ; crée la base `OWNER role_proprietaire` si elle
  manque ; retire CONNECT et TEMPORARY à PUBLIC, accorde CONNECT aux sept
  utilisateurs. Un échec en cours de route ne perd donc aucun mot de passe :
  la relance applique ceux du fichier (de même pour un utilisateur supprimé à
  la main, recréé avec le mot de passe du fichier).
- Mots de passe : `secrets.token_urlsafe(32)`, transmis au serveur sous forme
  de vérificateur SCRAM seulement ; jamais affichés ni journalisés. En cas
  d'erreur, seuls le type de l'exception et un message sans secret sont
  journalisés (jamais l'URL d'administration).
- Relance : un utilisateur présent dans le fichier garde son mot de passe,
  un absent en reçoit un nouveau ; `--renouveler` les change tous (les
  services doivent alors redémarrer avec le nouveau fichier).
- **Windows** : le mode 0600 n'y est pas appliqué (droits NTFS) ; garder le
  fichier dans le profil de l'utilisateur, jamais dans un dossier partagé.

### Garde des comptes de service

`verifier_compte_service` (`app/data/comptes_postgresql.py`) est appelée par
`migration.base_a_jour_sinon_signaler`, donc par chaque service et job
avant toute écriture, et par `scripts/demarrer_api.py` sur l'URL de l'api
avant uvicorn. Elle refuse, en nommant la raison, un compte :

- super-utilisateur, BYPASSRLS, CREATEROLE ou CREATEDB (utilisateur de
  session ou courant) ;
- membre de `role_proprietaire` (le compte de migration) ;
- propriétaire, lui ou l'un de ses rôles, d'une table, séquence, vue ou
  fonction de `courses`, `comptes` ou `audit`, de l'un de ces schémas, ou de
  la base ;
- membre (directement ou non) d'un autre rôle que son unique rôle
  applicatif (`pg_read_all_data`, `pg_write_all_data`, rôle maison…), ou
  de zéro ou de plusieurs des cinq rôles applicatifs ;
- ou si `role_proprietaire` n'existe pas (serveur non provisionné).

Un refus se comporte comme une base pas à jour : les boucles attendent et
réessaient, les jobs ponctuels sortent en code 3, l'api sort en code 1 sans
lancer uvicorn. Un compte accepté l'est une fois pour toutes pour un moteur
(pas de connexion à chaque passe des boucles) ; un refus n'est jamais
mémorisé.

`scripts/demarrer_api.py` exige aussi que `DATABASE_URL_MIGRATION` et
`DATABASE_URL` aient deux utilisateurs différents et visent la même base
(hôte, port, nom).

### Base migrée sous 7.2-A (autre propriétaire)

Une base PostgreSQL migrée avant 7.2-B1 appartient à l'utilisateur qui l'a
migrée, et ses droits par défaut (`ALTER DEFAULT PRIVILEGES` de 0002)
viennent de lui. La révision 0005 le détecte (objets de `courses`, `comptes`,
`audit`, ces schémas, `public.alembic_version`, droits par défaut d'un autre
rôle sur ces schémas) et s'arrête en donnant la correction. Le plus souvent,
le refus arrive même avant elle : sous `role_proprietaire`, Alembic et le
démarrage de l'api ne peuvent pas lire `public.alembic_version` (« permission
denied for table alembic_version »). Même correction dans les deux cas
(vérifiée sur PostgreSQL 17 avec une base simulée à 0004). Après le
provisionnement, en super-utilisateur, dans cette base (`<ancien>` :
l'ancien propriétaire) :

```sql
REASSIGN OWNED BY <ancien> TO role_proprietaire;
DROP OWNED BY <ancien>;   -- retire ses droits par défaut ; rien ne lui appartient plus
ALTER DATABASE <base> OWNER TO role_proprietaire;
ALTER DEFAULT PRIVILEGES FOR ROLE role_proprietaire IN SCHEMA courses
    GRANT SELECT ON TABLES TO role_api, role_backoffice;
ALTER DEFAULT PRIVILEGES FOR ROLE role_proprietaire IN SCHEMA courses
    GRANT USAGE ON SEQUENCES TO role_ingestion, role_cotes, role_pronostics, role_api;
```

Si l'ancien propriétaire est le super-utilisateur d'amorçage (`postgres`),
REASSIGN et DROP OWNED lui sont interdits : changer le propriétaire objet
par objet (`ALTER TABLE|SEQUENCE|FUNCTION|SCHEMA … OWNER TO
role_proprietaire`, et `public.alembic_version`), puis retirer ses droits
par défaut (`ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA courses
REVOKE SELECT ON TABLES FROM role_api, role_backoffice` et `REVOKE USAGE ON
SEQUENCES FROM …`). Relancer ensuite le démarrage de l'api, qui migre avec
`migration_user`.

### Downgrade

Les révisions tournent sous `role_proprietaire`, qui n'a pas CREATEROLE. Le
downgrade de 0002 garde un rôle qui a des membres et tente `DROP ROLE` sur
les autres : sur un serveur provisionné, les cinq rôles ont leurs
utilisateurs LOGIN pour membres et sont conservés ; sans membre, `DROP ROLE`
est refusé et le downgrade échoue. Supprimer des rôles
relève de l'administrateur. Jamais de downgrade de 0002, 0003 ni 0005 en
production.

## Arrêter

```sh
docker rm -f pg-test
```

## À faire en 7.2-B

Fait en 7.2-B1 : utilisateurs LOGIN par service, propriétaire NOLOGIN soumis
à la RLS forcée, droits par défaut attachés à ce seul rôle, garde des comptes
au démarrage, attributs des rôles remis par un super-utilisateur (script de
provisionnement).

- 7.2-B2a (fait) : compte `sauvegarde_user` (`pg_read_all_data`, BYPASSRLS,
  2 connexions, `DATABASE_URL_SAUVEGARDE` écrite par le provisionnement),
  `pg_dump` chiffré par `age` et copié hors de l'hôte par `rclone`, rétention
  7 jours / 4 semaines / 6 mois, restauration vérifiée hors du VPS ; voir
  [sauvegarde-postgresql.md](sauvegarde-postgresql.md).
- 7.2-B2b : service `postgres` du compose, un `DATABASE_URL` par service (pris
  dans le fichier du provisionnement), planification du job de sauvegarde, et
  sauvegarde avant migration sur PostgreSQL (aujourd'hui refusée).
- 7.2-B3 (fait) : copie SQLite → PostgreSQL sous `role_proprietaire`,
  reprenable et vérifiée (`python -m app.jobs.migrer_vers_postgresql`) ; voir
  [migration-sqlite-postgresql.md](migration-sqlite-postgresql.md).
  `participations.incident` (`varchar(16)`) était trop court pour 105 316
  valeurs de production : la révision `0006_incident_elargi` l'élargit (avec
  `performances_historiques.incident`) en `varchar(64)` sur PostgreSQL ;
  copie représentative sur une base exactement à `head` : 45/45 contrôles
  OK, code 0 (2026-12-27).
- 7.2-B4 : bascule sur le VPS.
- Vérifier que les wheels binaires de psycopg (`psycopg[binary]`) tournent sur
  le CPU SSE2 seulement du VPS ; sinon, psycopg sans `[binary]` et `libpq`
  du système dans l'image.
