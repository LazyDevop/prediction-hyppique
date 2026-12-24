"""Moteur SQLAlchemy et différences de dialecte (story 7.2-A).

Seul endroit qui distingue SQLite de PostgreSQL à la connexion :

- PostgreSQL : trois schémas (`courses`, `comptes`, `audit`), et
  `search_path=courses,public` pour le SQL brut (`text()`) qui nomme les
  tables sans schéma. `alembic_version` reste dans `public`.
- SQLite : un seul espace de noms ; `schema_translate_map` envoie les trois
  schémas sur `None`, si bien que les modèles (déclarés `schema="courses"`)
  et les révisions Alembic produisent le même schéma qu'avant.
"""

import logging
from typing import Dict, Optional, Tuple

from sqlalchemy import BLANK_SCHEMA, MetaData, create_engine, event
from sqlalchemy.engine import Engine, make_url

logger = logging.getLogger(__name__)

SCHEMA_COURSES = "courses"
SCHEMA_COMPTES = "comptes"
SCHEMA_AUDIT = "audit"
SCHEMAS = (SCHEMA_COURSES, SCHEMA_COMPTES, SCHEMA_AUDIT)
# Schéma de la table alembic_version sur PostgreSQL (version_table_schema
# d'alembic/env.py).
SCHEMA_VERSION_POSTGRESQL = "public"
SEARCH_PATH_POSTGRESQL = f"{SCHEMA_COURSES},public"

# SQLite : tous les schémas déclarés vers l'espace de noms unique.
TRADUCTION_SQLITE: Dict[str, Optional[str]] = {schema: None for schema in SCHEMAS}


def est_sqlite(engine_ou_url) -> bool:
    if isinstance(engine_ou_url, str):
        return make_url(engine_ou_url).get_backend_name() == "sqlite"
    return engine_ou_url.dialect.name == "sqlite"


def schemas_applicatifs(engine: Engine) -> Tuple[Optional[str], ...]:
    """Schémas des tables de l'application, pour l'inspection et les
    comptages : (None,) sur SQLite, les trois schémas sur PostgreSQL."""
    return (None,) if est_sqlite(engine) else SCHEMAS


def schema_version(engine: Engine) -> Optional[str]:
    """Schéma de la table alembic_version : None sur SQLite."""
    return None if est_sqlite(engine) else SCHEMA_VERSION_POSTGRESQL


def _pragmas_sqlite(dbapi_connection, _connection_record) -> None:
    """WAL : les lectures du tableau de bord ne bloquent plus les écritures
    des instantanés de cotes (et inversement) ; busy_timeout fait attendre
    un verrou au lieu d'échouer aussitôt."""
    cursor = dbapi_connection.cursor()
    try:
        # busy_timeout d'abord : le passage en WAL lui-même attend un verrou.
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA journal_mode=WAL")
        mode = cursor.fetchone()
        if not mode or str(mode[0]).lower() != "wal":
            logger.warning("SQLite : mode WAL indisponible (journal_mode=%s)", mode[0] if mode else None)
    finally:
        cursor.close()


def _busy_timeout_sqlite(dbapi_connection, _connection_record) -> None:
    # Les autres services peuvent tenir un verrou : attendre plutôt qu'échouer.
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA busy_timeout=30000")
    finally:
        cursor.close()


def creer_moteur(url: str, wal: bool = True, search_path: bool = True, **kwargs) -> Engine:
    """Moteur pour `url`, réglé selon le dialecte.

    SQLite : `check_same_thread=False`, carte de traduction des schémas, et
    les pragmas (WAL + busy_timeout ; busy_timeout seul si `wal=False`, pour
    Alembic). PostgreSQL : `search_path=courses,public`, sauf si
    `search_path=False` (Alembic : tout y est qualifié, et l'autogenerate
    ignorerait le schéma par défaut de la connexion). `kwargs` va tel quel à
    `create_engine` (ex. `poolclass`)."""
    if est_sqlite(url):
        engine = create_engine(
            url,
            connect_args={"check_same_thread": False},
            execution_options={"schema_translate_map": TRADUCTION_SQLITE},
            **kwargs,
        )
        event.listen(engine, "connect", _pragmas_sqlite if wal else _busy_timeout_sqlite)
        return engine
    if search_path and make_url(url).get_backend_name() == "postgresql":
        return create_engine(url, connect_args={"options": f"-c search_path={SEARCH_PATH_POSTGRESQL}"}, **kwargs)
    return create_engine(url, **kwargs)


def insert_dialecte(engine: Engine, table):
    """`insert` propre au dialecte, pour `on_conflict_do_*` (SQLite ou PostgreSQL)."""
    dialecte = engine.dialect.name
    if dialecte == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    elif dialecte == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        raise NotImplementedError(f"insert avec on_conflict non pris en charge pour le dialecte {dialecte!r}")
    return insert(table)


# -- Alembic : migrations et comparaison des modèles à une base

def moteur_migration(url: str, **kwargs) -> Engine:
    """Moteur d'Alembic : busy_timeout sans WAL sur SQLite, `search_path` par
    défaut sur PostgreSQL (alembic_version dans `public`)."""
    return creer_moteur(url, wal=False, search_path=False, **kwargs)


def metadonnees_cibles(metadata: MetaData, engine_ou_url) -> MetaData:
    """Les modèles tels que la base doit les contenir. Sur SQLite, une copie
    sans schéma : l'autogenerate n'applique pas `schema_translate_map` aux
    métadonnées."""
    if not est_sqlite(engine_ou_url):
        return metadata
    copie = MetaData()
    for table in metadata.sorted_tables:
        # Clés étrangères aussi sans schéma (sinon elles visent « courses.x »).
        table.to_metadata(copie, schema=None, referred_schema_fn=lambda *_args: BLANK_SCHEMA)
    return copie


def inclure_nom(nom, type_, _parents) -> bool:
    """PostgreSQL : seuls les schémas de l'application sont comparés (pas
    `public`, où vit alembic_version, ni les schémas système)."""
    if type_ == "schema":
        return nom in SCHEMAS
    return True


def options_autogenerate(engine_ou_url) -> dict:
    """Options d'Alembic pour comparer les modèles à la base."""
    if est_sqlite(engine_ou_url):
        return {}
    return {"include_schemas": True, "include_name": inclure_nom}
