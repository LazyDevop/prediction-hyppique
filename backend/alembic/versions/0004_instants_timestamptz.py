"""Instants en `timestamptz` sur PostgreSQL (story 7.2-C, AD-12).

PostgreSQL seulement : les huit colonnes d'instant passent de `timestamp`
(sans fuseau) à `timestamptz`, chaque valeur existante lue comme UTC (toutes
les lignes ont été écrites en UTC naïf). Sur SQLite, cette révision ne fait
rien : le texte stocké reste octet pour octet identique (`InstantUTC` y garde
le format UTC naïf).

Écrite comme 0003 sur la branche feat/7-2c-timestamptz (33ab682), au-dessus de
0002 ; renumérotée 0004 au report sur integration/7-2a-postgresql, après
0003_pronostics_scelles (audit du 2026-12-26). Aucune base n'a été
estampillée 0003_instants_timestamptz hors des tests.

Revision ID: 0004_instants_timestamptz
Revises: 0003_pronostics_scelles
Create Date: 2026-12-24

"""
from typing import Sequence, Union

from alembic import op


revision: str = '0004_instants_timestamptz'
down_revision: Union[str, Sequence[str], None] = '0003_pronostics_scelles'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


COURSES = "courses"
# (table, colonnes d'instant)
INSTANTS = (
    ("courses", ("heure_depart",)),
    ("participations", ("cote_reference_le", "cote_direct_le")),
    ("prediction_runs", ("cree_le", "donnees_le")),
    ("cotes_instantanees", ("pris_le", "cote_direct_le", "cote_reference_le")),
)


def _postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _convertir(type_cible: str) -> None:
    # `AT TIME ZONE 'UTC'` : timestamp → timestamptz lit la valeur comme UTC ;
    # timestamptz → timestamp rend l'heure UTC. Indépendant du fuseau de session.
    for table, colonnes in INSTANTS:
        clauses = ", ".join(
            f"ALTER COLUMN {col} TYPE {type_cible} USING {col} AT TIME ZONE 'UTC'" for col in colonnes
        )
        op.execute(f"ALTER TABLE {COURSES}.{table} {clauses}")


def upgrade() -> None:
    if not _postgresql():
        return
    _convertir("timestamptz")


def downgrade() -> None:
    if not _postgresql():
        return
    _convertir("timestamp")
