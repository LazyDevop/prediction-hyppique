"""Moteur SQLAlchemy et différences de dialecte (story 7.2-A).

Seul endroit qui distingue SQLite de PostgreSQL à la connexion :

- PostgreSQL : trois schémas (`courses`, `comptes`, `audit`), et
  `search_path=courses,public` pour le SQL brut (`text()`) qui nomme les
  tables sans schéma. `alembic_version` reste dans `public`.
- SQLite : un seul espace de noms ; `schema_translate_map` envoie les trois
  schémas sur `None`, si bien que les modèles (déclarés `schema="courses"`)
  et les révisions Alembic produisent le même schéma qu'avant.

Instants (story 7.2-C, AD-12) : `InstantUTC`, `timestamptz` sur PostgreSQL
(session en `timezone=UTC`), texte UTC naïf inchangé sur SQLite ; toujours
lu en UTC conscient. `maintenant_utc` est l'horloge par défaut des jobs.
"""

import logging
import math
from datetime import date, datetime, timezone
from typing import Dict, Optional, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy import BLANK_SCHEMA, DateTime, MetaData, create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.types import TypeDecorator

logger = logging.getLogger(__name__)

SCHEMA_COURSES = "courses"
SCHEMA_COMPTES = "comptes"
SCHEMA_AUDIT = "audit"
SCHEMAS = (SCHEMA_COURSES, SCHEMA_COMPTES, SCHEMA_AUDIT)
# Schéma de la table alembic_version sur PostgreSQL (version_table_schema
# d'alembic/env.py).
SCHEMA_VERSION_POSTGRESQL = "public"
# Journal de la copie SQLite -> PostgreSQL (story 7.2-B3,
# app/jobs/migrer_vers_postgresql.py) : créé par l'outil sous
# `role_proprietaire`, gardé comme preuve, hors des modèles et d'Alembic.
SCHEMA_JOURNAL_MIGRATION = "migration_donnees"
SEARCH_PATH_POSTGRESQL = f"{SCHEMA_COURSES},public"
# Fuseau de session PostgreSQL : un `timestamptz` lu ou casté en texte par du
# SQL brut l'est en UTC, quel que soit le réglage du serveur.
FUSEAU_SESSION_POSTGRESQL = "UTC"

# SQLite : tous les schémas déclarés vers l'espace de noms unique.
TRADUCTION_SQLITE: Dict[str, Optional[str]] = {schema: None for schema in SCHEMAS}


def maintenant_utc() -> datetime:
    """Instant courant, conscient, en UTC : l'horloge des jobs et des routes
    (jamais `datetime.now()` naïf, qui dépend du fuseau de la machine)."""
    return datetime.now(timezone.utc)


def en_utc(valeur: Optional[datetime]) -> Optional[datetime]:
    """`valeur` en UTC conscient ; naïve, elle est lue comme UTC (toutes les
    lignes existantes et les horloges des conteneurs le sont)."""
    if valeur is None:
        return None
    if valeur.tzinfo is None:
        return valeur.replace(tzinfo=timezone.utc)
    return valeur.astimezone(timezone.utc)


# Jour de course = date civile à Paris (décision du 2026-12-26) : les époques
# PMU sont des minuits de Paris, et « aujourd'hui » est le jour de Paris, pas
# le jour UTC (entre 0 h et 1 h ou 2 h à Paris, le jour UTC est encore la
# veille). Ni l'une ni l'autre aide ne dépend du fuseau du processus.
PARIS = ZoneInfo("Europe/Paris")


def date_paris(epoch_ms) -> Optional[date]:
    """Date civile à Paris de l'instant `epoch_ms` (millisecondes epoch,
    comme `dateReunion` du PMU, minuit de Paris). None si absent, pas un
    nombre (booléen, chaîne...), non fini (NaN, infini) ou hors de la plage
    des dates."""
    if isinstance(epoch_ms, bool) or not isinstance(epoch_ms, (int, float)):
        return None
    if isinstance(epoch_ms, float) and not math.isfinite(epoch_ms):
        return None
    try:
        return datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc).astimezone(PARIS).date()
    except (OverflowError, OSError, ValueError):
        # Hors de la plage des dates (valeur aberrante de l'API).
        return None


