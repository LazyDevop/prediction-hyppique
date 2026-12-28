"""Propriétaire soumis à la RLS forcée ; RLS sur les instantanés de cotes (story 7.2-B1).

PostgreSQL seulement : sur SQLite, cette révision ne fait rien.

Audit du 2026-12-26 (anomalie E1) : le propriétaire des tables, même sans être
super-utilisateur, a réécrit un pronostic publié ; la RLS n'était pas forcée
et le propriétaire y échappe. Depuis la story 7.2-B1, tout appartient au rôle
NOLOGIN `role_proprietaire`, que seul alembic/env.py endosse (`SET ROLE`).

- Vérifie d'abord (bloc DO : vaut aussi pour le SQL généré hors ligne) que
  la révision tourne sous `role_proprietaire`, que ce rôle possède chaque
  table, séquence, vue et fonction de `courses`, `comptes` et `audit`, ces
  trois schémas et `public.alembic_version`, et qu'aucun autre rôle n'a de
  droits par défaut sur ces schémas. Sinon elle s'arrête, avec la correction
  à faire à la main (base migrée sous 7.2-A par un autre propriétaire : voir
  docs/postgresql-dev.md).
- `cotes_instantanees` passe sous RLS : `lecture` (SELECT, les cinq rôles) et
  `insertion_role_cotes` (INSERT, `role_cotes`).
- FORCE ROW LEVEL SECURITY sur `prediction_runs`, `prediction_chevaux` et
  `cotes_instantanees`, avec pour `role_proprietaire` les seules politiques
  `proprietaire_lecture` (SELECT) et `proprietaire_insertion` (INSERT) : la
  copie depuis SQLite (7.2-B3) écrit sous ce rôle. Aucune politique UPDATE ni
  DELETE : sous ce rôle, un UPDATE ou un DELETE n'atteint aucune ligne.
- Restent des droits du propriétaire : TRUNCATE, et `ALTER TABLE … DISABLE /
  NO FORCE ROW LEVEL SECURITY`. Une révision future qui doit réécrire des
  pronostics le dit explicitement (retirer, modifier, remettre).
- Le downgrade retire tout cela : jamais en production.

Revision ID: 0005_proprietaire_force_rls
Revises: 0004_instants_timestamptz
Create Date: 2026-12-26

"""
from typing import Sequence, Union

from alembic import op


revision: str = '0005_proprietaire_force_rls'
down_revision: Union[str, Sequence[str], None] = '0004_instants_timestamptz'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


COURSES = "courses"
PROPRIETAIRE = "role_proprietaire"
ROLES = ("role_ingestion", "role_cotes", "role_pronostics", "role_api", "role_backoffice")
TABLE_COTES = "cotes_instantanees"
TABLES_FORCEES = ("prediction_runs", "prediction_chevaux", TABLE_COTES)


def _postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


SCHEMAS = ("courses", "comptes", "audit")
_SCHEMAS_SQL = ", ".join(f"'{schema}'" for schema in SCHEMAS)

# Correction à la main, rappelée par le message d'erreur (détail et cas du
# super-utilisateur `postgres` dans docs/postgresql-dev.md).
CORRECTION = (
    "Correction (super-utilisateur, dans cette base) : REASSIGN OWNED BY <ancien propriétaire> TO "
    "role_proprietaire; DROP OWNED BY <ancien propriétaire>; ALTER DATABASE <base> OWNER TO role_proprietaire; "
    "puis refaire sous role_proprietaire les ALTER DEFAULT PRIVILEGES de 0002 "
    "(docs/postgresql-dev.md, base migrée sous 7.2-A)"
)

VERIFIER_PROPRIETAIRE = f"""
DO $$
DECLARE
    autres text;
    acl text;
BEGIN
    IF current_user <> '{PROPRIETAIRE}' THEN
        RAISE EXCEPTION 'Révision 0005 sous % : elle doit tourner sous {PROPRIETAIRE} (SET ROLE d''alembic/env.py)',
            current_user;
    END IF;
    SELECT string_agg(objet || ' (' || pg_get_userbyid(proprietaire) || ')', ', ' ORDER BY objet) INTO autres
    FROM (
        SELECT n.nspname || '.' || c.relname AS objet, c.relowner AS proprietaire FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname IN ({_SCHEMAS_SQL}) AND c.relkind IN ('r', 'p', 'S', 'v', 'm', 'f')
        UNION ALL
        SELECT n.nspname || '.' || p.proname || '()', p.proowner FROM pg_proc p
            JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname IN ({_SCHEMAS_SQL})
        UNION ALL
        SELECT 'schéma ' || n.nspname, n.nspowner FROM pg_namespace n WHERE n.nspname IN ({_SCHEMAS_SQL})
        UNION ALL
        SELECT 'public.alembic_version', c.relowner FROM pg_class c
            WHERE c.oid = to_regclass('public.alembic_version')
    ) o
    WHERE proprietaire <> '{PROPRIETAIRE}'::regrole;
    SELECT string_agg(DISTINCT pg_get_userbyid(d.defaclrole) || ' sur ' || n.nspname, ', ') INTO acl
    FROM pg_default_acl d JOIN pg_namespace n ON n.oid = d.defaclnamespace
    WHERE n.nspname IN ({_SCHEMAS_SQL}) AND d.defaclrole <> '{PROPRIETAIRE}'::regrole;
    IF autres IS NOT NULL OR acl IS NOT NULL THEN
        RAISE EXCEPTION USING MESSAGE = format(
            'Base %s pas entièrement à {PROPRIETAIRE}. Objets d''un autre propriétaire : %s. '
            'Droits par défaut d''un autre rôle : %s. {CORRECTION}',
            current_database(), coalesce(autres, 'aucun'), coalesce(acl, 'aucun'));
    END IF;
END
$$
"""


def upgrade() -> None:
    if not _postgresql():
        return
    op.execute(VERIFIER_PROPRIETAIRE)
    roles = ", ".join(ROLES)
    op.execute(f"ALTER TABLE {COURSES}.{TABLE_COTES} ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY lecture ON {COURSES}.{TABLE_COTES} FOR SELECT TO {roles} USING (true)")
    op.execute(
        f"CREATE POLICY insertion_role_cotes ON {COURSES}.{TABLE_COTES} FOR INSERT TO role_cotes WITH CHECK (true)"
    )
    for table in TABLES_FORCEES:
        op.execute(
            f"CREATE POLICY proprietaire_lecture ON {COURSES}.{table} FOR SELECT TO {PROPRIETAIRE} USING (true)"
        )
        op.execute(
            f"CREATE POLICY proprietaire_insertion ON {COURSES}.{table} FOR INSERT TO {PROPRIETAIRE} "
            "WITH CHECK (true)"
        )
        op.execute(f"ALTER TABLE {COURSES}.{table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    if not _postgresql():
        return
    for table in TABLES_FORCEES:
        op.execute(f"ALTER TABLE {COURSES}.{table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS proprietaire_insertion ON {COURSES}.{table}")
        op.execute(f"DROP POLICY IF EXISTS proprietaire_lecture ON {COURSES}.{table}")
    op.execute(f"DROP POLICY IF EXISTS insertion_role_cotes ON {COURSES}.{TABLE_COTES}")
    op.execute(f"DROP POLICY IF EXISTS lecture ON {COURSES}.{TABLE_COTES}")
    op.execute(f"ALTER TABLE {COURSES}.{TABLE_COTES} DISABLE ROW LEVEL SECURITY")
