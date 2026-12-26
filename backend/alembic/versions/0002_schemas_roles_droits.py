"""Schémas `comptes` et `audit`, rôles applicatifs, droits et RLS (story 7.2-A).

PostgreSQL seulement : sur SQLite, cette révision ne fait rien (un seul
espace de noms, pas de rôles).

- Schémas `comptes` et `audit`, vides : leurs tables arrivent avec les
  stories 7.4, 7.10 et l'Epic 8. Aucun rôle applicatif n'y a accès ici.
- Rôles NOLOGIN (rôles de groupe) : `role_ingestion`, `role_cotes`,
  `role_pronostics`, `role_api`, `role_backoffice`. Les utilisateurs LOGIN et
  leurs mots de passe arrivent avec la story 7.2-B (`api_user IN ROLE
  role_api`). Les tables appartiennent à l'utilisateur qui migre : aucun rôle
  applicatif n'a de droit de DDL (pas de CREATE sur un schéma).
- Droits, table par table (matrice AD-19, complétée). S = SELECT,
  I = INSERT, U = UPDATE, D = DELETE ; USAGE sur la séquence de chaque table
  où le rôle insère :

  - role_ingestion : SIUD sur courses, chevaux, participations,
    performances_historiques ; SI sur prediction_runs et prediction_chevaux
    (RLS) ; S sur cotes_instantanees.
  - role_cotes : SI sur cotes_instantanees ; S ailleurs.
  - role_pronostics : SI sur prediction_runs et prediction_chevaux (RLS) ;
    S ailleurs.
  - role_api : comme role_ingestion (import, backfill, historique), avec sa
    propre variante sous RLS.
  - role_backoffice : S partout.

  Jamais d'UPDATE ni de DELETE sur prediction_runs, prediction_chevaux ou
  cotes_instantanees. Tables futures de `courses` (créées par l'utilisateur
  qui migre) : SELECT par défaut pour role_api et role_backoffice ;
  séquences futures : USAGE par défaut pour les quatre rôles qui insèrent.
  Les cinq rôles lisent `public.alembic_version` : chaque service vérifie
  que la base est à `head` avant d'écrire.
- RLS sur prediction_runs : chaque rôle n'insère que ses variantes
  (`role_ingestion` : `live`/`rejeu`, car le scheduler appelle predict.py ;
  `role_pronostics` : `ml` ; `role_api` : `app`). Sur prediction_chevaux, la
  ligne n'est acceptée que sous un run d'une variante permise au rôle.
  Lecture libre pour les cinq rôles. Le propriétaire des tables (migration)
  n'est pas soumis à la RLS : il peut réécrire un pronostic publié (constaté
  à l'audit du 2026-12-26). Aucun service ne doit donc se connecter en
  propriétaire ni en super-utilisateur ; les utilisateurs LOGIN de la story
  7.2-B (membres de ces rôles) sont la seule parade, à vérifier avant bascule.
- L'utilisateur de migration n'a besoin de CREATEROLE que si les rôles
  n'existent pas encore. Toutes les révisions doivent tourner sous ce même
  propriétaire : `ALTER DEFAULT PRIVILEGES` ne vaut que pour les tables qu'il
  crée. Un rôle préexistant membre d'un autre rôle arrête la migration.
- `role_api` et `role_ingestion` peuvent modifier `courses.heure_depart` (mise
  à jour du programme) : l'heure de gel des pronostics publiés en dépend.
- Le downgrade retire la RLS et les droits : jamais en production.

Modifiée après publication sur la branche (audit du 2026-12-26) : aucune base
PostgreSQL n'est encore à cette révision hors des tests (production SQLite,
où cette révision ne fait rien).

Revision ID: 0002_schemas_roles_droits
Revises: 0001_baseline
Create Date: 2026-12-24

"""
from typing import Dict, Sequence, Tuple, Union

from alembic import op
from sqlalchemy import text


revision: str = '0002_schemas_roles_droits'
down_revision: Union[str, Sequence[str], None] = '0001_baseline'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


COURSES = "courses"
SCHEMAS_VIDES = ("comptes", "audit")

INGESTION = "role_ingestion"
COTES = "role_cotes"
PRONOSTICS = "role_pronostics"
API = "role_api"
BACKOFFICE = "role_backoffice"
ROLES = (INGESTION, COTES, PRONOSTICS, API, BACKOFFICE)

