# PostgreSQL en développement (story 7.2-A)

Le serveur tourne toujours sur SQLite en production. Depuis la story 7.2-A, le
code et la chaîne Alembic tournent aussi sur PostgreSQL 17, avec trois schémas
(`courses`, `comptes`, `audit`) et un rôle par écrivain (AD-19). Ce document
explique comment lancer la suite de tests contre un PostgreSQL local. La
copie des données, le service `postgres` du compose, les sauvegardes
`pg_dump` et la bascule viennent avec la story 7.2-B.

## Ce qui change selon la base

| | SQLite | PostgreSQL |
|---|---|---|
| Tables de courses | espace de noms unique (`schema_translate_map` : `courses`, `comptes`, `audit` → `None`) | schéma `courses` |
| SQL brut (`text()`) | tables sans schéma | idem, via `search_path=courses,public` |
| `alembic_version` | dans la base | `public.alembic_version` (`version_table_schema` explicite), lisible par les cinq rôles |
| Révision `0002_schemas_roles_droits` | ne fait rien | schémas `comptes` et `audit` (vides), rôles NOLOGIN, droits, RLS |
| Révision `0003_pronostics_scelles` | ne fait rien | trigger `pronostic_scelle` : aucun cheval ajouté à un run déjà validé |
| Sauvegarde avant migration (`demarrer_api.py`) | copie `.bak` | refusée : arrive avec 7.2-B (aucune migration sans sauvegarde) |
| Instants (`InstantUTC`, story 7.2-C) | `DATETIME`, texte UTC naïf inchangé | `timestamptz`, session en `timezone=UTC` ; lus en UTC conscient sur les deux |
| Révision `0004_instants_timestamptz` | ne fait rien | huit colonnes `timestamp` → `timestamptz` (`AT TIME ZONE 'UTC'`) |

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

L'utilisateur de `TEST_POSTGRES_URL` doit pouvoir créer des bases et des
rôles, et endosser les rôles (`SET ROLE`) : le super-utilisateur `postgres`
du conteneur convient. Les rôles (`role_ingestion`, `role_cotes`,
`role_pronostics`, `role_api`, `role_backoffice`) sont globaux au serveur :
ils restent après la session, sans droit de connexion.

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
  propriétaire y échappe. Aucun service ne se connecte donc en propriétaire
  ni en super-utilisateur ; c'est un préalable bloquant à la bascule (7.2-B).
- **L'utilisateur de migration n'a pas besoin de CREATEROLE** une fois les
  cinq rôles créés (une fois par serveur, par un administrateur). Il doit
  posséder la base, et toutes les révisions tournent sous ce même utilisateur.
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

## Arrêter

```sh
docker rm -f pg-test
```

## À faire en 7.2-B

- Utilisateurs LOGIN membres des rôles (`api_user IN ROLE role_api`, etc.),
  mots de passe dans `.env`.
- Si les migrations tournent un jour sous un autre utilisateur que celui qui
  a lancé 0002 : `ALTER DEFAULT PRIVILEGES FOR ROLE <utilisateur de migration>
  IN SCHEMA courses …`, sinon les droits par défaut ne s'appliquent pas à ses
  nouvelles tables et séquences.
- Le propriétaire des tables n'est pas soumis à la RLS (constaté, voir
  « Règles d'exploitation ») : vérification au démarrage de chaque service
  qu'il ne tourne ni en propriétaire, ni en super-utilisateur, ni avec
  BYPASSRLS ; `FORCE ROW LEVEL SECURITY` en défense en profondeur.
- `ALTER ROLE … NOSUPERUSER NOBYPASSRLS` (rôle préexistant aux mauvais
  attributs) exige un super-utilisateur : à prévoir pour l'utilisateur de
  migration, ou à faire à la main une fois.
- Vérifier que les wheels binaires de psycopg (`psycopg[binary]`) tournent sur
  le CPU SSE2 seulement du VPS ; sinon, psycopg sans `[binary]` et `libpq`
  du système dans l'image.
