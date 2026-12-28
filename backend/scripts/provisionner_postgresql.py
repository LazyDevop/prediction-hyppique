"""Provisionnement d'un serveur PostgreSQL : rôles, utilisateurs LOGIN, base (story 7.2-B1).

Lancé une fois par serveur par un administrateur, avec une URL de
super-utilisateur lue dans POSTGRES_ADMIN_URL ; idempotent. PostgreSQL 16 au
moins (options INHERIT et SET des appartenances).

- Rôles NOLOGIN : `role_proprietaire` et les cinq rôles applicatifs, tous
  NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE.
- Utilisateurs LOGIN (mêmes attributs, `CONNECTION LIMIT 20`) :
  `migration_user` membre de `role_proprietaire` (INHERIT FALSE, SET TRUE) ;
  un utilisateur par service, membre de son rôle (INHERIT TRUE, SET FALSE).
- Story 7.2-B2a : `sauvegarde_user` (`DATABASE_URL_SAUVEGARDE`), membre du
  seul rôle prédéfini `pg_read_all_data` (INHERIT TRUE, SET FALSE),
  BYPASSRLS (un `pg_dump` sous FORCE RLS voit tout ou échoue), NOSUPERUSER
  NOCREATEDB NOCREATEROLE, `CONNECTION LIMIT 2` ; il ne possède rien.
- Base : créée `OWNER role_proprietaire` si absente, refusée si elle existe
  avec un autre propriétaire ; CONNECT et TEMPORARY retirés à PUBLIC,
  CONNECT accordé aux sept utilisateurs.
- Mots de passe : `secrets.token_urlsafe(32)`, envoyés au serveur sous forme
  de vérificateur SCRAM seulement, jamais en clair. Ils ne sont écrits que
  dans le fichier de sortie (une ligne `DATABASE_URL_<SERVICE>` par
  utilisateur, mode 0600), qui doit être ignoré par git. Jamais affichés ni
  journalisés.

Ordre, pour ne jamais perdre un mot de passe :
1. toutes les vérifications d'abord (cible ignorée par git et pas un lien
   symbolique, super-utilisateur, PostgreSQL >= 16, propriétaire de la base,
   aucune autre appartenance des sept utilisateurs) : un refus ne change rien ;
2. le fichier est la référence : mots de passe lus (ou nouveaux pour un
   utilisateur absent du fichier, ou tous avec `--renouveler`), puis fichier
   écrit (atomiquement) AVANT tout changement sur le serveur ;
3. puis rôles, utilisateurs et base ; le vérificateur SCRAM de chaque
   utilisateur est réappliqué à chaque passage : un mot de passe inchangé
   reste valable, et un écart serveur/fichier (échec en cours de route,
   utilisateur supprimé à la main) est réparé par la relance.

Usage (depuis backend/) :
    POSTGRES_ADMIN_URL=postgresql://postgres:...@127.0.0.1:5432/postgres \\
    python scripts/provisionner_postgresql.py --sortie ../.env.postgresql \\
        --hote postgres --port 5432 --base hippique [--renouveler]
"""

import argparse
import logging
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg  # noqa: E402
from psycopg import sql  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from app.data.comptes_postgresql import (  # noqa: E402
    COMPTES_LOGIN, LIMITE_CONNEXIONS, LIMITE_CONNEXIONS_SAUVEGARDE, MESSAGE_VERSION, PREFIXE_VARIABLE_URL,
    ROLE_LECTURE_TOTALE, ROLE_PROPRIETAIRE, ROLES_NOLOGIN, version_insuffisante,
)

logger = logging.getLogger("provisionner_postgresql")

VARIABLE_URL_ADMIN = "POSTGRES_ADMIN_URL"
ATTRIBUTS = "NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE"
# Compte de sauvegarde : BYPASSRLS, le reste comme les autres.
ATTRIBUTS_SAUVEGARDE = "NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE"
PILOTE_URL = "postgresql+psycopg"
# `export NOM = 'valeur'` : préfixe export, espaces et guillemets tolérés.
_LIGNE = re.compile(r"""^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$""")


class ProvisionnementRefuse(RuntimeError):
    pass


# -- rôles

def creer_roles(connexion: "psycopg.Connection") -> None:
    """Rôles NOLOGIN (propriétaire et applicatifs), créés s'ils manquent et
    ramenés aux attributs voulus. Exige un super-utilisateur ; `connexion` en
    autocommit. Importé par les tests (conftest)."""
    for role in ROLES_NOLOGIN:
        identifiant = sql.Identifier(role)
        if not _role_existe(connexion, role):
            try:
                connexion.execute(sql.SQL("CREATE ROLE {} NOLOGIN " + ATTRIBUTS).format(identifiant))
                logger.info("Rôle %s créé", role)
            except (psycopg.errors.DuplicateObject, psycopg.errors.UniqueViolation):
                # Créé au même instant par un autre processus.
                pass
        connexion.execute(sql.SQL("ALTER ROLE {} NOLOGIN " + ATTRIBUTS).format(identifiant))


