"""Bases de test migrées par Alembic (stories 7.1 et 7.2-A).

`Repository` ne crée plus le schéma : chaque test part d'une copie d'un
gabarit migré à `head` une seule fois par session (`upgrade head` est plus
lent qu'une copie). Importable depuis les modules de test :
`from conftest import repository_migre`.

Sans `TEST_POSTGRES_URL` : gabarit SQLite `head.db`, copié en fichier.
Avec `TEST_POSTGRES_URL` (ex. `postgresql+psycopg://postgres:test@localhost:55432/postgres`,
voir docs/postgresql-dev.md) : les mêmes aides rendent une base PostgreSQL,
créée par `CREATE DATABASE … TEMPLATE` depuis un gabarit migré à `head` ;
le chemin reçu est alors ignoré. Les bases créées pendant un test sont
supprimées à sa fin, les autres en fin de session.

PostgreSQL (story 7.2-B1) : les rôles NOLOGIN sont provisionnés comme en
production (`creer_roles` du script de provisionnement, sans utilisateur
LOGIN), et chaque base appartient à `role_proprietaire`. Les tests se
connectent en super-utilisateur : la garde des comptes des services
(`verifier_compte_service`) est donc désactivée par
GARDE_COMPTE_POSTGRESQL (fixture de session), sauf dans les tests qui la
vérifient."""

import atexit
import functools
import itertools
import logging
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Union

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url

from app.data.comptes_postgresql import ROLE_PROPRIETAIRE, VALEUR_ECHAPPEMENT, VARIABLE_ECHAPPEMENT
from app.data.migration import config_alembic
from app.data.repository import Repository

URL_POSTGRES_TEST: Optional[str] = os.environ.get("TEST_POSTGRES_URL") or None
RAISON_SANS_POSTGRES = "PostgreSQL non configuré : définir TEST_POSTGRES_URL (docs/postgresql-dev.md)"
PREFIXE_COMMUN = "test72a_"
PREFIXE_BASES = f"{PREFIXE_COMMUN}{os.getpid()}_"
logger = logging.getLogger("tests.conftest")

_gabarit = None  # SQLite : chemin de head.db
_gabarit_pg: Optional[str] = None  # PostgreSQL : nom de la base gabarit
_admin: Optional[Engine] = None
_compteur = itertools.count()
_bases_postgres: List[str] = []


@pytest.fixture(scope="session", autouse=True)
def _garde_des_comptes_desactivee():
    """PostgreSQL : les tests se connectent en super-utilisateur, refusé par
    la garde des comptes ; elle est désactivée pour la session (pytest
    chargé, APP_ENV hors production), puis la variable est remise en état.
    Les tests de la garde la retirent (monkeypatch)."""
    if not postgres_actif():
        yield
        return
    avant = os.environ.get(VARIABLE_ECHAPPEMENT)
    os.environ[VARIABLE_ECHAPPEMENT] = VALEUR_ECHAPPEMENT
    try:
        yield
    finally:
        if avant is None:
            os.environ.pop(VARIABLE_ECHAPPEMENT, None)
        else:
            os.environ[VARIABLE_ECHAPPEMENT] = avant


@pytest.fixture(autouse=True)
def _battement_temporaire(tmp_path_factory, monkeypatch):
    """Story 7.2-B2b : les boucles battent (app/jobs/battement.py) dans un
    fichier temporaire propre à chaque test, jamais dans /tmp/battement."""
    monkeypatch.setenv("BATTEMENT_FICHIER", str(tmp_path_factory.mktemp("battement") / "battement"))


def postgres_actif() -> bool:
    return URL_POSTGRES_TEST is not None


def _chemin_gabarit() -> Path:
    global _gabarit
    if _gabarit is None:
        dossier = tempfile.mkdtemp(prefix="gabarit_alembic_")
        atexit.register(shutil.rmtree, dossier, True)
        chemin = Path(dossier) / "head.db"
        command.upgrade(config_alembic(f"sqlite:///{chemin}"), "head")
        _gabarit = chemin
    return _gabarit


# -- PostgreSQL

def _moteur_admin() -> Engine:
    """Connexion à la base de TEST_POSTGRES_URL, pour CREATE/DROP DATABASE."""
    global _admin
    if _admin is None:
        _admin = create_engine(URL_POSTGRES_TEST, isolation_level="AUTOCOMMIT")
        atexit.register(_supprimer_toutes_bases)
    return _admin


def url_base_postgres(nom: str) -> str:
    return make_url(URL_POSTGRES_TEST).set(database=nom).render_as_string(hide_password=False)


def supprimer_base_postgres(nom: str) -> None:
    with _moteur_admin().connect() as connexion:
        connexion.execute(text(f'DROP DATABASE IF EXISTS "{nom}" WITH (FORCE)'))


def _supprimer_sans_echouer(nom: str) -> None:
    try:
        supprimer_base_postgres(nom)
    except Exception:
        logger.warning("Base de test PostgreSQL %s non supprimée", nom, exc_info=True)


