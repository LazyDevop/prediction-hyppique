"""Migrations du schéma serveur par Alembic (story 7.1).

Seul le démarrage de l'api (scripts/demarrer_api.py) migre : sauvegarde,
dernier passage de Repository._migrate() sur une base d'avant Alembic,
estampille de la baseline, puis `upgrade head`. Les autres services et jobs
n'écrivent rien tant que la base n'est pas à la révision `head` du code :
les boucles attendent et réessaient, les jobs ponctuels sortent en erreur.
"""

import logging
import os
import shutil
import sqlite3
import time
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, Optional

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine, make_url

from app.data.base_donnees import schemas_applicatifs, schema_version
from app.data import comptes_postgresql

logger = logging.getLogger(__name__)

RACINE_BACKEND = Path(__file__).resolve().parents[2]
CHEMIN_ALEMBIC_INI = RACINE_BACKEND / "alembic.ini"
# Révision estampillée sur une base d'avant Alembic après son dernier _migrate().
REVISION_BASELINE = "0001_baseline"
TABLE_VERSION = "alembic_version"
# Sauvegardes gardées (la base fait ~1,9 Go : jamais une copie par redémarrage).
NB_SAUVEGARDES = 3
DELAI_ATTENTE_SECONDES = 60.0
CODE_BASE_NON_A_JOUR = 3
# Place libre exigée avant une sauvegarde, en multiple de la taille de la base.
MARGE_ESPACE_SAUVEGARDE = 1.2

# États d'une base au démarrage de l'api.
VIDE = "vide"
ANCIEN_FORMAT = "ancien_format"
A_JOUR = "a_jour"
EN_RETARD = "en_retard"


def config_alembic(url: str) -> Config:
    config = Config(str(CHEMIN_ALEMBIC_INI))
    # Passée en attribut, pas en option : une URL contenant « % » casserait
    # l'interpolation de ConfigParser.
    config.attributes["url"] = url
    return config


@lru_cache(maxsize=1)
def _script() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(str(CHEMIN_ALEMBIC_INI)))


def revision_head() -> str:
    return _script().get_current_head()


def _revisions_estampillees(engine: Engine) -> Optional[list]:
    """Lignes de alembic_version, None si la table n'existe pas. Lues en SQL
    direct : MigrationContext journalise deux lignes INFO à chaque appel, et
    les services vérifient à chaque passe."""
    schema = schema_version(engine)
    with engine.connect() as connexion:
        if not inspect(connexion).has_table(TABLE_VERSION, schema=schema):
            return None
        return [r[0] for r in connexion.execute(text(f"SELECT version_num FROM {_qualifier(schema, TABLE_VERSION)}"))]


def revision_base(engine: Engine) -> Optional[str]:
    """Révision estampillée dans la base, None si elle n'en a pas."""
    revisions = _revisions_estampillees(engine)
    if revisions and len(revisions) > 1:
        raise RuntimeError(f"Plusieurs révisions estampillées : {revisions}")
    return revisions[0] if revisions else None


def revision_connue(revision: str) -> bool:
    try:
        return _script().get_revision(revision) is not None
    except CommandError:
        return False


def message_revision_inconnue(revision: str) -> str:
    return (f"Base à la révision {revision}, inconnue du code (code à {revision_head()}) : "
            "redéployer une image à jour ou restaurer une sauvegarde")


def revision_a_jour(engine: Engine) -> bool:
    return revision_base(engine) == revision_head()


def _qualifier(schema: Optional[str], table: str) -> str:
    return f'"{schema}"."{table}"' if schema else f'"{table}"'


def _tables(engine: Engine):
    """(schéma, table) de l'application, sans alembic_version : schéma None
    sur SQLite, chacun de `courses`, `comptes` et `audit` sur PostgreSQL."""
    inspecteur = inspect(engine)
    return sorted(
        (schema, table)
        for schema in schemas_applicatifs(engine)
        for table in inspecteur.get_table_names(schema=schema)
        if table != TABLE_VERSION
    )


