"""Comptes PostgreSQL des services et leur vérification au démarrage (story 7.2-B1).

Modèle (anomalie E1 de l'audit du 2026-12-26 : le propriétaire des tables
échappait à la RLS) :

- `role_proprietaire` (NOLOGIN) possède la base, les schémas et tous les
  objets ; il est soumis à la RLS forcée (révision 0005), avec des politiques
  SELECT et INSERT seulement.
- `migration_user` est membre de `role_proprietaire` sans en hériter
  (`INHERIT FALSE, SET TRUE`) : il ne possède rien tant qu'il n'a pas fait
  `SET ROLE role_proprietaire`, ce que seuls alembic/env.py et le démarrage
  de l'api font.
- Un utilisateur LOGIN par service, membre de son seul rôle applicatif
  (`INHERIT TRUE, SET FALSE`).

Rôles et utilisateurs sont créés une fois par serveur par
`scripts/provisionner_postgresql.py` (PostgreSQL 16 au moins : options
INHERIT/SET des appartenances). `verifier_compte_service` refuse, avant toute
écriture, un service connecté avec un compte qui contournerait la RLS ou les
droits (voir `raison_refus`). Sur SQLite, rien à vérifier.
"""

import logging
import os
import sys
import weakref
from typing import Dict, Tuple

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.data.base_donnees import SCHEMAS, est_sqlite
from app.environnement import est_production

logger = logging.getLogger(__name__)

ROLE_PROPRIETAIRE = "role_proprietaire"
ROLE_INGESTION = "role_ingestion"
ROLE_COTES = "role_cotes"
ROLE_PRONOSTICS = "role_pronostics"
ROLE_API = "role_api"
ROLE_BACKOFFICE = "role_backoffice"
ROLES_APPLICATIFS: Tuple[str, ...] = (ROLE_INGESTION, ROLE_COTES, ROLE_PRONOSTICS, ROLE_API, ROLE_BACKOFFICE)
# Tous NOLOGIN, NOSUPERUSER, NOBYPASSRLS, NOCREATEDB, NOCREATEROLE.
ROLES_NOLOGIN: Tuple[str, ...] = (ROLE_PROPRIETAIRE,) + ROLES_APPLICATIFS

UTILISATEUR_MIGRATION = "migration_user"
# Clé de la variable `DATABASE_URL_<CLÉ>` -> (utilisateur LOGIN, rôle dont il est membre).
UTILISATEURS: Dict[str, Tuple[str, str]] = {
    "MIGRATION": (UTILISATEUR_MIGRATION, ROLE_PROPRIETAIRE),
    "INGESTION": ("ingestion_user", ROLE_INGESTION),
    "COTES": ("cotes_user", ROLE_COTES),
    "PRONOSTICS": ("pronostics_user", ROLE_PRONOSTICS),
    "API": ("api_user", ROLE_API),
    "BACKOFFICE": ("backoffice_user", ROLE_BACKOFFICE),
}
LIMITE_CONNEXIONS = 20
PREFIXE_VARIABLE_URL = "DATABASE_URL_"
VARIABLE_URL_MIGRATION = f"{PREFIXE_VARIABLE_URL}MIGRATION"

# Compte de sauvegarde (story 7.2-B2a) : lecture seule de toutes les données
# (`pg_read_all_data`), BYPASSRLS (sous FORCE RLS, `pg_dump` doit tout voir ou
# échouer : un dump filtré par les politiques serait incomplet sans le dire),
# 2 connexions (celle qui exporte l'instantané et celle de `pg_dump`).
# NOSUPERUSER NOCREATEDB NOCREATEROLE, aucun autre rôle, ne possède rien.
# BYPASSRLS le fait refuser par `raison_refus` : il ne sert jamais un service.
CLE_SAUVEGARDE = "SAUVEGARDE"
UTILISATEUR_SAUVEGARDE = "sauvegarde_user"
ROLE_LECTURE_TOTALE = "pg_read_all_data"
LIMITE_CONNEXIONS_SAUVEGARDE = 2
VARIABLE_URL_SAUVEGARDE = f"{PREFIXE_VARIABLE_URL}{CLE_SAUVEGARDE}"
# Tous les utilisateurs LOGIN écrits par le provisionnement : ceux des
# services et de la migration, puis celui de la sauvegarde.
COMPTES_LOGIN: Dict[str, Tuple[str, str]] = {
    **UTILISATEURS, CLE_SAUVEGARDE: (UTILISATEUR_SAUVEGARDE, ROLE_LECTURE_TOTALE),
}
SCRIPT_PROVISIONNEMENT = "scripts/provisionner_postgresql.py"
# `GRANT … WITH INHERIT …, SET …` et pg_has_role(…, 'SET') : PostgreSQL 16.
VERSION_MINIMALE = 160000
MESSAGE_VERSION = "PostgreSQL 16 ou plus récent exigé (options INHERIT et SET des appartenances), serveur en {}"