TABLES_INGESTION = ("courses", "chevaux", "participations", "performances_historiques")
TABLES_PRONOSTICS = ("prediction_runs", "prediction_chevaux")
TABLE_COTES = "cotes_instantanees"
TABLES = TABLES_INGESTION + TABLES_PRONOSTICS + (TABLE_COTES,)

# Variantes de prediction_runs qu'un rôle peut insérer.
VARIANTES: Dict[str, Tuple[str, ...]] = {
    INGESTION: ("live", "rejeu"),
    PRONOSTICS: ("ml",),
    API: ("app",),
}

# (rôle, tables, droits) ; la séquence de chaque table avec INSERT suit.
DROITS = (
    (INGESTION, TABLES_INGESTION, "SELECT, INSERT, UPDATE, DELETE"),
    (INGESTION, TABLES_PRONOSTICS, "SELECT, INSERT"),
    (INGESTION, (TABLE_COTES,), "SELECT"),
    (COTES, TABLES_INGESTION + TABLES_PRONOSTICS, "SELECT"),
    (COTES, (TABLE_COTES,), "SELECT, INSERT"),
    (PRONOSTICS, TABLES_INGESTION + (TABLE_COTES,), "SELECT"),
    (PRONOSTICS, TABLES_PRONOSTICS, "SELECT, INSERT"),
    (API, TABLES_INGESTION, "SELECT, INSERT, UPDATE, DELETE"),
    (API, TABLES_PRONOSTICS, "SELECT, INSERT"),
    (API, (TABLE_COTES,), "SELECT"),
    (BACKOFFICE, TABLES, "SELECT"),
)
# Tables créées plus tard dans `courses` par l'utilisateur qui migre : lisibles
# par l'api et le back-office ; les écritures restent accordées table par table.
LECTEURS_PAR_DEFAUT = (API, BACKOFFICE)
# Rôles qui insèrent : USAGE sur les séquences futures de `courses`.
INSERTEURS = (INGESTION, COTES, PRONOSTICS, API)
# Lue par chaque service (migration.revision_a_jour) avant toute écriture.
TABLE_VERSION = "public.alembic_version"


def _postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _sequence(table: str) -> str:
    """Séquence de la clé `id` de `table`, telle que PostgreSQL la nomme."""
    nom = op.get_bind().execute(
        text("SELECT pg_get_serial_sequence(:t, 'id')"), {"t": f"{COURSES}.{table}"}
    ).scalar()
    if nom is None:
        raise RuntimeError(f"Pas de séquence pour {COURSES}.{table}.id")
    return nom


def _liste(valeurs) -> str:
    return ", ".join(f"'{v}'" for v in valeurs)


