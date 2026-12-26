"""Environnement d'exécution (`APP_ENV`), partagé par l'api et la couche données.

Sans dépendance : la couche données (garde des comptes PostgreSQL, story
7.2-B1) l'importe sans importer `app.api`.
"""

import os
from typing import Optional

VARIABLE_ENVIRONNEMENT = "APP_ENV"
ENVIRONNEMENTS_PRODUCTION = frozenset({"production", "prod"})


def est_production(app_env: Optional[str] = None) -> bool:
    """Vrai si `app_env` (par défaut APP_ENV) désigne la production."""
    if app_env is None:
        app_env = os.environ.get(VARIABLE_ENVIRONNEMENT, "")
    return (app_env or "").strip().lower() in ENVIRONNEMENTS_PRODUCTION