def _supprimer_toutes_bases() -> None:
    for nom in reversed(_bases_postgres):
        _supprimer_sans_echouer(nom)
    _bases_postgres.clear()
    if _gabarit_pg is not None:
        _supprimer_sans_echouer(_gabarit_pg)
    if _admin is not None:
        _admin.dispose()


def _balayer_bases_restantes() -> None:
    """Bases test72a_* laissées par une session précédente (interrompue).
    Sans FORCE : une base encore ouverte par une autre session en cours est
    laissée, avec un avertissement."""
    with _moteur_admin().connect() as connexion:
        noms = [r[0] for r in connexion.execute(
            text("SELECT datname FROM pg_database WHERE datname LIKE :p"), {"p": PREFIXE_COMMUN.replace("_", "\\_") + "%"},
        ) if not r[0].startswith(PREFIXE_BASES)]
    for nom in noms:
        try:
            with _moteur_admin().connect() as connexion:
                connexion.execute(text(f'DROP DATABASE IF EXISTS "{nom}"'))
            logger.info("Base de test restante supprimée : %s", nom)
        except Exception:
            logger.warning("Base de test restante %s non supprimée (encore utilisée ?)", nom, exc_info=True)


@functools.lru_cache(maxsize=1)
def _charger_provisionnement():
    """scripts/provisionner_postgresql.py (hors paquet), chargé une fois."""
    import importlib.util

    chemin = Path(__file__).resolve().parents[1] / "scripts" / "provisionner_postgresql.py"
    spec = importlib.util.spec_from_file_location("provisionner_postgresql", chemin)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def provisionner_roles() -> None:
    """Rôles NOLOGIN du serveur de test, comme le script d'administration."""
    with _moteur_admin().connect() as connexion:
        _charger_provisionnement().creer_roles(connexion.connection.driver_connection)


def creer_base_vide_postgres(nom: str, template: Optional[str] = None) -> None:
    """CREATE DATABASE, propriétaire `role_proprietaire` (comme en production)."""
    gabarit = f' TEMPLATE "{template}"' if template else ""
    with _moteur_admin().connect() as connexion:
        connexion.execute(text(f'CREATE DATABASE "{nom}"{gabarit} OWNER {ROLE_PROPRIETAIRE}'))


def _gabarit_postgres() -> str:
    global _gabarit_pg
    if _gabarit_pg is None:
        _balayer_bases_restantes()
        provisionner_roles()
        nom = f"{PREFIXE_BASES}gabarit"
        supprimer_base_postgres(nom)
        creer_base_vide_postgres(nom)
        try:
            command.upgrade(config_alembic(url_base_postgres(nom)), "head")
        except BaseException:
            _supprimer_sans_echouer(nom)
            raise
        _gabarit_pg = nom
    return _gabarit_pg


def creer_base_postgres() -> str:
    """Nouvelle base PostgreSQL vide à head ; renvoie son URL."""
    gabarit = _gabarit_postgres()
    nom = f"{PREFIXE_BASES}{next(_compteur)}"
    creer_base_vide_postgres(nom, template=gabarit)
    _bases_postgres.append(nom)
    return url_base_postgres(nom)


@pytest.fixture(autouse=True)
def _bases_postgres_du_test():
    """Supprime à la fin du test les bases PostgreSQL qu'il a créées (sinon les
    connexions gardées par les pools épuiseraient max_connections)."""
    if not postgres_actif():
        yield
        return
    avant = len(_bases_postgres)
    yield
    for nom in _bases_postgres[avant:]:
        supprimer_base_postgres(nom)
    del _bases_postgres[avant:]


# -- aides communes aux deux dialectes

def utc(*args: int) -> datetime:
    """Instant UTC conscient (story 7.2-C) : `utc(2026, 11, 23, 14, 5)`. Les
    instants relus en base le sont toujours ; écrire un instant naïf reste
    permis (pris pour de l'UTC)."""
    return datetime(*args, tzinfo=timezone.utc)


def creer_base_migree(chemin: Union[str, os.PathLike]) -> str:
    """Base vide à la révision head ; renvoie son URL. SQLite : écrite à
    `chemin`. PostgreSQL (TEST_POSTGRES_URL) : nouvelle base, `chemin` ignoré."""
    if postgres_actif():
        return creer_base_postgres()
    return creer_base_sqlite_migree(chemin)


def repository_migre(chemin: Union[str, os.PathLike]) -> Repository:
    return Repository(database_url=creer_base_migree(chemin))


def creer_base_sqlite_migree(chemin: Union[str, os.PathLike]) -> str:
    """Toujours SQLite, même avec TEST_POSTGRES_URL : pour les tests propres
    au fichier SQLite (sauvegardes, ancienne mise au format)."""
    shutil.copyfile(_chemin_gabarit(), chemin)
    return f"sqlite:///{chemin}"


def repository_sqlite_migre(chemin: Union[str, os.PathLike]) -> Repository:
    return Repository(database_url=creer_base_sqlite_migree(chemin))