def _nom(schema: Optional[str], table: str) -> str:
    return f"{schema}.{table}" if schema else table


def tables_applicatives(engine: Engine):
    """Tables de l'application : noms seuls sur SQLite, « schéma.table » sur
    PostgreSQL (les trois schémas)."""
    return [_nom(schema, table) for schema, table in _tables(engine)]


def etat_base(engine: Engine) -> str:
    if _revisions_estampillees(engine) == []:
        # Ni une base d'avant Alembic (pas de _migrate ni d'estampille sur
        # elle), ni une base à jour : état incohérent, à examiner à la main.
        raise RuntimeError(
            f"Table {TABLE_VERSION} présente mais vide : base dans un état inconnu, "
            "estampiller la bonne révision à la main ou restaurer une sauvegarde"
        )
    revision = revision_base(engine)
    if revision is None:
        return ANCIEN_FORMAT if tables_applicatives(engine) else VIDE
    if revision == revision_head():
        return A_JOUR
    if not revision_connue(revision):
        raise RuntimeError(message_revision_inconnue(revision))
    return EN_RETARD


def compter_lignes(engine: Engine) -> Dict[str, int]:
    """Lignes par table de l'application (garde contre une migration qui en
    perdrait), clés comme tables_applicatives."""
    with engine.connect() as connexion:
        return {
            _nom(schema, table): connexion.execute(text(f"SELECT COUNT(*) FROM {_qualifier(schema, table)}")).scalar()
            for schema, table in _tables(engine)
        }


# -- sauvegarde

MESSAGE_SAUVEGARDE_POSTGRESQL = (
    "Sauvegarde avant migration impossible sur PostgreSQL : elle arrive avec la story 7.2-B (pg_dump). "
    "Aucune migration sans sauvegarde"
)


def chemin_base_sqlite(url: str) -> Path:
    url_sa = make_url(url)
    if url_sa.get_backend_name() == "postgresql":
        raise RuntimeError(MESSAGE_SAUVEGARDE_POSTGRESQL)
    if url_sa.get_backend_name() != "sqlite" or not url_sa.database or url_sa.database == ":memory:":
        raise RuntimeError(f"Sauvegarde prévue pour un fichier SQLite seulement : {url_sa.render_as_string()}")
    return Path(url_sa.database).resolve()


def sauvegardes(base: Path):
    """Sauvegardes de cette base, de la plus ancienne à la plus récente."""
    return sorted(base.parent.glob(f"{base.name}.avant-*.bak"), key=lambda p: (p.stat().st_mtime, p.name))


