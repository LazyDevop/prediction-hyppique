"""Baseline : le schéma de la story 11.1, tel que models.py le déclare.

Tables dans le schéma `courses` (story 7.2-A) : créé ici sur PostgreSQL ;
sur SQLite, la carte de traduction (app/data/base_donnees.py) l'ignore et le
schéma produit reste identique, octet pour octet dans `sqlite_master`.

Révision modifiée après publication, uniquement pour ajouter le schéma
`courses` : identique octet pour octet sur SQLite (test
test_sqlite_master_identique_a_la_baseline_d_avant_les_schemas), et aucune
base PostgreSQL n'avait été estampillée 0001 avant ce changement.

Une base créée avant Alembic (production) n'exécute jamais cette révision :
scripts/demarrer_api.py lui applique une dernière fois Repository._migrate(),
puis l'estampille à cette révision. Une base vide est créée d'ici.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-11-30

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0001_baseline'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


SCHEMA = "courses"


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(sa.schema.CreateSchema(SCHEMA, if_not_exists=True))
    op.create_table('chevaux',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('nom_normalise', sa.String(length=128), nullable=False),
    sa.Column('sexe', sa.String(length=16), nullable=True),
    sa.Column('date_naissance_ou_age_connu', sa.String(length=32), nullable=True),
    sa.Column('robe', sa.String(length=64), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('nom_normalise'),
    schema=SCHEMA,
    )
    op.create_table('courses',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('date', sa.Date(), nullable=False),
    sa.Column('heure_depart', sa.DateTime(), nullable=True),
    sa.Column('numero_reunion', sa.Integer(), nullable=True),
    sa.Column('numero_course', sa.Integer(), nullable=True),
    sa.Column('libelle', sa.String(length=256), nullable=True),
    sa.Column('hippodrome', sa.String(length=128), nullable=False),
    sa.Column('discipline', sa.String(length=32), nullable=False),
    sa.Column('distance', sa.Float(), nullable=True),
    sa.Column('allocation', sa.Float(), nullable=True),
    sa.Column('nb_partants', sa.Integer(), nullable=True),
    sa.Column('corde', sa.String(length=32), nullable=True),
    sa.Column('terrain', sa.String(length=64), nullable=True),
    sa.Column('niveau_estime', sa.String(length=64), nullable=True),
    sa.Column('finalisee', sa.Boolean(), nullable=False),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('date', 'numero_reunion', 'numero_course', name='uq_course_pmu_ref'),
    schema=SCHEMA,
    )
    op.create_table('participations',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('course_id', sa.Integer(), nullable=False),
    sa.Column('cheval_id', sa.Integer(), nullable=False),
    sa.Column('num_pmu', sa.Integer(), nullable=True),
    sa.Column('age_a_la_course', sa.Integer(), nullable=True),
    sa.Column('poids', sa.Float(), nullable=True),
    sa.Column('cote_reference', sa.Float(), nullable=True),
    sa.Column('cote_direct', sa.Float(), nullable=True),
    sa.Column('cote_reference_le', sa.DateTime(), nullable=True),
    sa.Column('cote_direct_le', sa.DateTime(), nullable=True),
    sa.Column('rang_arrivee', sa.Integer(), nullable=True),
    sa.Column('incident', sa.String(length=16), nullable=True),
    sa.Column('inedit', sa.Boolean(), nullable=False),
    sa.Column('driver', sa.String(length=128), nullable=True),
    sa.Column('entraineur', sa.String(length=128), nullable=True),
    sa.Column('donnees_brutes', sa.Text(), nullable=True),
    sa.ForeignKeyConstraint(['cheval_id'], [f'{SCHEMA}.chevaux.id'], ),
    sa.ForeignKeyConstraint(['course_id'], [f'{SCHEMA}.courses.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('course_id', 'cheval_id', name='uq_participation_course_cheval'),
    schema=SCHEMA,
    )
    op.create_table('prediction_runs',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('course_id', sa.Integer(), nullable=False),
    sa.Column('cree_le', sa.DateTime(), nullable=False),
    sa.Column('variante', sa.String(length=16), nullable=False),
    sa.Column('degradee', sa.Boolean(), nullable=False),
    sa.Column('manques', sa.Text(), nullable=False),
    sa.Column('installation_id', sa.String(length=64), nullable=True),
    sa.Column('donnees_modifiees', sa.Boolean(), nullable=True),
    sa.Column('reglages_par_defaut', sa.Boolean(), nullable=True),
    sa.Column('terrain_modifie', sa.Boolean(), nullable=True),
    sa.Column('parametres', sa.Text(), nullable=True),
    sa.Column('combinaisons', sa.Text(), nullable=True),
    sa.Column('horizon', sa.String(length=8), nullable=True),
    sa.Column('modele_version', sa.String(length=64), server_default='inconnue', nullable=False),
    sa.Column('donnees_le', sa.DateTime(), nullable=True),
    sa.Column('en_evaluation', sa.Boolean(), server_default='1', nullable=False),
    sa.Column('statut', sa.String(length=16), server_default='publie', nullable=False),
    sa.Column('raison_indisponible', sa.Text(), nullable=True),
    sa.CheckConstraint("statut IN ('publie', 'indisponible')", name='ck_prediction_runs_statut'),
    sa.ForeignKeyConstraint(['course_id'], [f'{SCHEMA}.courses.id'], ),
    sa.PrimaryKeyConstraint('id'),
    schema=SCHEMA,
    )
    with op.batch_alter_table('prediction_runs', schema=SCHEMA) as batch_op:
        batch_op.create_index(batch_op.f('ix_prediction_runs_course_id'), ['course_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_prediction_runs_installation_id'), ['installation_id'], unique=False)
        batch_op.create_index('uq_prediction_runs_ml_version', ['course_id', 'horizon', 'modele_version'], unique=True, sqlite_where=sa.text("variante = 'ml'"), postgresql_where=sa.text("variante = 'ml'"))

    op.create_table('cotes_instantanees',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('course_id', sa.Integer(), nullable=False),
    sa.Column('participation_id', sa.Integer(), nullable=False),
    sa.Column('num_pmu', sa.Integer(), nullable=True),
    sa.Column('cible_minutes', sa.Integer(), nullable=False),
    sa.Column('pris_le', sa.DateTime(), nullable=False),
    sa.Column('cote_direct', sa.Float(), nullable=True),
    sa.Column('cote_direct_le', sa.DateTime(), nullable=True),
    sa.Column('cote_reference', sa.Float(), nullable=True),
    sa.Column('cote_reference_le', sa.DateTime(), nullable=True),
    sa.Column('statut', sa.String(length=32), nullable=True),
    sa.Column('brut', sa.Text(), nullable=True),
    sa.ForeignKeyConstraint(['course_id'], [f'{SCHEMA}.courses.id'], ),
    sa.ForeignKeyConstraint(['participation_id'], [f'{SCHEMA}.participations.id'], ),
    sa.PrimaryKeyConstraint('id'),
    schema=SCHEMA,
    )
    with op.batch_alter_table('cotes_instantanees', schema=SCHEMA) as batch_op:
        batch_op.create_index(batch_op.f('ix_cotes_instantanees_course_id'), ['course_id'], unique=False)
        batch_op.create_index('uq_cotes_inst_participation_cible', ['participation_id', 'cible_minutes'], unique=True)

    op.create_table('performances_historiques',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('cheval_id', sa.Integer(), nullable=False),
    sa.Column('participation_id', sa.Integer(), nullable=True),
    sa.Column('date_course', sa.Date(), nullable=True),
    sa.Column('hippodrome', sa.String(length=128), nullable=True),
    sa.Column('discipline', sa.String(length=32), nullable=True),
    sa.Column('allocation', sa.Float(), nullable=True),
    sa.Column('distance', sa.Float(), nullable=True),
    sa.Column('nb_participants', sa.Integer(), nullable=True),
    sa.Column('rang', sa.Integer(), nullable=True),
    sa.Column('rang_impute', sa.Boolean(), server_default='0', nullable=False),
    sa.Column('terrain', sa.String(length=64), nullable=True),
    sa.Column('incident', sa.String(length=16), nullable=True),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.ForeignKeyConstraint(['cheval_id'], [f'{SCHEMA}.chevaux.id'], ),
    sa.ForeignKeyConstraint(['participation_id'], [f'{SCHEMA}.participations.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('cheval_id', 'date_course', 'hippodrome', name='uq_perf_hist_cheval_date_hippo'),
    schema=SCHEMA,
    )
    op.create_table('prediction_chevaux',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('run_id', sa.Integer(), nullable=False),
    sa.Column('num_pmu', sa.Integer(), nullable=False),
    sa.Column('probabilite', sa.Float(), nullable=False),
    sa.Column('cote', sa.Float(), nullable=True),
    sa.Column('top2', sa.Float(), nullable=True),
    sa.Column('top3', sa.Float(), nullable=True),
    sa.Column('top4', sa.Float(), nullable=True),
    sa.Column('value', sa.Float(), nullable=True),
    sa.Column('mise', sa.Float(), nullable=True),
    sa.Column('probabilite_fondamentale', sa.Float(), nullable=True),
    sa.ForeignKeyConstraint(['run_id'], [f'{SCHEMA}.prediction_runs.id'], ),
    sa.PrimaryKeyConstraint('id'),
    schema=SCHEMA,
    )
    with op.batch_alter_table('prediction_chevaux', schema=SCHEMA) as batch_op:
        batch_op.create_index(batch_op.f('ix_prediction_chevaux_run_id'), ['run_id'], unique=False)



def downgrade() -> None:
    # Descendre sous la baseline supprimerait toutes les tables, donc toutes
    # les données : jamais. Revenir en arrière = restaurer une sauvegarde.
    raise RuntimeError("downgrade de la baseline interdit : restaurer une sauvegarde")
