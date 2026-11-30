"""Environnement Alembic (story 7.1).

URL : `config.attributes["url"]` (appel programmatique, app/data/migration.py),
sinon DATABASE_URL, sinon la base par défaut du Repository. Cible :
`Base.metadata`. `render_as_batch=True` : sur SQLite, un ALTER non supporté
devient une recréation de table."""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, event, pool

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


def _busy_timeout(dbapi_connection, _connection_record) -> None:
    # Les autres services peuvent tenir un verrou : attendre plutôt qu'échouer.
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA busy_timeout=30000")
    finally:
        cursor.close()


def _configurer(**kwargs) -> None:
    context.configure(target_metadata=target_metadata, render_as_batch=True, **kwargs)


def run_migrations_offline() -> None:
    _configurer(url=_url(), literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_url(), poolclass=pool.NullPool)
    if engine.dialect.name == "sqlite":
        event.listen(engine, "connect", _busy_timeout)
    try:
        with engine.connect() as connection:
            _configurer(connection=connection)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
