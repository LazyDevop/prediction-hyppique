"""Environnement Alembic (stories 7.1 et 7.2-A).

URL : `config.attributes["url"]` (appel programmatique, app/data/migration.py),
sinon DATABASE_URL, sinon la base par défaut du Repository. Cible :
`Base.metadata`. `render_as_batch=True` : sur SQLite, un ALTER non supporté
devient une recréation de table.

Le moteur vient de `app.data.base_donnees.moteur_migration` : sur SQLite, la
carte de traduction ramène les schémas `courses`, `comptes` et `audit` dans
l'espace de noms unique ; sur PostgreSQL, `search_path` par défaut (les
révisions qualifient tout), `include_schemas=True` et seuls ces trois schémas
sont comparés par l'autogenerate. `alembic_version` : dans la base sur SQLite,
`public.alembic_version` sur PostgreSQL (`version_table_schema` explicite).

PostgreSQL (story 7.2-B1) : avant toute révision, `SET ROLE
role_proprietaire` ; refus si l'utilisateur connecté ne peut pas l'endosser."""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool

from app.data.base_donnees import (
    SCHEMA_VERSION_POSTGRESQL, est_sqlite, metadonnees_cibles, moteur_migration, options_autogenerate,
)
from app.data.comptes_postgresql import ROLE_PROPRIETAIRE, endosser_proprietaire
from app.data.models import Base
from app.data.repository import DEFAULT_DATABASE_URL

config = context.config

# Journalisation du fichier .ini en ligne de commande seulement : appelé
# depuis le code, fileConfig écraserait celle de l'application.
if config.cmd_opts is not None and config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _url() -> str:
    return config.attributes.get("url") or os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)


def _configurer(engine_ou_url, **kwargs) -> None:
    if not est_sqlite(engine_ou_url):
        # Explicite : jamais dans un schéma « $user » qui existerait.
        kwargs["version_table_schema"] = SCHEMA_VERSION_POSTGRESQL
    context.configure(
        target_metadata=metadonnees_cibles(target_metadata, engine_ou_url), render_as_batch=True,
        **options_autogenerate(engine_ou_url), **kwargs,
    )


def run_migrations_offline() -> None:
    url = _url()
    _configurer(url, url=url, literal_binds=True, dialect_opts={"paramstyle": "named"})
    if not est_sqlite(url):
        # Le SQL généré tourne lui aussi sous `role_proprietaire` (story 7.2-B1).
        context.execute(f"SET ROLE {ROLE_PROPRIETAIRE}")
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = moteur_migration(_url(), poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            if not est_sqlite(engine):
                # Toutes les révisions sous `role_proprietaire` (story
                # 7.2-B1) : il possède chaque objet créé, et les droits par
                # défaut de 0002 suivent ce même rôle. Refus (MigrationRefusee)
                # si l'utilisateur connecté ne peut pas l'endosser.
                # Valider sur la connexion psycopg brute est sûr : SQLAlchemy
                # n'a encore rien exécuté sur cette connexion (aucune
                # transaction à lui), le commit ne valide que le SET ROLE, qui
                # vaut pour la session ; Alembic ouvre ensuite sa propre
                # transaction (une transaction déjà ouverte ne serait jamais
                # validée par lui).
                endosser_proprietaire(connection.connection.driver_connection)
            _configurer(engine, connection=connection)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