# Échappement réservé aux tests (conftest, mode PostgreSQL : ils se connectent
# en super-utilisateur). Pris en compte seulement si pytest est chargé et
# qu'APP_ENV n'est pas la production.
VARIABLE_ECHAPPEMENT = "GARDE_COMPTE_POSTGRESQL"
VALEUR_ECHAPPEMENT = "desactivee-pour-tests"

# Moteurs dont le compte a été accepté : plus de connexion à chaque passe des
# boucles. Un refus n'est jamais mémorisé.
_acceptes: "weakref.WeakSet[Engine]" = weakref.WeakSet()


class CompteRefuse(RuntimeError):
    """Le compte de connexion d'un service contournerait la RLS ou les droits."""


class MigrationRefusee(RuntimeError):
    """L'utilisateur connecté ne peut pas endosser `role_proprietaire`."""


def version_insuffisante(version: int) -> bool:
    return version < VERSION_MINIMALE


def endosser_proprietaire(dbapi_connection) -> None:
    """`SET ROLE role_proprietaire` sur une connexion psycopg (migration
    seulement : alembic/env.py et le démarrage de l'api), validé aussitôt
    (SET ROLE vaut pour la session). MigrationRefusee si le serveur est
    antérieur à PostgreSQL 16 ou si l'utilisateur ne peut pas endosser le
    rôle, avec un message qui nomme le script de provisionnement."""
    try:
        version = dbapi_connection.info.server_version
        if version_insuffisante(version):
            raise MigrationRefusee(MESSAGE_VERSION.format(version))
        with dbapi_connection.cursor() as curseur:
            # CASE : pg_has_role lève une erreur sur un rôle inexistant.
            curseur.execute(
                "SELECT session_user, CASE WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %(r)s) "
                "THEN pg_has_role(%(r)s, 'SET') ELSE false END",
                {"r": ROLE_PROPRIETAIRE},
            )
            utilisateur, peut = curseur.fetchone()
            if not peut:
                raise MigrationRefusee(
                    f"Migration refusée : {utilisateur} ne peut pas faire SET ROLE {ROLE_PROPRIETAIRE}. "
                    f"Créer les rôles et les utilisateurs avec {SCRIPT_PROVISIONNEMENT} (administrateur), "
                    f"puis migrer avec {VARIABLE_URL_MIGRATION} (migration_user)"
                )
            curseur.execute(f"SET ROLE {ROLE_PROPRIETAIRE}")
    except BaseException:
        dbapi_connection.rollback()
        raise
    dbapi_connection.commit()


def echappement_actif() -> bool:
    """Vrai seulement si GARDE_COMPTE_POSTGRESQL vaut la valeur de test, que
    pytest est chargé et qu'APP_ENV n'est pas la production."""
    if os.environ.get(VARIABLE_ECHAPPEMENT) != VALEUR_ECHAPPEMENT:
        return False
    if est_production():
        logger.error("%s ignorée : APP_ENV est en production, la garde des comptes s'applique", VARIABLE_ECHAPPEMENT)
        return False
    if "pytest" not in sys.modules:
        logger.error("%s ignorée hors des tests : la garde des comptes s'applique", VARIABLE_ECHAPPEMENT)
        return False
    logger.warning("Garde des comptes PostgreSQL désactivée (%s, tests seulement)", VARIABLE_ECHAPPEMENT)
    return True


# Appartenance directe ou indirecte, héritée ou non.
_MEMBRE = "(pg_has_role(:u, {oid}, 'MEMBER') OR pg_has_role(:u, {oid}, 'USAGE'))"