def _role_existe(connexion, role: str) -> bool:
    return connexion.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone() is not None


def _exiger_super_utilisateur(connexion) -> None:
    if not connexion.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()[0]:
        raise ProvisionnementRefuse(f"{VARIABLE_URL_ADMIN} doit désigner un super-utilisateur")


def _exiger_version(connexion) -> None:
    version = connexion.info.server_version
    if version_insuffisante(version):
        raise ProvisionnementRefuse(MESSAGE_VERSION.format(version))


def _verifier_appartenances(connexion) -> None:
    """Refus si l'un des utilisateurs LOGIN est membre d'un autre rôle que
    le sien (il en hériterait des droits hors de la matrice)."""
    problemes = []
    for utilisateur, role in COMPTES_LOGIN.values():
        autres = [r[0] for r in connexion.execute(
            "SELECT g.rolname FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid "
            "JOIN pg_roles u ON u.oid = m.member WHERE u.rolname = %s AND g.rolname <> %s ORDER BY 1",
            (utilisateur, role),
        )]
        if autres:
            problemes.append(f"{utilisateur} est aussi membre de {', '.join(autres)}")
    if problemes:
        raise ProvisionnementRefuse(
            "; ".join(problemes) + " : retirer ces appartenances à la main (REVOKE … FROM …), rien n'a été changé"
        )


def _verificateur_scram(connexion, utilisateur: str, mot_de_passe: str) -> str:
    """Vérificateur SCRAM-SHA-256 calculé côté client : le mot de passe en
    clair ne part jamais au serveur (ni dans le SQL, ni dans ses journaux)."""
    return connexion.pgconn.encrypt_password(
        mot_de_passe.encode("utf-8"), utilisateur.encode("utf-8"), b"scram-sha-256"
    ).decode("ascii")


def _creer_utilisateur(connexion, utilisateur: str, role: str, mot_de_passe: str, est_migration: bool) -> None:
    """Crée ou ramène l'utilisateur à ses attributs, applique le vérificateur
    de `mot_de_passe` (celui du fichier) et son appartenance. Le compte de
    sauvegarde (membre de `pg_read_all_data`) a BYPASSRLS et 2 connexions."""
    identifiant = sql.Identifier(utilisateur)
    sauvegarde = role == ROLE_LECTURE_TOTALE
    attributs, limite = ((ATTRIBUTS_SAUVEGARDE, LIMITE_CONNEXIONS_SAUVEGARDE) if sauvegarde
                         else (ATTRIBUTS, LIMITE_CONNEXIONS))
    options = sql.SQL("LOGIN " + attributs + " CONNECTION LIMIT {}").format(sql.Literal(limite))
    verificateur = sql.Literal(_verificateur_scram(connexion, utilisateur, mot_de_passe))
    if not _role_existe(connexion, utilisateur):
        connexion.execute(sql.SQL("CREATE ROLE {} {} PASSWORD {}").format(identifiant, options, verificateur))
        logger.info("Utilisateur %s créé", utilisateur)
    else:
        connexion.execute(sql.SQL("ALTER ROLE {} {} PASSWORD {}").format(identifiant, options, verificateur))
    heritage, endossable = ("FALSE", "TRUE") if est_migration else ("TRUE", "FALSE")
    # Sur une appartenance existante, GRANT remet les options données.
    connexion.execute(sql.SQL("GRANT {} TO {} WITH INHERIT " + heritage + ", SET " + endossable).format(
        sql.Identifier(role), identifiant))


# -- base

def _proprietaire_base(connexion, base: str) -> Optional[str]:
    """Propriétaire de `base`, None si elle n'existe pas ; refus si elle
    appartient à un autre rôle que `role_proprietaire`."""
    ligne = connexion.execute(
        "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = %s", (base,)
    ).fetchone()
    if ligne is not None and ligne[0] != ROLE_PROPRIETAIRE:
        raise ProvisionnementRefuse(
            f"La base {base} existe avec le propriétaire {ligne[0]}, pas {ROLE_PROPRIETAIRE} : "
            "la réattribuer à la main (voir docs/postgresql-dev.md) ou choisir une autre base"
        )
    return None if ligne is None else ligne[0]


