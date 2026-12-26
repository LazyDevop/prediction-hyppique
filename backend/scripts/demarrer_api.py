"""Démarrage de l'api (CMD du Dockerfile, story 7.1) : met la base à la
révision Alembic `head`, puis lance uvicorn. Seul ce script migre.

- base vide : `upgrade head`, sans sauvegarde ;
- base d'avant Alembic (tables, pas de `alembic_version`) : sauvegarde,
  dernier Repository._migrate(), estampille de la baseline, `upgrade head` ;
- base à `head` : rien ;
- base en retard : sauvegarde, `upgrade head`.

Aucune ligne perdue : le nombre de lignes de chaque table est comparé avant
et après. Une migration en échec (perte de lignes comprise) restaure la base
depuis la sauvegarde, journalise l'erreur, sort en code 1, ne lance pas
uvicorn et laisse la sauvegarde en place.

PostgreSQL (story 7.2-B1) : la migration se fait avec DATABASE_URL_MIGRATION
(`migration_user`), exigée et différente de DATABASE_URL ; puis le compte de
DATABASE_URL (`api_user`) passe la garde des comptes de service avant que
uvicorn ne démarre. Sinon : code 1, uvicorn non lancé.

Usage :
    python scripts/demarrer_api.py                 # migre puis lance uvicorn
    python scripts/demarrer_api.py --sans-serveur  # migre seulement
"""

import argparse
import logging
import os
import sys
from pathlib import Path
from typing import Callable, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from alembic import command  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from app.data import migration  # noqa: E402
from app.data.base_donnees import creer_moteur, est_sqlite  # noqa: E402
from app.data import comptes_postgresql  # noqa: E402
from app.data.comptes_postgresql import VARIABLE_URL_MIGRATION, endosser_proprietaire  # noqa: E402
from app.data.models import Base  # noqa: E402
from app.data.repository import DEFAULT_DATABASE_URL, Repository  # noqa: E402

logger = logging.getLogger("demarrer_api")

