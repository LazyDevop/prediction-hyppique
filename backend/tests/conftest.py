"""Bases de test migrées par Alembic (story 7.1).

`Repository` ne crée plus le schéma : chaque test part d'une copie d'un
gabarit migré à `head` une seule fois par session (`upgrade head` est plus
lent qu'une copie de fichier). Importable depuis les modules de test :
`from conftest import repository_migre`."""

import atexit
import os
import shutil
import tempfile
from pathlib import Path
from typing import Union

from alembic import command

from app.data.migration import config_alembic
from app.data.repository import Repository

_gabarit = None


def _chemin_gabarit() -> Path:
    global _gabarit
    if _gabarit is None:
        dossier = tempfile.mkdtemp(prefix="gabarit_alembic_")
        atexit.register(shutil.rmtree, dossier, True)
        chemin = Path(dossier) / "head.db"
        command.upgrade(config_alembic(f"sqlite:///{chemin}"), "head")
        _gabarit = chemin
    return _gabarit


def creer_base_migree(chemin: Union[str, os.PathLike]) -> str:
    """Écrit à `chemin` une base vide à la révision head ; renvoie son URL."""
    shutil.copyfile(_chemin_gabarit(), chemin)
    return f"sqlite:///{chemin}"


def repository_migre(chemin: Union[str, os.PathLike]) -> Repository:
    return Repository(database_url=creer_base_migree(chemin))