_ATTRIBUTS = text(
    "SELECT r.rolname, r.rolsuper, r.rolbypassrls, r.rolcreaterole, r.rolcreatedb "
    "FROM pg_roles r WHERE r.rolname IN (session_user, current_user)"
)
_APPARTENANCES = text(
    "SELECT g.rolname FROM pg_roles g WHERE g.rolname <> :u AND " + _MEMBRE.format(oid="g.oid") + " ORDER BY 1"
)
_POSSEDE = text(
    "SELECT objet FROM ("
    " SELECT 'table ' || n.nspname || '.' || c.relname AS objet, c.relowner AS proprietaire FROM pg_class c"
    "  JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = ANY(:schemas)"
    " UNION ALL SELECT 'fonction ' || n.nspname || '.' || p.proname, p.proowner FROM pg_proc p"
    "  JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = ANY(:schemas)"
    " UNION ALL SELECT 'schéma ' || n.nspname, n.nspowner FROM pg_namespace n WHERE n.nspname = ANY(:schemas)"
    " UNION ALL SELECT 'base ' || d.datname, d.datdba FROM pg_database d WHERE d.datname = current_database()"
    ") o WHERE " + _MEMBRE.format(oid="o.proprietaire") + " ORDER BY 1 LIMIT 1"
)


def raison_refus(connexion) -> str:
    """Raison pour laquelle le compte de `connexion` ne peut pas servir un
    service ; chaîne vide s'il convient. Refusé : `role_proprietaire` absent ;
    utilisateur de session ou courant super-utilisateur, BYPASSRLS,
    CREATEROLE ou CREATEDB ; membre (directement ou non) de
    `role_proprietaire` ou de tout autre rôle que son unique rôle applicatif
    (pg_read_all_data, pg_write_all_data…) ; propriétaire, lui ou l'un de ses
    rôles, d'une table, fonction ou d'un schéma de `courses`, `comptes` ou
    `audit`, ou de la base."""
    session, courant = connexion.execute(text("SELECT session_user, current_user")).one()
    existe = connexion.execute(
        text("SELECT count(*) FROM pg_roles WHERE rolname = :r"), {"r": ROLE_PROPRIETAIRE}
    ).scalar()
    if not existe:
        return f"rôle {ROLE_PROPRIETAIRE} absent : lancer {SCRIPT_PROVISIONNEMENT} (administrateur)"
    for nom, super_utilisateur, bypassrls, createrole, createdb in connexion.execute(_ATTRIBUTS):
        for actif, attribut in ((super_utilisateur, None), (bypassrls, "BYPASSRLS"),
                                (createrole, "CREATEROLE"), (createdb, "CREATEDB")):
            if actif:
                return f"{nom} est super-utilisateur" if attribut is None else f"{nom} a l'attribut {attribut}"
    for nom in dict.fromkeys((session, courant)):
        roles = connexion.execute(_APPARTENANCES, {"u": nom}).scalars().all()
        if ROLE_PROPRIETAIRE in roles:
            return f"{nom} est membre de {ROLE_PROPRIETAIRE} (compte de migration)"
        objet = connexion.execute(_POSSEDE, {"schemas": list(SCHEMAS), "u": nom}).scalar()
        if objet is not None:
            return f"{nom} possède {objet} (directement ou par appartenance)"
        autres = [r for r in roles if r not in ROLES_APPLICATIFS]
        if autres:
            return f"{nom} est membre de {', '.join(autres)}, hors des rôles applicatifs"
        applicatifs = [r for r in roles if r in ROLES_APPLICATIFS]
        if len(applicatifs) != 1:
            detail = ", ".join(applicatifs) if applicatifs else "aucun"
            return f"{nom} doit être membre d'exactement un rôle applicatif ({detail})"
    return ""


def verifier_compte_service(engine: Engine) -> None:
    """Lève CompteRefuse si le compte de `engine` ne peut pas servir un
    service (PostgreSQL seulement). Le message nomme la raison. Un compte
    accepté l'est une fois pour toutes pour ce moteur."""
    if est_sqlite(engine) or engine in _acceptes or echappement_actif():
        return
    with engine.connect() as connexion:
        raison = raison_refus(connexion)
    if raison:
        raise CompteRefuse(f"Compte PostgreSQL refusé pour un service : {raison}")
    _acceptes.add(engine)