def _preparer_base(connexion, base: str) -> None:
    identifiant = sql.Identifier(base)
    if _proprietaire_base(connexion, base) is None:
        connexion.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(identifiant, sql.Identifier(ROLE_PROPRIETAIRE)))
        logger.info("Base %s créée, propriétaire %s", base, ROLE_PROPRIETAIRE)
    connexion.execute(sql.SQL("REVOKE CONNECT, TEMPORARY ON DATABASE {} FROM PUBLIC").format(identifiant))
    utilisateurs = sql.SQL(", ").join(sql.Identifier(u) for u, _role in COMPTES_LOGIN.values())
    connexion.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(identifiant, utilisateurs))


# -- fichier de sortie

def cible_sortie(sortie: Path) -> Path:
    """Chemin résolu une fois (vérifié puis écrit tel quel) ; refus d'un lien
    symbolique, d'un dossier, d'un dossier parent absent ou d'une cible que
    git n'ignore pas (elle finirait committée)."""
    sortie = Path(sortie)
    if sortie.is_symlink():
        raise ProvisionnementRefuse(f"{sortie} est un lien symbolique : donner le chemin du fichier lui-même")
    sortie = sortie.resolve()
    if sortie.is_dir():
        raise ProvisionnementRefuse(f"{sortie} est un dossier")
    if not sortie.parent.is_dir():
        raise ProvisionnementRefuse(f"Dossier absent : {sortie.parent}")
    try:
        resultat = subprocess.run(
            ["git", "check-ignore", "-q", "--", str(sortie)], cwd=sortie.parent,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
    except OSError:
        raise ProvisionnementRefuse(f"git introuvable, impossible de vérifier {sortie}") from None
    if resultat.returncode != 0:
        raise ProvisionnementRefuse(
            f"{sortie} n'est pas ignoré par git : choisir un fichier .env.* d'un dépôt (voir .gitignore)"
        )
    return sortie


def _variable(cle: str) -> str:
    return f"{PREFIXE_VARIABLE_URL}{cle}"


def _nos_variables() -> Dict[str, str]:
    return {_variable(cle): utilisateur for cle, (utilisateur, _role) in COMPTES_LOGIN.items()}


def _analyser(ligne: str) -> Optional[Tuple[str, str]]:
    """(nom, valeur sans guillemets) d'une ligne `[export ]NOM = valeur`."""
    trouve = _LIGNE.match(ligne)
    if not trouve:
        return None
    nom, valeur = trouve.groups()
    if len(valeur) >= 2 and valeur[0] == valeur[-1] and valeur[0] in "'\"":
        valeur = valeur[1:-1]
    return nom, valeur


def lire_mots_de_passe(sortie: Path) -> Dict[str, str]:
    """Mots de passe déjà écrits, par utilisateur (lignes DATABASE_URL_<CLÉ>
    dont l'utilisateur est le bon)."""
    if not sortie.exists():
        return {}
    variables = _nos_variables()
    trouves = {}
    for ligne in sortie.read_text(encoding="utf-8").splitlines():
        analyse = _analyser(ligne)
        if analyse is None or analyse[0] not in variables:
            continue
        morceaux = urlsplit(analyse[1])
        if morceaux.username and unquote(morceaux.username) == variables[analyse[0]] and morceaux.password:
            trouves[variables[analyse[0]]] = unquote(morceaux.password)
    return trouves


def _hote_url(hote: str) -> str:
    """Hôte IPv6 entre crochets dans une URL."""
    return f"[{hote}]" if ":" in hote and not hote.startswith("[") else hote


def url_utilisateur(utilisateur: str, mot_de_passe: str, hote: str, port: int, base: str) -> str:
    return (f"{PILOTE_URL}://{quote(utilisateur, safe='')}:{quote(mot_de_passe, safe='')}"
            f"@{_hote_url(hote)}:{port}/{quote(base, safe='')}")


def ecrire_sortie(sortie: Path, lignes: Dict[str, str]) -> None:
    """Réécrit `sortie` (mode 0600) : toute définition existante de nos
    variables (avec ou sans `export`, espaces, guillemets) est retirée, les
    autres lignes gardées telles quelles. Temporaire puis renommage
    atomique."""
    gardees: List[str] = []
    if sortie.exists():
        gardees = [l for l in sortie.read_text(encoding="utf-8").splitlines()
                   if (_analyser(l) or ("",))[0] not in lignes]
    contenu = "\n".join(gardees + [f"{nom}={valeur}" for nom, valeur in lignes.items()]) + "\n"
    temporaire = sortie.with_name(sortie.name + ".tmp")
    if temporaire.is_symlink() or temporaire.exists():
        temporaire.unlink()
    descripteur = os.open(str(temporaire), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descripteur, "w", encoding="utf-8", newline="\n") as fichier:
            fichier.write(contenu)
        os.chmod(temporaire, 0o600)
        os.replace(temporaire, sortie)
    except BaseException:
        temporaire.unlink(missing_ok=True)
        raise
    os.chmod(sortie, 0o600)


# -- ensemble

def _conninfo(url_admin: str) -> str:
    """URL libpq (sans le `+psycopg` de SQLAlchemy)."""
    return make_url(url_admin).set(drivername="postgresql").render_as_string(hide_password=False)


def provisionner(url_admin: str, sortie: Path, hote: str, port: int, base: str,
                 renouveler: bool = False) -> Dict[str, Tuple[str, bool]]:
    """Provisionne le serveur de `url_admin` ; renvoie, par utilisateur,
    (variable, mot de passe nouveau ?). Aucun mot de passe dans le retour."""
    sortie = cible_sortie(sortie)
    connus = {} if renouveler else lire_mots_de_passe(sortie)
    nouveaux = {u: secrets.token_urlsafe(32) for u, _role in COMPTES_LOGIN.values() if u not in connus}
    mots_de_passe = {**connus, **nouveaux}
    with psycopg.connect(_conninfo(url_admin), autocommit=True) as connexion:
        # 1. Vérifications : un refus ne change rien, ni serveur ni fichier.
        _exiger_super_utilisateur(connexion)
        _exiger_version(connexion)
        _proprietaire_base(connexion, base)
        _verifier_appartenances(connexion)
        # 2. Le fichier d'abord : un échec plus loin ne perd aucun mot de passe.
        ecrire_sortie(sortie, {
            _variable(cle): url_utilisateur(utilisateur, mots_de_passe[utilisateur], hote, port, base)
            for cle, (utilisateur, _role) in COMPTES_LOGIN.items()
        })
        logger.info("URL écrites dans %s (mode 0600) : %s", sortie,
                    ", ".join(_variable(cle) for cle in COMPTES_LOGIN))
        # 3. Serveur, vérificateur réappliqué pour chacun.
        creer_roles(connexion)
        for utilisateur, role in COMPTES_LOGIN.values():
            _creer_utilisateur(connexion, utilisateur, role, mots_de_passe[utilisateur],
                               est_migration=role == ROLE_PROPRIETAIRE)
            logger.info("Utilisateur %s : %s", utilisateur,
                        "nouveau mot de passe" if utilisateur in nouveaux else "mot de passe du fichier appliqué")
        _preparer_base(connexion, base)
    return {u: (_variable(cle), u in nouveaux) for cle, (u, _role) in COMPTES_LOGIN.items()}


def _message_sans_secret(erreur: BaseException) -> str:
    """Message d'erreur sûr : jamais str() d'une exception qui pourrait
    contenir l'URL d'administration ou un mot de passe."""
    if isinstance(erreur, ProvisionnementRefuse):
        return str(erreur)  # nos messages : ni URL ni mot de passe
    if isinstance(erreur, psycopg.Error):
        diagnostic = getattr(erreur, "diag", None)
        primaire = diagnostic.message_primary if diagnostic is not None else None
        if primaire and erreur.sqlstate:
            return f"SQLSTATE {erreur.sqlstate} : {primaire}"
        return "connexion ou requête impossible (vérifier le serveur et POSTGRES_ADMIN_URL)"
    if isinstance(erreur, OSError):
        return f"erreur système (errno {erreur.errno}) en lisant ou écrivant le fichier de sortie"
    return "voir la configuration (POSTGRES_ADMIN_URL, arguments)"


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Rôles, utilisateurs LOGIN et base PostgreSQL (story 7.2-B1)")
    parser.add_argument("--sortie", required=True, type=Path,
                        help="Fichier .env à écrire (ignoré par git, mode 0600)")
    parser.add_argument("--hote", required=True, help="Hôte PostgreSQL des URL écrites (ex. postgres)")
    parser.add_argument("--port", required=True, type=int, help="Port PostgreSQL des URL écrites")
    parser.add_argument("--base", required=True, help="Base de l'application")
    parser.add_argument("--renouveler", action="store_true", help="Nouveaux mots de passe pour tous")
    args = parser.parse_args(argv)
    url_admin = os.environ.get(VARIABLE_URL_ADMIN)
    if not url_admin:
        logger.error("%s absente : URL d'un super-utilisateur exigée", VARIABLE_URL_ADMIN)
        return 1
    try:
        provisionner(url_admin, args.sortie, args.hote, args.port, args.base, renouveler=args.renouveler)
    except Exception as erreur:  # noqa: BLE001 — aucune trace : elle pourrait citer l'URL
        refus = isinstance(erreur, ProvisionnementRefuse)
        logger.error("Provisionnement %s (%s) : %s", "refusé" if refus else "en échec",
                     type(erreur).__name__, _message_sans_secret(erreur))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