MESSAGE_ANCIEN_FORMAT_HORS_SQLITE = (
    "Base d'avant Alembic hors SQLite (tables sans alembic_version) : état inconnu, à examiner à la main"
)
COMMANDE_UVICORN = ["-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]


def preparer_base(url: str) -> str:
    """Met la base à `head` ; renvoie l'état trouvé (migration.VIDE, ...)."""
    # Repository() n'ouvre aucune connexion (creer_schema=False) : l'écouteur
    # ci-dessous est en place avant la première.
    repository = Repository(url)
    if not est_sqlite(repository.engine):
        if repository.engine.pool.checkedin() or repository.engine.pool.checkedout():
            raise RuntimeError("Connexion ouverte avant le SET ROLE de la migration")
        # migration_user n'hérite de rien (INHERIT FALSE) : l'état de la base
        # et les comptages se lisent sous `role_proprietaire`, comme les
        # révisions (alembic/env.py).
        event.listen(repository.engine, "connect", lambda connexion, _record: endosser_proprietaire(connexion))
    try:
        etat = migration.etat_base(repository.engine)
        head = migration.revision_head()
        logger.info("Base %s : %s (révision du code %s)", repository.engine.url.render_as_string(), etat, head)
        if etat == migration.A_JOUR:
            return etat
        if etat == migration.ANCIEN_FORMAT and not est_sqlite(repository.engine):
            # Une base d'avant Alembic n'a jamais existé que sur SQLite :
            # refusée avant toute sauvegarde ou écriture.
            raise RuntimeError(MESSAGE_ANCIEN_FORMAT_HORS_SQLITE)
        config = migration.config_alembic(url)
        if etat == migration.VIDE:
            command.upgrade(config, "head")
            _verifier_revision(repository, head)
        else:
            avant = migration.compter_lignes(repository.engine)
            sauvegarde = migration.sauvegarder(url, head)
            try:
                _migrer(repository, config, etat, avant, head)
            except BaseException:
                # La migration a pu estampiller head avant l'échec : sans
                # restauration, le redémarrage suivant servirait cette base.
                repository.engine.dispose()
                try:
                    migration.restaurer(url, sauvegarde)
                except Exception:
                    logger.exception("Restauration de %s en échec : restaurer la base à la main", sauvegarde)
                raise
        logger.info("Base migrée à la révision %s", head)
        return etat
    finally:
        repository.engine.dispose()


def _migrer(repository: Repository, config, etat: str, avant: dict, head: str) -> None:
    if etat == migration.ANCIEN_FORMAT:
        # Dernier passage de l'ancienne mise au format (create_all pour une
        # base plus ancienne encore, comme le faisait chaque Repository()
        # avant Alembic), puis estampille.
        Base.metadata.create_all(repository.engine)
        repository._migrate()
        command.stamp(config, migration.REVISION_BASELINE)
    command.upgrade(config, "head")
    apres = migration.compter_lignes(repository.engine)
    pertes = {t: (n, apres.get(t, 0)) for t, n in avant.items() if apres.get(t, 0) < n}
    if pertes:
        raise RuntimeError(f"Lignes perdues par la migration (avant, après) : {pertes}")
    logger.info("Lignes par table, inchangées : %s", apres)
    _verifier_revision(repository, head)


def _verifier_revision(repository: Repository, head: str) -> None:
    if not migration.revision_a_jour(repository.engine):
        raise RuntimeError(f"Base pas à {head} après la migration")


def url_de_migration(url: str) -> str:
    """URL avec laquelle migrer : `url` sur SQLite ; sur PostgreSQL,
    DATABASE_URL_MIGRATION, exigée, avec un autre utilisateur que DATABASE_URL
    (l'api ne sert jamais en propriétaire des tables) et la même base (même
    hôte, port et nom : l'api sert la base qui vient d'être migrée). Les
    messages ne reprennent jamais les URL (mots de passe)."""
    if est_sqlite(url):
        return url
    url_migration = os.environ.get(VARIABLE_URL_MIGRATION, "").strip()
    if not url_migration:
        raise RuntimeError(f"{VARIABLE_URL_MIGRATION} absente : exigée sur PostgreSQL (migration_user)")
    try:
        api, migrer = make_url(url.strip()), make_url(url_migration)
    except Exception:
        raise RuntimeError(f"DATABASE_URL ou {VARIABLE_URL_MIGRATION} illisible") from None
    if api.username == migrer.username:
        raise RuntimeError(
            f"{VARIABLE_URL_MIGRATION} et DATABASE_URL avec le même utilisateur ({api.username}) : "
            "l'api ne migre ni ne sert en propriétaire"
        )
    for partie, valeur_api, valeur_migration in (("hôte", api.host, migrer.host),
                                                ("port", api.port or 5432, migrer.port or 5432),
                                                ("base", api.database, migrer.database)):
        if valeur_api != valeur_migration:
            raise RuntimeError(
                f"{VARIABLE_URL_MIGRATION} et DATABASE_URL visent deux bases différentes ({partie} "
                f"{valeur_migration} / {valeur_api}) : l'api doit servir la base migrée"
            )
    return url_migration


def verifier_compte_api(url: str) -> None:
    """Garde des comptes de service sur l'URL de l'api (rien sur SQLite)."""
    engine = creer_moteur(url)
    try:
        comptes_postgresql.verifier_compte_service(engine)
    finally:
        engine.dispose()


def lancer_uvicorn() -> None:
    os.execv(sys.executable, [sys.executable] + COMMANDE_UVICORN)


def main(argv: Optional[List[str]] = None, lancer: Callable[[], None] = lancer_uvicorn) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Migre la base à head puis lance l'api")
    parser.add_argument("--sans-serveur", action="store_true", help="Migrer seulement, sans lancer uvicorn")
    args = parser.parse_args(argv)
    url = os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)
    try:
        url_migration = url_de_migration(url)
    except RuntimeError as erreur:
        logger.error("Configuration refusée : %s ; api non démarrée", erreur)
        return 1
    try:
        preparer_base(url_migration)
    except Exception:
        logger.exception("Migration de la base en échec : api non démarrée, sauvegarde conservée")
        return 1
    if args.sans_serveur:
        return 0
    try:
        verifier_compte_api(url)
    except comptes_postgresql.CompteRefuse as erreur:
        logger.error("%s ; api non démarrée", erreur)
        return 1
    except Exception:
        logger.exception("Compte de l'api invérifiable : api non démarrée")
        return 1
    lancer()
    return 0


if __name__ == "__main__":
    sys.exit(main())
