"""`incident` élargi à 64 caractères sur PostgreSQL (story 7.2-B3).

PostgreSQL seulement : `participations.incident` et
`performances_historiques.incident` passent de `VARCHAR(16)` à `VARCHAR(64)`.
Sur SQLite, cette révision ne fait rien : SQLite ne fait pas respecter la
longueur déclarée, et le modèle y garde `String(16)` (`with_variant`), donc le
schéma SQLite reste octet pour octet identique, sans reconstruction de table.

Constat du 2026-12-27, sur la copie représentative de la base de production :
105 316 lignes de `participations` ont un code d'incident PMU plus long que
16 caractères (`DISQUALIFIE_POUR_ALLURE_IRREGULIERE`, 35 caractères, et
`DISQUALIFIE_POTEAU_GALOP`, 24). PostgreSQL refusait la copie (7.2-B3) et
aurait refusé l'ingestion de chaque cheval disqualifié pour allure
irrégulière. `performances_historiques.incident` ne contient aujourd'hui
que des codes d'une lettre ; il est élargi par précaution : c'est le même
champ incident du PMU, et il garde le même type que dans `participations`.

Élargir un `varchar` ne réécrit pas la table sur PostgreSQL (métadonnées
seulement). Le downgrade réduit à 16 ; il compte d'abord, par table, les
valeurs plus longues et refuse (RuntimeError, rien n'est modifié) s'il y en
a : il ne tronque jamais une valeur. Jamais en production.

Revision ID: 0006_incident_elargi
Revises: 0005_proprietaire_force_rls
Create Date: 2026-12-27

"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text


revision: str = '0006_incident_elargi'
down_revision: Union[str, Sequence[str], None] = '0005_proprietaire_force_rls'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


COURSES = "courses"
TABLES = ("participations", "performances_historiques")


def _postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _changer_longueur(longueur: int) -> None:
    for table in TABLES:
        op.execute(f"ALTER TABLE {COURSES}.{table} ALTER COLUMN incident TYPE varchar({longueur})")


def upgrade() -> None:
    if not _postgresql():
        return
    _changer_longueur(64)


def downgrade() -> None:
    if not _postgresql():
        return
    connexion = op.get_bind()
    trop_longues = []
    for table in TABLES:
        nombre = connexion.execute(text(
            f"SELECT count(*) FROM {COURSES}.{table} WHERE length(incident) > 16")).scalar()
        if nombre:
            trop_longues.append(f"{COURSES}.{table} ({nombre} ligne(s))")
    if trop_longues:
        raise RuntimeError(
            "Downgrade de 0006 refusé : incident plus long que 16 caractères dans "
            + ", ".join(trop_longues) + " ; réduire la colonne tronquerait ces codes, rien n'a été modifié")
    _changer_longueur(16)