def jour_paris(instant: Optional[datetime] = None) -> date:
    """Jour de course de `instant` : sa date civile à Paris. None : maintenant
    (`maintenant_utc`) ; un instant naïf est lu comme UTC."""
    if instant is None:
        instant = maintenant_utc()
    return en_utc(instant).astimezone(PARIS).date()


class InstantUTC(TypeDecorator):
    """Instant (AD-12). PostgreSQL : `timestamptz`. SQLite : DATETIME, texte
    UTC naïf identique à l'existant (tris et comparaisons textuelles, comme
    `cree_le <= heure_depart`, inchangés). À l'écriture, une valeur consciente
    est convertie en UTC, une valeur naïve est prise pour de l'UTC ; une
    chaîne ISO 8601 est lue puis traitée de même ; une `date` seule ou tout
    autre type est refusé (TypeError). À la lecture, toujours UTC conscient."""

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect):
        return dialect.type_descriptor(DateTime(timezone=dialect.name == "postgresql"))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, str):
            # Sinon stockée telle quelle (décalage compris) : tris et
            # comparaisons textuelles faussés sur SQLite.
            value = datetime.fromisoformat(value)
        elif not isinstance(value, datetime):
            # Une `date` n'est pas un instant (minuit de quel fuseau ?).
            raise TypeError(f"InstantUTC attend un datetime, reçu {type(value).__name__} : {value!r}")
        value = en_utc(value)
        return value.replace(tzinfo=None) if dialect.name == "sqlite" else value

    def process_result_value(self, value, dialect):
        if value is None or not isinstance(value, datetime):
            return value
        return en_utc(value)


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
    Alembic). PostgreSQL : session en `timezone=UTC`, et
    `search_path=courses,public` sauf si `search_path=False` (Alembic : tout
    y est qualifié, et l'autogenerate ignorerait le schéma par défaut de la
    connexion). `kwargs` va à `create_engine` (ex. `poolclass`) ; un
    `connect_args` fourni est fusionné avec ces réglages (une `options`
    PostgreSQL existante est complétée, pas remplacée)."""
    connect_args = dict(kwargs.pop("connect_args", None) or {})
    if est_sqlite(url):
        connect_args.setdefault("check_same_thread", False)
        engine = create_engine(
            url,
            connect_args=connect_args,
            execution_options={"schema_translate_map": TRADUCTION_SQLITE},
            **kwargs,
        )
        event.listen(engine, "connect", _pragmas_sqlite if wal else _busy_timeout_sqlite)
        return engine
    if make_url(url).get_backend_name() == "postgresql":
        options = f"-c timezone={FUSEAU_SESSION_POSTGRESQL}"
        if search_path:
            options += f" -c search_path={SEARCH_PATH_POSTGRESQL}"
        existantes = connect_args.get("options")
        connect_args["options"] = f"{existantes} {options}" if existantes else options
        return create_engine(url, connect_args=connect_args, **kwargs)
    if connect_args:
        kwargs["connect_args"] = connect_args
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


def inclure_nom(nom, type_, parents) -> bool:
    """PostgreSQL : seuls les schémas de l'application sont comparés (pas
    `public`, où vit alembic_version, ni les schémas système). Le journal de
    la copie depuis SQLite (`migration_donnees`, story 7.2-B3) n'est pas un
    modèle : jamais comparé, jamais supprimé par un autogenerate."""
    if type_ == "schema":
        return nom in SCHEMAS and nom != SCHEMA_JOURNAL_MIGRATION
    if (parents or {}).get("schema_name") == SCHEMA_JOURNAL_MIGRATION:
        return False
    return True


def options_autogenerate(engine_ou_url) -> dict:
    """Options d'Alembic pour comparer les modèles à la base."""
    if est_sqlite(engine_ou_url):
        return {}
    return {"include_schemas": True, "include_name": inclure_nom}