def sauvegarder(url: str, revision_cible: str) -> Path:
    """Copie la base (API de sauvegarde SQLite, cohérente même en WAL et
    pendant une écriture concurrente) en `<base>.avant-<révision>.bak`, puis
    ne garde que les NB_SAUVEGARDES plus récentes.

    Une sauvegarde déjà présente pour cette révision est conservée telle
    quelle : elle date d'avant une tentative précédente (une migration en
    échec redémarre en boucle, ses copies ne doivent pas évincer celle-là)."""
    base = chemin_base_sqlite(url)
    cible = base.with_name(f"{base.name}.avant-{revision_cible}.bak")
    if cible.exists():
        logger.warning("Sauvegarde %s déjà présente (tentative précédente) : conservée, pas de nouvelle copie", cible)
        return cible
    temporaire = cible.with_name(cible.name + ".tmp")
    # Laissé par une sauvegarde tuée (SIGKILL) : illisible comme base SQLite,
    # il ferait échouer la copie, et il occupe la place à vérifier.
    temporaire.unlink(missing_ok=True)
    taille = sum(f.stat().st_size for f in (base, base.with_name(base.name + "-wal")) if f.exists())
    libre = shutil.disk_usage(cible.parent).free
    if libre < MARGE_ESPACE_SAUVEGARDE * taille:
        raise RuntimeError(
            f"Place insuffisante pour sauvegarder la base : {libre} octets libres dans {cible.parent}, "
            f"{MARGE_ESPACE_SAUVEGARDE} x {taille} exigés ; libérer de la place puis redémarrer"
        )
    debut = time.monotonic()
    try:
        _copier_sqlite(base, temporaire)
        # Renommage atomique : jamais de .bak tronqué compté parmi les sauvegardes.
        os.replace(temporaire, cible)
    except BaseException:
        try:
            temporaire.unlink()
        except FileNotFoundError:
            pass
        raise
    logger.info("Base sauvegardée : %s (%.0f s)", cible, time.monotonic() - debut)
    # La copie du jour n'est jamais évincée, même si une ancienne porte une
    # date de modification plus récente (horloge décalée, copie restaurée).
    anciennes = [p for p in sauvegardes(base) if p != cible]
    for ancienne in anciennes[:max(0, len(anciennes) - (NB_SAUVEGARDES - 1))]:
        try:
            ancienne.unlink()
        except OSError:
            # La sauvegarde du jour est faite : une ancienne impossible à
            # supprimer ne bloque pas la migration.
            logger.warning("Ancienne sauvegarde impossible à supprimer : %s", ancienne, exc_info=True)
            continue
        logger.info("Ancienne sauvegarde supprimée : %s", ancienne)
    return cible


def _copier_sqlite(source_chemin: Path, destination_chemin: Path) -> None:
    """Copie par l'API de sauvegarde SQLite : cohérente en WAL, et la
    destination (fichier et journal) est réécrite page par page."""
    source = sqlite3.connect(str(source_chemin), timeout=30)
    try:
        destination = sqlite3.connect(str(destination_chemin), timeout=30)
        try:
            source.backup(destination)
        finally:
            destination.close()
    finally:
        source.close()


def restaurer(url: str, sauvegarde: Path) -> None:
    """Remet la base dans l'état de `sauvegarde` (migration en échec) : elle
    redevient pas à jour, donc les services n'écrivent rien et l'api ne
    redémarre pas dessus."""
    base = chemin_base_sqlite(url)
    _copier_sqlite(sauvegarde, base)
    logger.warning("Base restaurée depuis %s", sauvegarde)


# -- garde des services et jobs

def base_a_jour_sinon_signaler(repository) -> bool:
    """Vrai si le compte de connexion convient à un service (PostgreSQL,
    story 7.2-B1) et si la base est à `head` ; sinon journalise l'erreur (et
    rien ne doit être écrit)."""
    try:
        comptes_postgresql.verifier_compte_service(repository.engine)
    except comptes_postgresql.CompteRefuse as erreur:
        logger.error("%s ; aucune écriture", erreur)
        return False
    except Exception:
        logger.exception("Compte de connexion invérifiable : aucune écriture")
        return False
    try:
        if repository.revision_a_jour():
            return True
        revision = revision_base(repository.engine)
    except Exception:
        logger.exception("Révision de la base illisible : aucune écriture")
        return False
    if revision is not None and not revision_connue(revision):
        logger.error("%s ; aucune écriture", message_revision_inconnue(revision))
    else:
        logger.error(
            "Base à la révision %r, code à %r : aucune écriture tant que le démarrage de l'api ne l'a pas migrée",
            revision, revision_head(),
        )
    return False


def attendre_base_a_jour(repository, attendre: Callable[[float], None] = time.sleep,
                         delai: float = DELAI_ATTENTE_SECONDES) -> None:
    """Pour les services en boucle : attend que la base soit à `head`."""
    while not base_a_jour_sinon_signaler(repository):
        attendre(delai)


def exiger_base_a_jour(repository) -> None:
    """Pour les jobs ponctuels : sort en erreur si la base n'est pas à `head`."""
    if not base_a_jour_sinon_signaler(repository):
        raise SystemExit(CODE_BASE_NON_A_JOUR)