def upgrade() -> None:
    if not _postgresql():
        return
    for schema in SCHEMAS_VIDES:
        op.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        op.execute(f"REVOKE ALL ON SCHEMA {schema} FROM PUBLIC")
    op.execute(f"REVOKE ALL ON SCHEMA {COURSES} FROM PUBLIC")

    # Rôles globaux au serveur : peut-être déjà créés par une autre base, ou
    # au même instant par une migration concurrente (duplicate_object,
    # unique_violation). Un rôle préexistant est ramené aux attributs voulus.
    # CREATE ROLE n'est tenté que si le rôle manque : PostgreSQL vérifie
    # CREATEROLE avant l'existence, et l'utilisateur de migration n'a pas
    # besoin de CREATEROLE quand les rôles ont été créés une fois pour toutes.
    for role in ROLES:
        op.execute(
            "DO $$ BEGIN "
            f"IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN "
            f"CREATE ROLE {role} NOLOGIN; "
            "END IF; "
            "EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; "
            "END $$"
        )
        # Seulement si nécessaire : changer SUPERUSER ou BYPASSRLS exige un
        # super-utilisateur, que l'utilisateur de migration n'est peut-être pas.
        op.execute(
            "DO $$ BEGIN "
            f"IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}' AND (rolcanlogin OR rolsuper "
            "OR rolbypassrls OR rolcreatedb OR rolcreaterole)) THEN "
            f"ALTER ROLE {role} NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE; "
            "END IF; END $$"
        )
        # Un rôle préexistant membre d'un autre rôle (pg_write_all_data, un
        # rôle d'administration…) en hériterait les droits, hors matrice : la
        # migration s'arrête plutôt que de le laisser passer.
        op.execute(
            "DO $$ DECLARE groupes text; BEGIN "
            "SELECT string_agg(g.rolname, ', ') INTO groupes FROM pg_auth_members m "
            "JOIN pg_roles r ON r.oid = m.member JOIN pg_roles g ON g.oid = m.roleid "
            f"WHERE r.rolname = '{role}'; "
            "IF groupes IS NOT NULL THEN "
            f"RAISE EXCEPTION 'Rôle {role} membre de % : il hériterait de droits hors de la matrice', groupes; "
            "END IF; END $$"
        )

    roles = ", ".join(ROLES)
    op.execute(f"GRANT USAGE ON SCHEMA {COURSES} TO {roles}")
    for role, tables, droits in DROITS:
        noms = ", ".join(f"{COURSES}.{t}" for t in tables)
        op.execute(f"GRANT {droits} ON {noms} TO {role}")
        if "INSERT" in droits:
            sequences = ", ".join(_sequence(t) for t in tables)
            op.execute(f"GRANT USAGE ON SEQUENCE {sequences} TO {role}")
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {COURSES} GRANT SELECT ON TABLES TO {', '.join(LECTEURS_PAR_DEFAUT)}"
    )
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {COURSES} GRANT USAGE ON SEQUENCES TO {', '.join(INSERTEURS)}"
    )
    # Chaque service vérifie la révision de la base avant d'écrire.
    op.execute(f"GRANT USAGE ON SCHEMA public TO {roles}")
    op.execute(f"GRANT SELECT ON {TABLE_VERSION} TO {roles}")

    for table in TABLES_PRONOSTICS:
        op.execute(f"ALTER TABLE {COURSES}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY lecture ON {COURSES}.{table} FOR SELECT TO {roles} USING (true)")
    for role, variantes in VARIANTES.items():
        op.execute(
            f"CREATE POLICY insertion_{role} ON {COURSES}.prediction_runs FOR INSERT TO {role} "
            f"WITH CHECK (variante IN ({_liste(variantes)}))"
        )
        op.execute(
            f"CREATE POLICY insertion_{role} ON {COURSES}.prediction_chevaux FOR INSERT TO {role} "
            f"WITH CHECK (EXISTS (SELECT 1 FROM {COURSES}.prediction_runs r "
            f"WHERE r.id = prediction_chevaux.run_id AND r.variante IN ({_liste(variantes)})))"
        )


def downgrade() -> None:
    if not _postgresql():
        return
    for table in TABLES_PRONOSTICS:
        for role in VARIANTES:
            op.execute(f"DROP POLICY IF EXISTS insertion_{role} ON {COURSES}.{table}")
        op.execute(f"DROP POLICY IF EXISTS lecture ON {COURSES}.{table}")
        op.execute(f"ALTER TABLE {COURSES}.{table} DISABLE ROW LEVEL SECURITY")

    roles = ", ".join(ROLES)
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {COURSES} REVOKE SELECT ON TABLES FROM {', '.join(LECTEURS_PAR_DEFAUT)}"
    )
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {COURSES} REVOKE USAGE ON SEQUENCES FROM {', '.join(INSERTEURS)}"
    )
    op.execute(f"REVOKE SELECT ON {TABLE_VERSION} FROM {roles}")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {roles}")
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {COURSES} FROM {roles}")
    op.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {COURSES} FROM {roles}")
    op.execute(f"REVOKE ALL ON SCHEMA {COURSES} FROM {roles}")
    for schema in SCHEMAS_VIDES:
        # RESTRICT : refuse si une table y a été créée entre-temps.
        op.execute(f"DROP SCHEMA IF EXISTS {schema} RESTRICT")

    # Rôles globaux au serveur : gardés s'ils ont des membres (utilisateurs
    # LOGIN de la story 7.2-B) ou si une autre base leur accorde encore un
    # droit (DROP ROLE échouerait).
    for role in ROLES:
        op.execute(
            "DO $$ BEGIN "
            f"IF EXISTS (SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid "
            f"WHERE r.rolname = '{role}') THEN "
            f"RAISE NOTICE 'Rôle {role} conservé : il a des membres'; "
            "ELSE "
            f"DROP ROLE IF EXISTS {role}; "
            "END IF; "
            "EXCEPTION WHEN dependent_objects_still_exist THEN "
            f"RAISE NOTICE 'Rôle {role} conservé : encore utilisé par une autre base'; "
            "END $$"
        )
