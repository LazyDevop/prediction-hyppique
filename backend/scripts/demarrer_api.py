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

from app.data import migration  # noqa: E402
from app.data.base_donnees import est_sqlite  # noqa: E402
from app.data.models import Base  # noqa: E402
from app.data.repository import DEFAULT_DATABASE_URL, Repository  # noqa: E402

logger = logging.getLogger("demarrer_api")

MESSAGE_ANCIEN_FORMAT_HORS_SQLITE = (
    "Base d'avant Alembic hors SQLite (tables sans alembic_version) : état inconnu, à examiner à la main"
)
COMMANDE_UVICORN = ["-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]


def preparer_base(url: str) -> str:
    """Met la base à `head` ; renvoie l'état trouvé (migration.VIDE, ...)."""
    repository = Repository(url)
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


def lancer_uvicorn() -> None:
    os.execv(sys.executable, [sys.executable] + COMMANDE_UVICORN)


def main(argv: Optional[List[str]] = None, lancer: Callable[[], None] = lancer_uvicorn) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Migre la base à head puis lance l'api")
    parser.add_argument("--sans-serveur", action="store_true", help="Migrer seulement, sans lancer uvicorn")
    args = parser.parse_args(argv)
    url = os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)
    try:
        preparer_base(url)
    except Exception:
        logger.exception("Migration de la base en échec : api non démarrée, sauvegarde conservée")
        return 1
    if not args.sans_serveur:
        lancer()
    return 0


if __name__ == "__main__":
    sys.exit(main())
