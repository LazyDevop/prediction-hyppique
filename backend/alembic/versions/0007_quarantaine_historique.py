"""Quarantaine des lignes d'historique écartées (correctif des dates civiles).

Les deux bases : crée `courses.performances_historiques_quarantaine`, où
`app/jobs/corriger_dates_historique.py` copie une ligne de
`performances_historiques` avant de la supprimer, dans la même transaction
(doublon décalé d'un jour par l'ancienne conversion des époques PMU dans le
fuseau de la machine). Toutes les colonnes de la ligne d'origine, copiées
comme valeurs, sans clé étrangère, plus `id_origine` (unique),
`id_conservee`, `motif` et `ecartee_le` (instant UTC).

PostgreSQL : la table appartient à `role_proprietaire` (la révision tourne
sous ce rôle, vérifié d'abord) ; SELECT pour les cinq rôles, INSERT (et
USAGE sur la séquence) pour `role_ingestion` seul, compte du job de
correction. Personne n'a UPDATE ni DELETE : les droits par défaut de 0002
sont d'abord retirés, puis les droits voulus accordés ; le propriétaire
lui-même renonce à UPDATE, DELETE et TRUNCATE (il garde SELECT et INSERT,
pour la copie depuis SQLite de 7.2-B3). Limite honnête : propriétaire de
la table, `role_proprietaire` peut se réaccorder ces droits à tout moment
(GRANT) ; leur absence est un garde-fou contre l'erreur, pas une garantie
contre un acte délibéré du propriétaire.

Downgrade : refusé tant que la quarantaine contient une ligne (PostgreSQL
comme SQLite) ; table vide seulement, supprimée.

SQLite : une base d'avant Alembic reçoit tous les modèles par `create_all`
(scripts/demarrer_api.py) avant d'être estampillée à la baseline ; la table y
existe donc déjà, créée depuis le modèle identique : elle est gardée telle
quelle.

Downgrade : supprime la table, mais refuse (RuntimeError, rien n'est
modifié) si elle contient des lignes : ce serait les perdre.

Revision ID: 0007_quarantaine_historique
Revises: 0006_incident_elargi
Create Date: 2026-12-27

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text

from app.data.base_donnees import InstantUTC


revision: str = '0007_quarantaine_historique'
down_revision: Union[str, Sequence[str], None] = '0006_incident_elargi'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


COURSES = "courses"
TABLE = "performances_historiques_quarantaine"
PROPRIETAIRE = "role_proprietaire"
INGESTION = "role_ingestion"
ROLES = (INGESTION, "role_cotes", "role_pronostics", "role_api", "role_backoffice")

VERIFIER_PROPRIETAIRE = f"""
DO $$
BEGIN
    IF current_user <> '{PROPRIETAIRE}' THEN
        RAISE EXCEPTION 'Révision 0007 sous % : elle doit tourner sous {PROPRIETAIRE} (SET ROLE d''alembic/env.py)',
            current_user;
    END IF;
END
$$
"""


def _postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    postgresql = _postgresql()
    if postgresql:
        op.execute(VERIFIER_PROPRIETAIRE)
    elif sa.inspect(op.get_bind()).has_table(TABLE):
        # Base d'avant Alembic mise au format par create_all : déjà créée.
        return
    op.create_table(
        TABLE,
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('id_origine', sa.Integer(), nullable=False),
        sa.Column('cheval_id', sa.Integer(), nullable=False),
        sa.Column('participation_id', sa.Integer(), nullable=True),
        sa.Column('date_course', sa.Date(), nullable=True),
        sa.Column('hippodrome', sa.String(length=128), nullable=True),
        sa.Column('discipline', sa.String(length=32), nullable=True),
        sa.Column('allocation', sa.Float(), nullable=True),
        sa.Column('distance', sa.Float(), nullable=True),
        sa.Column('nb_participants', sa.Integer(), nullable=True),
        sa.Column('rang', sa.Integer(), nullable=True),
        sa.Column('rang_impute', sa.Boolean(), nullable=False),
        sa.Column('terrain', sa.String(length=64), nullable=True),
        # Même type que performances_historiques.incident (0006).
        sa.Column('incident', sa.String(length=64 if postgresql else 16), nullable=True),
        sa.Column('source', sa.String(length=16), nullable=False),
        sa.Column('id_conservee', sa.Integer(), nullable=True),
        sa.Column('motif', sa.String(length=32), nullable=False),
        sa.Column('ecartee_le', InstantUTC(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id_origine'),
        schema=COURSES,
    )
    if not postgresql:
        return
    nom = f"{COURSES}.{TABLE}"
    sequence = op.get_bind().execute(text("SELECT pg_get_serial_sequence(:t, 'id')"), {"t": nom}).scalar()
    roles = ", ".join(ROLES)
    # Droits par défaut de 0002 (SELECT, USAGE) retirés, puis la matrice voulue.
    op.execute(f"REVOKE ALL ON {nom} FROM PUBLIC, {roles}")
    op.execute(f"REVOKE ALL ON SEQUENCE {sequence} FROM PUBLIC, {roles}")
    op.execute(f"GRANT SELECT ON {nom} TO {roles}")
    op.execute(f"GRANT INSERT ON {nom} TO {INGESTION}")
    op.execute(f"GRANT USAGE ON SEQUENCE {sequence} TO {INGESTION}")
    op.execute(f"REVOKE UPDATE, DELETE, TRUNCATE ON {nom} FROM {PROPRIETAIRE}")


def downgrade() -> None:
    nombre = op.get_bind().execute(text(
        f"SELECT count(*) FROM {COURSES + '.' if _postgresql() else ''}{TABLE}")).scalar()
    if nombre:
        raise RuntimeError(
            f"Downgrade de 0007 refusé : {nombre} ligne(s) en quarantaine dans {TABLE} ; "
            "supprimer la table les perdrait, rien n'a été modifié")
    op.drop_table(TABLE, schema=COURSES)
