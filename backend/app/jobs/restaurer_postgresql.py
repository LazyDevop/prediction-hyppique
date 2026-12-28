"""Restauration vérifiée d'une sauvegarde PostgreSQL chiffrée (story 7.2-B2a).

Lancée HORS du VPS (poste du propriétaire), avec la clé privée hors ligne :

    python -m app.jobs.restaurer_postgresql --fichier sauvegarde:bucket/prediction/prediction_<UTC>.dump.age \\
        --cle-privee /chemin/cle.age --cible postgresql://postgres@127.0.0.1:5433/restauration_<date> \\
        [--hote-isole-confirme] [--comparer <url source>] [--rapport rapport.txt]

- `--fichier` : chemin local ou rclone (`remote:…`) ; le manifeste
  `prediction_<UTC>.json` est pris à côté.
- `--cle-privee` : lue par `age -d -i`, jamais copiée.
- `--cible` : URL d'un super-utilisateur d'une instance isolée ; la base
  nommée est créée (`OWNER role_proprietaire`). Refus (code 2) si l'hôte
  n'est ni `127.0.0.1`, ni `localhost`, ni `::1` sans `--hote-isole-confirme`,
  et toujours si l'instance contient déjà une base autre que
  postgres/template0/template1 ou un utilisateur LOGIN de l'application
  (`COMPTES_LOGIN`) : un tunnel SSH vers la production est ainsi refusé
  même sur 127.0.0.1. Le mot de passe peut venir de `PGPASSWORD`.

Étapes : manifeste validé (format 1, champs et types), révision égale à
head de ce code (sinon refus : restaurer avec le code de cette révision,
`outil_commit` du manifeste), version majeure du serveur cible au moins
celle du manifeste ; SHA-256 et taille contre le manifeste ; clé publique
dérivée de la clé privée (`age-keygen -y`) comparée à l'empreinte du
manifeste ; déchiffrement dans un dossier de travail temporaire (supprimé à
la fin), `pg_restore --list` ; puis rôles NOLOGIN (`creer_roles`, sans
utilisateur ni mot de passe), base, `pg_restore` en une transaction ; puis
contrôles : lignes et révision du manifeste, colonnes, structure, séquences
et clés étrangères validées (7.2-B3), propriétaire unique
`role_proprietaire`, droits de la matrice 7.2-A/B1 (et 0007), RLS et FORCE
sur les trois tables, politiques, scellement présent, actif et vérifié par
un INSERT refusé par `pronostic_scelle` lui-même, agrégats métier (7.2-B3) ;
`--comparer` ajoute l'empreinte de chaque ligne contre une base source.

Rapport : toujours écrit (stdout et `--rapport`), succès ou échec, avec
l'étape en échec et les durées. RTO : du début du téléchargement (ou de la
lecture du fichier local) au dernier contrôle, ou jusqu'à l'échec.
Codes : 0 tout concorde, 1 échec (empreinte, clé, restauration, contrôle,
rapport non écrit), 2 refus avant toute écriture.
"""

import argparse
import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Set, Tuple

import psycopg
from psycopg import sql
from sqlalchemy import text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from app.data import migration
from app.data.base_donnees import SCHEMA_COURSES, creer_moteur
from app.data.comptes_postgresql import (
    COMPTES_LOGIN, ROLE_API, ROLE_BACKOFFICE, ROLE_COTES, ROLE_INGESTION, ROLE_PRONOSTICS, ROLE_PROPRIETAIRE,
    ROLES_APPLICATIFS,
)
from app.jobs import migrer_vers_postgresql as b3
from app.jobs.sauvegarder_postgresql import (
    EN_TETE_AGE, FORMAT_MANIFESTE, ErreurSauvegarde, binaire, compter_lignes, empreinte_colonnes,
    empreinte_destinataires, env_age, env_libpq, instant_du_nom, lire_revision, message_sans_secret,
    nom_manifeste_pour, rclone, sha256_fichier,
)
from app.jobs.migrer_vers_postgresql import Controle, empreintes_agregats

logger = logging.getLogger("restaurer_postgresql")

CODE_OK = 0
CODE_ECHEC = 1
CODE_REFUS = 2

HOTES_LOCAUX = ("127.0.0.1", "localhost", "::1")
BASES_INTERDITES = ("postgres", "template0", "template1")
VERSION_MINIMALE = 160000

# -- matrice attendue (révisions 0002, 0005, 0007)

S, I, U, D = "SELECT", "INSERT", "UPDATE", "DELETE"
SIUD: FrozenSet[str] = frozenset({S, I, U, D})
SI: FrozenSet[str] = frozenset({S, I})
SEUL_S: FrozenSet[str] = frozenset({S})
T_INGESTION = ("courses", "chevaux", "participations", "performances_historiques")
T_PRONOSTICS = ("prediction_runs", "prediction_chevaux")
T_COTES = "cotes_instantanees"
T_QUARANTAINE = "performances_historiques_quarantaine"
TABLES_COURSES = T_INGESTION + T_PRONOSTICS + (T_COTES, T_QUARANTAINE)


def _matrice() -> Dict[str, Dict[str, FrozenSet[str]]]:
    lecture = {t: SEUL_S for t in TABLES_COURSES}
    return {
        ROLE_INGESTION: {**lecture, **{t: SIUD for t in T_INGESTION}, **{t: SI for t in T_PRONOSTICS},
                         T_QUARANTAINE: SI},
        ROLE_COTES: {**lecture, T_COTES: SI},
        ROLE_PRONOSTICS: {**lecture, **{t: SI for t in T_PRONOSTICS}},
        ROLE_API: {**lecture, **{t: SIUD for t in T_INGESTION}, **{t: SI for t in T_PRONOSTICS}},
        ROLE_BACKOFFICE: dict(lecture),
    }


# Droits sur les tables de `courses`, par rôle applicatif ; USAGE sur la
# séquence d'une table si et seulement si le rôle y insère.
DROITS_TABLES = _matrice()
# Politiques RLS attendues : (nom, commande, rôles).
_LECTURE = ("lecture", "SELECT", frozenset(ROLES_APPLICATIFS))
_PROPRIETAIRE = {("proprietaire_lecture", "SELECT", frozenset({ROLE_PROPRIETAIRE})),
                 ("proprietaire_insertion", "INSERT", frozenset({ROLE_PROPRIETAIRE}))}
_INSERTIONS_RUNS = {(f"insertion_{r}", "INSERT", frozenset({r})) for r in (ROLE_INGESTION, ROLE_PRONOSTICS, ROLE_API)}
POLITIQUES = {
    "prediction_runs": {_LECTURE, *_PROPRIETAIRE, *_INSERTIONS_RUNS},
    "prediction_chevaux": {_LECTURE, *_PROPRIETAIRE, *_INSERTIONS_RUNS},
    T_COTES: {_LECTURE, *_PROPRIETAIRE, ("insertion_role_cotes", "INSERT", frozenset({ROLE_COTES}))},
}
# Droits par défaut de role_proprietaire dans `courses` (0002).
DROITS_PAR_DEFAUT = (
    {("r", ROLE_API, S), ("r", ROLE_BACKOFFICE, S)}
    | {("S", r, "USAGE") for r in (ROLE_INGESTION, ROLE_COTES, ROLE_PRONOSTICS, ROLE_API)}
)
TRIGGER_SCELLEMENT = "pronostic_scelle"
SQLSTATE_SCELLEMENT = "23514"
# Message levé par la fonction du trigger (révision 0005) : seul ce refus
# prouve le scellement, pas une autre violation CHECK (même SQLSTATE).
MESSAGE_SCELLEMENT = "aucune ligne ne s'ajoute à un run déjà validé"

# Champs du manifeste (format 1) : nom -> types admis.
CHAMPS_MANIFESTE = {
    "format": (int,), "fichier": (str,), "cree_le": (str,), "taille": (int,), "sha256": (str,),
    "serveur": (str,), "base": (str,), "revision": (str,), "lignes": (dict,), "colonnes": (str,),
    "agregats": (dict,), "destinataire": (str,),
}

_PRIVILEGES_SQL = (
    "SELECT a.privilege_type, CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END "
    "FROM {source}, aclexplode({acl}) a WHERE {filtre} AND a.grantee <> {proprietaire}"
)


class Refus(RuntimeError):
    """Refus avant toute écriture : code 2."""


# -- arguments

def verifier_cible(url: str, hote_isole_confirme: bool) -> Tuple[str, str]:
    """(nom de la base à créer, hôte) ; refus d'une URL illisible, d'une
    base système, d'un hôte non local sans confirmation."""
    try:
        u = make_url(url)
    except Exception:  # noqa: BLE001 — le message citerait l'URL
        raise Refus("--cible illisible : URL postgresql://utilisateur@hôte:port/base attendue") from None
    if u.get_backend_name() != "postgresql":
        raise Refus("--cible doit désigner une instance PostgreSQL")
    if not u.database or u.database in BASES_INTERDITES:
        raise Refus("--cible doit nommer la base à créer (ni postgres, ni template0/1)")
    hote = u.host or "localhost"
    if hote not in HOTES_LOCAUX and not hote_isole_confirme:
        raise Refus(f"Hôte {hote} refusé : seulement 127.0.0.1, localhost ou ::1, sauf --hote-isole-confirme "
                    "(instance isolée, jamais la production)")
    return u.database, hote


def _url_sqlalchemy(url: str, base: Optional[str] = None) -> str:
    u = make_url(url)
    if u.drivername in ("postgresql", "postgres"):
        u = u.set(drivername="postgresql+psycopg")
    if base is not None:
        u = u.set(database=base)
    return u.render_as_string(hide_password=False)


def _conninfo(url: str, base: str) -> str:
    return make_url(url).set(drivername="postgresql", database=base).render_as_string(hide_password=False)


@lru_cache(maxsize=1)
def _provisionnement():
    """`creer_roles` de scripts/provisionner_postgresql.py (hors paquet)."""
    chemin = Path(__file__).resolve().parents[2] / "scripts" / "provisionner_postgresql.py"
    spec = importlib.util.spec_from_file_location("provisionner_postgresql", chemin)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def est_distant(chemin: str) -> bool:
    """`remote:chemin` rclone (nom de remote de 2 caractères ou plus, pour ne
    pas confondre avec une lettre de lecteur Windows), et pas un fichier local."""
    if Path(chemin).exists():
        return False
    tete, deux_points, _reste = chemin.partition(":")
    return bool(deux_points) and len(tete) >= 2 and "/" not in tete and "\\" not in tete


# -- étapes avant écriture

def preparer_instance(url: str, base: str) -> int:
    """Super-utilisateur, PostgreSQL 16+, instance vide de toute base
    applicative et de tout utilisateur LOGIN de l'application ; sinon Refus.
    Renvoie la version du serveur (`server_version_num`)."""
    with psycopg.connect(_conninfo(url, "postgres"), autocommit=True) as connexion:
        if not connexion.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()[0]:
            raise Refus("--cible doit désigner un super-utilisateur de l'instance isolée")
        version = connexion.info.server_version
        if version < VERSION_MINIMALE:
            raise Refus(f"PostgreSQL 16 ou plus récent exigé, instance en {version}")
        if connexion.execute("SELECT 1 FROM pg_database WHERE datname = %s", (base,)).fetchone():
            raise Refus(f"La base {base} existe déjà : rien n'est restauré par-dessus (choisir un autre nom)")
        utilisateurs = [r[0] for r in connexion.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s) ORDER BY 1",
            ([u for u, _r in COMPTES_LOGIN.values()],))]
        bases = [r[0] for r in connexion.execute(
            "SELECT datname FROM pg_database WHERE datname <> ALL(%s) ORDER BY 1", (list(BASES_INTERDITES),))]
        if utilisateurs or bases:
            raise Refus("Instance cible non isolée : "
                        + "; ".join(x for x in (
                            f"utilisateur(s) de l'application présent(s) : {', '.join(utilisateurs)}" if utilisateurs
                            else "", f"base(s) présente(s) : {', '.join(bases)}" if bases else "") if x)
                        + " — restaurer seulement dans une instance neuve et jetable (jamais la production, "
                          "même par un tunnel)")
    return version


def recuperer(fichier: str, travail: Path) -> Tuple[Path, Path]:
    """Chemins locaux du dump chiffré et de son manifeste ; un chemin rclone
    est d'abord téléchargé dans `travail`."""
    nom = fichier.replace("\\", "/").rsplit("/", 1)[-1]
    if est_distant(fichier):
        nom = nom.split(":", 1)[-1]
    nom_manifeste = nom_manifeste_pour(nom)
    if est_distant(fichier):
        dump, manifeste = travail / nom, travail / nom_manifeste
        dossier_distant = fichier[: -len(nom)]
        debut = time.monotonic()
        try:
            rclone("copyto", dossier_distant + nom_manifeste, str(manifeste))
        except ErreurSauvegarde as erreur:
            raise ErreurSauvegarde(f"Manifeste distant {nom_manifeste} introuvable ou illisible ({erreur})") from None
        if not manifeste.is_file():
            raise ErreurSauvegarde(f"Manifeste distant {nom_manifeste} introuvable")
        rclone("copyto", fichier, str(dump))
        if not dump.is_file():
            raise ErreurSauvegarde(f"Sauvegarde distante {nom} introuvable")
        logger.info("Téléchargé %s et son manifeste en %.1f s", nom, time.monotonic() - debut)
        return dump, manifeste
    dump = Path(fichier)
    if not dump.is_file():
        raise ErreurSauvegarde(f"Sauvegarde introuvable : {dump}")
    manifeste = dump.with_name(nom_manifeste)
    if not manifeste.is_file():
        raise ErreurSauvegarde(f"Manifeste introuvable à côté de la sauvegarde : {manifeste.name}")
    return dump, manifeste


def lire_manifeste(chemin: Path) -> dict:
    try:
        manifeste = json.loads(chemin.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Refus(f"Manifeste illisible (JSON attendu) : {chemin.name}") from None
    valider_manifeste(manifeste, chemin.name)
    return manifeste


def valider_manifeste(manifeste, nom: str) -> None:
    """Format 1 exactement, champs présents et typés ; sinon Refus nommant
    le champ (rien n'est écrit)."""
    if not isinstance(manifeste, dict):
        raise Refus(f"Manifeste {nom} : objet JSON attendu")
    for cle, types in CHAMPS_MANIFESTE.items():
        if cle not in manifeste:
            raise Refus(f"Manifeste {nom} : champ {cle} absent")
        valeur = manifeste[cle]
        if isinstance(valeur, bool) or not isinstance(valeur, types):
            raise Refus(f"Manifeste {nom} : champ {cle} de type {type(valeur).__name__}, "
                        f"{'/'.join(t.__name__ for t in types)} attendu")
    if manifeste["format"] != FORMAT_MANIFESTE:
        raise Refus(f"Manifeste {nom} : champ format {manifeste['format']}, {FORMAT_MANIFESTE} attendu")
    if not re.fullmatch(r"[0-9a-f]{64}", manifeste["sha256"]):
        raise Refus(f"Manifeste {nom} : champ sha256 non hexadécimal de 64 caractères")
    if manifeste["taille"] <= 0:
        raise Refus(f"Manifeste {nom} : champ taille non positif")
    if not all(isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)
               for k, v in manifeste["lignes"].items()):
        raise Refus(f"Manifeste {nom} : champ lignes, entiers par table attendus")
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in manifeste["agregats"].items()):
        raise Refus(f"Manifeste {nom} : champ agregats, empreintes par mesure attendues")
    destinataires = manifeste.get("destinataires", [])
    if not isinstance(destinataires, list) or not all(isinstance(d, str) for d in destinataires):
        raise Refus(f"Manifeste {nom} : champ destinataires, liste d'empreintes attendue")
    if _majeure(manifeste["serveur"]) is None:
        raise Refus(f"Manifeste {nom} : champ serveur sans version lisible")


def _majeure(version: str) -> Optional[int]:
    trouve = re.match(r"\s*(\d+)", version)
    return int(trouve.group(1)) if trouve else None


def verifier_compatibilite(manifeste: dict, version_cible: int) -> None:
    """Révision égale à head de ce code ; serveur cible de version majeure
    au moins celle de la sauvegarde. Sinon Refus (avant toute écriture)."""
    head = migration.revision_head()
    if manifeste["revision"] != head:
        raise Refus(f"Sauvegarde à la révision {manifeste['revision']}, ce code est à {head} : la matrice des "
                    "droits, les politiques et les agrégats vérifiés sont ceux de head ; restaurer avec le code de "
                    f"cette révision (commit {manifeste.get('outil_commit', 'inconnu')} du manifeste)")
    majeure_source, majeure_cible = _majeure(manifeste["serveur"]), version_cible // 10000
    if majeure_cible < majeure_source:
        raise Refus(f"Serveur cible PostgreSQL {majeure_cible}, plus ancien que celui de la sauvegarde "
                    f"({majeure_source}) : restaurer sur {majeure_source} ou plus récent")


def verifier_cle(cle_privee: Path, manifeste: dict) -> None:
    """Clé publique dérivée de la clé privée (`age-keygen -y`) comparée à
    l'empreinte du manifeste, avant tout déchiffrement."""
    if not cle_privee.is_file():
        raise ErreurSauvegarde("Clé privée introuvable (--cle-privee)")
    resultat = subprocess.run([binaire("age-keygen"), "-y", str(cle_privee)], capture_output=True, check=False,
                              env=env_age())
    if resultat.returncode != 0:
        raise ErreurSauvegarde("Clé privée illisible par age-keygen -y : " + _derniere(resultat.stderr))
    publiques = [l.strip() for l in resultat.stdout.decode("ascii", "replace").splitlines() if l.strip()]
    attendues = set(manifeste.get("destinataires") or []) | {manifeste["destinataire"]}
    if not ({empreinte_destinataires([p]) for p in publiques} | {empreinte_destinataires(publiques)}) & attendues:
        raise ErreurSauvegarde(f"Cette clé privée ne correspond pas à la sauvegarde (empreinte "
                               f"{empreinte_destinataires(publiques)}, manifeste {manifeste['destinataire']}) : "
                               "rien n'est déchiffré")
    logger.info("Clé privée conforme à l'empreinte du manifeste (%s)", manifeste["destinataire"])


def verifier_empreinte(dump: Path, manifeste: dict) -> None:
    sha256, taille = sha256_fichier(dump)
    if dump.name != manifeste["fichier"]:
        raise ErreurSauvegarde(f"Le manifeste décrit {manifeste['fichier']}, pas {dump.name}")
    if (sha256, taille) != (manifeste["sha256"], manifeste["taille"]):
        raise ErreurSauvegarde(f"Empreinte différente du manifeste : sha256 {sha256[:16]}…, {taille} octets "
                               f"(manifeste {manifeste['sha256'][:16]}…, {manifeste['taille']} octets) : "
                               "fichier corrompu ou modifié, refusé")
    with open(dump, "rb") as fichier:
        if fichier.read(len(EN_TETE_AGE)) != EN_TETE_AGE:
            raise ErreurSauvegarde(f"{dump.name} : en-tête age absent")
    logger.info("Empreinte conforme au manifeste (sha256 %s…, %d octets)", sha256[:16], taille)


def dechiffrer(dump: Path, cle_privee: Path, sortie: Path) -> None:
    """`age -d -i <clé>` : la clé est lue en place, jamais copiée. Une
    mauvaise clé échoue ici, avant pg_restore."""
    if not cle_privee.is_file():
        raise ErreurSauvegarde("Clé privée introuvable (--cle-privee)")
    descripteur = os.open(str(sortie), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    os.close(descripteur)
    resultat = subprocess.run([binaire("age"), "--decrypt", "-i", str(cle_privee), "-o", str(sortie), str(dump)],
                              capture_output=True, check=False, env=env_age())
    if resultat.returncode != 0:
        sortie.unlink(missing_ok=True)
        raise ErreurSauvegarde("Déchiffrement refusé par age (mauvaise clé privée ou fichier altéré) : "
                               + _derniere(resultat.stderr))


def _derniere(octets: bytes) -> str:
    lignes = [l.strip() for l in octets.decode("utf-8", "replace").splitlines() if l.strip()]
    return lignes[-1][:300] if lignes else "aucun message"


def lister_archive(archive: Path) -> int:
    resultat = subprocess.run([binaire("pg_restore"), "--list", str(archive)], capture_output=True, check=False,
                              env=env_age())
    if resultat.returncode != 0:
        raise ErreurSauvegarde(f"pg_restore --list en échec : {_derniere(resultat.stderr)}")
    entrees = [l for l in resultat.stdout.decode("utf-8", "replace").splitlines() if l and not l.startswith(";")]
    logger.info("Archive lisible : %d entrées (pg_restore --list)", len(entrees))
    return len(entrees)


# -- écriture

def creer_base(url: str, base: str) -> None:
    """Rôles NOLOGIN (sans utilisateur LOGIN ni mot de passe), puis base
    `OWNER role_proprietaire`, fermée à PUBLIC."""
    with psycopg.connect(_conninfo(url, "postgres"), autocommit=True) as connexion:
        _provisionnement().creer_roles(connexion)
        try:
            connexion.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(base), sql.Identifier(ROLE_PROPRIETAIRE)))
        except psycopg.errors.DuplicateDatabase:
            raise Refus(f"La base {base} existe déjà : rien n'est restauré par-dessus") from None
        connexion.execute(sql.SQL("REVOKE CONNECT, TEMPORARY ON DATABASE {} FROM PUBLIC").format(
            sql.Identifier(base)))
    logger.info("Rôles NOLOGIN présents, base %s créée (propriétaire %s)", base, ROLE_PROPRIETAIRE)


def restaurer_archive(url: str, base: str, archive: Path) -> None:
    env = env_libpq(_url_sqlalchemy(url, base))
    resultat = subprocess.run(
        [binaire("pg_restore"), "--exit-on-error", "--single-transaction", "--no-password", "-d", base, str(archive)],
        env=env, capture_output=True, check=False)
    if resultat.returncode != 0:
        raise ErreurSauvegarde(f"pg_restore en échec (code {resultat.returncode}) : {_derniere(resultat.stderr)}")


# -- contrôles

def _egal(nom: str, attendu, obtenu, detail_ok: str) -> Controle:
    if attendu == obtenu:
        return Controle(nom, True, detail_ok)
    return Controle(nom, False, f"attendu {attendu} / obtenu {obtenu}")


def controle_lignes(connexion: Connection, manifeste: dict) -> Controle:
    obtenu = compter_lignes(connexion)
    attendu = manifeste["lignes"]
    if obtenu == attendu:
        return Controle("lignes", True, f"{len(obtenu)} tables, {sum(obtenu.values())} lignes, égales au manifeste")
    ecarts = sorted(k for k in set(attendu) | set(obtenu) if attendu.get(k) != obtenu.get(k))
    return Controle("lignes", False, "écarts : " + ", ".join(
        f"{k} (manifeste {attendu.get(k)}, restauré {obtenu.get(k)})" for k in ecarts))


def controle_revision(connexion: Connection, manifeste: dict) -> Controle:
    return _egal("revision", manifeste["revision"], lire_revision(connexion),
                 f"{manifeste['revision']}, égale au manifeste")


def controle_colonnes(connexion: Connection, manifeste: dict) -> Controle:
    return _egal("structure.colonnes", manifeste["colonnes"], empreinte_colonnes(connexion),
                 "types, longueurs, nullabilité et défauts égaux au manifeste")


def controle_proprietaires(connexion: Connection) -> Controle:
    """Chaque relation, fonction et schéma hors catalogue (sauf le schéma
    `public` lui-même), et la base, appartiennent à role_proprietaire."""
    autres = connexion.execute(text(
        "SELECT objet FROM ("
        " SELECT n.nspname || '.' || c.relname AS objet, c.relowner AS proprietaire FROM pg_class c"
        "  JOIN pg_namespace n ON n.oid = c.relnamespace"
        "  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\\_%'"
        " UNION ALL SELECT n.nspname || '.' || p.proname || '()', p.proowner FROM pg_proc p"
        "  JOIN pg_namespace n ON n.oid = p.pronamespace"
        "  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\\_%'"
        " UNION ALL SELECT 'schéma ' || n.nspname, n.nspowner FROM pg_namespace n"
        "  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'public') AND n.nspname NOT LIKE 'pg\\_%'"
        " UNION ALL SELECT 'base ' || d.datname, d.datdba FROM pg_database d WHERE d.datname = current_database()"
        ") o WHERE o.proprietaire <> CAST(:r AS regrole) ORDER BY 1"), {"r": ROLE_PROPRIETAIRE}).scalars().all()
    nombre = connexion.execute(text(
        "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\\_%'")).scalar()
    if autres:
        return Controle("proprietaire", False, f"{len(autres)} objet(s) d'un autre propriétaire : "
                        + ", ".join(autres[:10]))
    return Controle("proprietaire", True, f"{nombre} relations, fonctions, schémas et base à {ROLE_PROPRIETAIRE}")


def _droits(connexion: Connection, source: str, acl: str, filtre: str, proprietaire: str, params: dict) -> Dict[str, Set[str]]:
    requete = _PRIVILEGES_SQL.format(source=source, acl=acl, filtre=filtre, proprietaire=proprietaire)
    droits: Dict[str, Set[str]] = {}
    for privilege, beneficiaire in connexion.execute(text(requete), params):
        droits.setdefault(beneficiaire, set()).add(privilege)
    return droits


def _droits_relation(connexion: Connection, nom_qualifie: str) -> Dict[str, Set[str]]:
    return _droits(connexion, "pg_class c", "c.relacl", "c.oid = CAST(:o AS regclass)", "c.relowner",
                   {"o": nom_qualifie})


def controles_droits(connexion: Connection) -> List[Controle]:
    """Matrice 7.2-A/B1 et 0007 : droits exacts des rôles applicatifs sur
    les tables et séquences de `courses`, rien pour PUBLIC ni pour un autre
    rôle ; la quarantaine sans UPDATE, DELETE ni TRUNCATE pour personne,
    propriétaire compris ; schémas, alembic_version, droits par défaut."""
    resultats = []
    ecarts = []
    for table in TABLES_COURSES:
        nom = f"{SCHEMA_COURSES}.{table}"
        obtenus = _droits_relation(connexion, nom)
        attendus = {r: set(DROITS_TABLES[r][table]) for r in ROLES_APPLICATIFS}
        if obtenus != attendus:
            ecarts.append(f"{table} : attendu {_lisible(attendus)}, obtenu {_lisible(obtenus)}")
        sequence = connexion.execute(text("SELECT pg_get_serial_sequence(:t, 'id')"), {"t": nom}).scalar()
        obtenus_seq = _droits_relation(connexion, sequence) if sequence else {}
        attendus_seq = {r: {"USAGE"} for r in ROLES_APPLICATIFS if I in DROITS_TABLES[r][table]}
        if obtenus_seq != attendus_seq:
            ecarts.append(f"séquence de {table} : attendu {_lisible(attendus_seq)}, obtenu {_lisible(obtenus_seq)}")
    resultats.append(Controle("droits.tables_et_sequences", not ecarts,
                              "; ".join(ecarts) if ecarts else
                              f"{len(TABLES_COURSES)} tables et leurs séquences conformes à la matrice"))

    proprietaire_quarantaine = connexion.execute(text(
        "SELECT array_agg(a.privilege_type ORDER BY 1) FROM pg_class c, aclexplode(c.relacl) a "
        "WHERE c.oid = CAST(:o AS regclass) AND a.grantee = c.relowner"),
        {"o": f"{SCHEMA_COURSES}.{T_QUARANTAINE}"}).scalar() or []
    interdits = sorted({U, D, "TRUNCATE"} & set(proprietaire_quarantaine))
    acl_nulle = connexion.execute(text("SELECT relacl IS NULL FROM pg_class WHERE oid = CAST(:o AS regclass)"),
                                  {"o": f"{SCHEMA_COURSES}.{T_QUARANTAINE}"}).scalar()
    resultats.append(Controle(
        "droits.quarantaine_sans_update_delete", not interdits and not acl_nulle,
        f"propriétaire : {', '.join(sorted(proprietaire_quarantaine))} ; aucun UPDATE, DELETE ni TRUNCATE"
        if not interdits and not acl_nulle else
        f"le propriétaire garde {', '.join(interdits) or 'tous ses droits (ACL par défaut)'}"))

    schemas = {}
    for schema in ("courses", "comptes", "audit"):
        schemas[schema] = _droits(connexion, "pg_namespace n", "n.nspacl", "n.nspname = :s", "n.nspowner",
                                  {"s": schema})
    attendus_schemas = {"courses": {r: {"USAGE"} for r in ROLES_APPLICATIFS}, "comptes": {}, "audit": {}}
    version = _droits_relation(connexion, "public.alembic_version")
    attendu_version = {r: {S} for r in ROLES_APPLICATIFS}
    public = _droits(connexion, "pg_namespace n", "n.nspacl", "n.nspname = 'public'", "n.nspowner", {})
    manque_public = [r for r in ROLES_APPLICATIFS if "USAGE" not in public.get(r, set())]
    ok = schemas == attendus_schemas and version == attendu_version and not manque_public
    resultats.append(Controle("droits.schemas_et_version", ok,
                              "courses : USAGE aux cinq rôles ; comptes, audit : aucun droit ; "
                              "alembic_version : SELECT aux cinq rôles" if ok else
                              f"schémas {_lisible_schemas(schemas)} ; alembic_version {_lisible(version)} ; "
                              f"USAGE sur public manquant : {', '.join(manque_public) or 'aucun'}"))

    defaut = set()
    for type_objet, beneficiaire, privilege, role in connexion.execute(text(
            "SELECT d.defaclobjtype::text, pg_get_userbyid(a.grantee), a.privilege_type, pg_get_userbyid(d.defaclrole) "
            "FROM pg_default_acl d JOIN pg_namespace n ON n.oid = d.defaclnamespace, aclexplode(d.defaclacl) a "
            "WHERE n.nspname = :s"), {"s": SCHEMA_COURSES}):
        defaut.add((type_objet, beneficiaire, privilege) if role == ROLE_PROPRIETAIRE
                   else (type_objet, f"{beneficiaire} (par {role})", privilege))
    resultats.append(_egal("droits.par_defaut", DROITS_PAR_DEFAUT, defaut,
                           "SELECT (tables futures) à role_api et role_backoffice, USAGE (séquences) aux quatre "
                           "rôles qui insèrent"))
    return resultats


def _lisible(droits: Dict[str, Set[str]]) -> str:
    return "{" + ", ".join(f"{r}: {'/'.join(sorted(p))}" for r, p in sorted(droits.items())) + "}"


def _lisible_schemas(schemas: Dict[str, Dict[str, Set[str]]]) -> str:
    return ", ".join(f"{s} {_lisible(d)}" for s, d in schemas.items())


def controles_rls(connexion: Connection) -> List[Controle]:
    etats = {r[0]: (r[1], r[2]) for r in connexion.execute(text(
        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = :s AND c.relkind = 'r'"),
        {"s": SCHEMA_COURSES})}
    attendus = set(POLITIQUES)
    avec_rls = {t for t, (actif, _f) in etats.items() if actif}
    forcees = {t for t, (_a, force) in etats.items() if force}
    resultats = [Controle("rls.active_et_forcee", avec_rls == attendus and forcees == attendus,
                          ", ".join(sorted(attendus)) + " : RLS active et forcée" if avec_rls == attendus == forcees
                          else f"RLS active sur {sorted(avec_rls)}, forcée sur {sorted(forcees)}, "
                               f"attendu {sorted(attendus)}")]
    obtenues: Dict[str, Set[tuple]] = {}
    for table, nom, commande, roles in connexion.execute(text(
            "SELECT tablename, policyname, cmd, roles::text[] FROM pg_policies WHERE schemaname = :s"),
            {"s": SCHEMA_COURSES}):
        obtenues.setdefault(table, set()).add((nom, commande, frozenset(roles)))
    ecarts = [f"{t} : manque {sorted(p[0] for p in POLITIQUES.get(t, set()) - obtenues.get(t, set()))}, "
              f"en trop {sorted(p[0] for p in obtenues.get(t, set()) - POLITIQUES.get(t, set()))}"
              for t in sorted(set(POLITIQUES) | set(obtenues)) if POLITIQUES.get(t, set()) != obtenues.get(t, set())]
    resultats.append(Controle("rls.politiques", not ecarts, "; ".join(ecarts) if ecarts else
                              f"{sum(len(p) for p in POLITIQUES.values())} politiques conformes"))
    return resultats


def est_refus_de_scellement(erreur) -> bool:
    """Le refus vient du trigger de scellement : SQLSTATE 23514 ET message
    de `pronostic_scelle`, pas une autre violation CHECK."""
    diagnostic = getattr(erreur, "diag", None)
    message = getattr(diagnostic, "message_primary", None) or ""
    return getattr(erreur, "sqlstate", None) == SQLSTATE_SCELLEMENT and MESSAGE_SCELLEMENT in message


def controles_scellement(connexion: Connection) -> List[Controle]:
    etat = connexion.execute(text(
        "SELECT t.tgenabled FROM pg_trigger t WHERE t.tgrelid = CAST(:t AS regclass) AND t.tgname = :n "
        "AND NOT t.tgisinternal"), {"t": f"{SCHEMA_COURSES}.prediction_chevaux", "n": TRIGGER_SCELLEMENT}).scalar()
    resultats = [Controle("scellement.trigger", etat == "O",
                          f"{TRIGGER_SCELLEMENT} présent et actif" if etat == "O" else
                          f"{TRIGGER_SCELLEMENT} {'absent' if etat is None else f'désactivé (tgenabled={etat})'}")]
    run = connexion.execute(text("SELECT min(id) FROM courses.prediction_runs")).scalar()
    if run is None:
        resultats.append(Controle("scellement.insertion_refusee", True, "non applicable : aucun run restauré"))
        return resultats
    transaction = connexion.begin_nested()
    try:
        # id explicite : la séquence n'est pas consommée (nextval n'est pas annulé).
        connexion.execute(text("INSERT INTO courses.prediction_chevaux (id, run_id, num_pmu, probabilite) "
                               "VALUES (-1, :r, 99, 0.5)"), {"r": run})
        refuse, detail = False, f"INSERT d'un cheval dans le run {run} ACCEPTÉ (annulé)"
    except DBAPIError as erreur:
        etat_sql = getattr(erreur.orig, "sqlstate", None)
        refuse = est_refus_de_scellement(erreur.orig)
        detail = (f"INSERT d'un cheval dans le run {run} refusé par {TRIGGER_SCELLEMENT} ({etat_sql})" if refuse
                  else f"INSERT refusé pour une autre raison (SQLSTATE {etat_sql}), pas par {TRIGGER_SCELLEMENT}")
    finally:
        transaction.rollback()
    resultats.append(Controle("scellement.insertion_refusee", refuse, detail))
    return resultats


def controles_agregats(connexion: Connection, manifeste: dict) -> List[Controle]:
    attendus = manifeste.get("agregats")
    if not attendus:
        return [Controle("agregats", False, "absents du manifeste (base sauvegardée hors de head ?)")]
    obtenus = empreintes_agregats(connexion)
    return [Controle(nom, obtenus.get(nom) == empreinte,
                     f"empreinte {empreinte[:16]}… égale au manifeste" if obtenus.get(nom) == empreinte else
                     f"empreinte {str(obtenus.get(nom))[:16]}…, manifeste {empreinte[:16]}…")
            for nom, empreinte in sorted(attendus.items())]


def controles_base(url: str, base: str, manifeste: dict) -> List[Controle]:
    """Tous les contrôles sur la base restaurée (super-utilisateur)."""
    engine = creer_moteur(_url_sqlalchemy(url, base), poolclass=NullPool)
    try:
        with engine.connect() as connexion:
            controles = []
            with connexion.begin():
                controles.append(controle_lignes(connexion, manifeste))
                controles.append(controle_revision(connexion, manifeste))
                controles.append(controle_colonnes(connexion, manifeste))
                controles.append(controle_proprietaires(connexion))
                controles.extend(controles_droits(connexion))
                controles.extend(controles_rls(connexion))
                controles.extend(controles_scellement(connexion))
            controles.extend(b3.controles_structure(connexion))
            with connexion.begin():
                controles.extend(controles_agregats(connexion, manifeste))
    finally:
        engine.dispose()
    return controles


def comparer_lignes(url: str, base: str, url_source: str) -> List[Controle]:
    """Empreinte de chaque ligne (7.2-B3), base source contre base
    restaurée ; la source doit être au repos (sinon les écarts sont attendus)."""
    moteur_source = creer_moteur(_url_sqlalchemy(url_source), poolclass=NullPool)
    moteur_restaure = creer_moteur(_url_sqlalchemy(url, base), poolclass=NullPool)
    try:
        with moteur_source.connect() as source, moteur_restaure.connect() as restauree:
            return [b3._comparer_lignes(source, restauree, table) for table in b3.TABLES.values()]
    finally:
        moteur_source.dispose()
        moteur_restaure.dispose()


# -- ensemble

def restaurer(fichier: str, cle_privee: Path, cible: str, hote_isole_confirme: bool = False,
              comparer: Optional[str] = None, rapport: Optional[Path] = None,
              dossier_travail: Optional[Path] = None) -> int:
    controles: List[Controle] = []
    ecriture = False
    travail = None
    manifeste: dict = {}
    durees: Dict[str, float] = {}
    debut_rto: Optional[float] = None
    etape = "vérification de la cible"
    code, erreur_texte = CODE_OK, None
    try:
        base, hote = verifier_cible(cible, hote_isole_confirme)
        version_cible = preparer_instance(cible, base)
        travail = Path(tempfile.mkdtemp(prefix="restauration_", dir=dossier_travail))
        os.chmod(travail, 0o700)

        etape = "téléchargement"
        debut_rto = t = time.monotonic()
        dump, chemin_manifeste = recuperer(fichier, travail)
        durees["telechargement"] = time.monotonic() - t
        etape = "manifeste"
        manifeste = lire_manifeste(chemin_manifeste)
        verifier_compatibilite(manifeste, version_cible)
        etape = "empreinte et déchiffrement"
        t = time.monotonic()
        verifier_empreinte(dump, manifeste)
        verifier_cle(Path(cle_privee), manifeste)
        archive = travail / dump.name[: -len(".age")]
        dechiffrer(dump, Path(cle_privee), archive)
        durees["verification_dechiffrement"] = time.monotonic() - t
        lister_archive(archive)

        etape = "restauration"
        ecriture = True
        t = time.monotonic()
        creer_base(cible, base)
        restaurer_archive(cible, base, archive)
        durees["restauration"] = time.monotonic() - t
        logger.info("pg_restore terminé en %.1f s dans %s sur %s", durees["restauration"], base, hote)
        archive.unlink(missing_ok=True)

        etape = "contrôles"
        t = time.monotonic()
        controles = controles_base(cible, base, manifeste)
        if comparer:
            controles.extend(comparer_lignes(cible, base, comparer))
        durees["controles"] = time.monotonic() - t
    except Refus as erreur:
        code, erreur_texte = CODE_REFUS, f"refus à l'étape « {etape} » (rien n'est écrit) : {erreur}"
    except Exception as erreur:  # noqa: BLE001 — aucune trace : elle pourrait citer une URL
        code = CODE_ECHEC
        erreur_texte = (f"échec à l'étape « {etape} »"
                        + (" (base partiellement créée : la supprimer, instance à jeter)" if ecriture
                           else " (aucune base créée)") + f" : {message_sans_secret(erreur)}")
    finally:
        if travail is not None:
            shutil.rmtree(travail, ignore_errors=True)
    if erreur_texte:
        logger.error("Restauration : %s", erreur_texte)
    rto = None if debut_rto is None else time.monotonic() - debut_rto
    echecs = [c for c in controles if not c.ok]
    if code == CODE_OK and echecs:
        code = CODE_ECHEC
    try:
        u = make_url(cible)
        base_lisible = f"{u.database} sur {u.host}"
    except Exception:  # noqa: BLE001
        base_lisible = "cible illisible"
    if rto is None:
        ligne_rto = "RTO non mesuré (arrêt avant le téléchargement)"
    elif erreur_texte:
        ligne_rto = f"RTO jusqu'à l'échec {rto:.1f} s (du début du téléchargement à l'échec)"
    else:
        ligne_rto = f"RTO {rto:.1f} s (du début du téléchargement au dernier contrôle)"
    lignes = [
        "Rapport de restauration PostgreSQL (story 7.2-B2a)",
        f"Date : {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
        f"Sauvegarde : {manifeste.get('fichier')} du {manifeste.get('cree_le')}, {manifeste.get('taille')} octets, "
        f"sha256 {str(manifeste.get('sha256'))[:16]}…, serveur {manifeste.get('serveur')}, "
        f"révision {manifeste.get('revision')}, outil {manifeste.get('outil_commit')}",
        f"Base restaurée : {base_lisible}",
        "Durées : " + (", ".join(f"{k} {v:.1f} s" for k, v in durees.items()) or "aucune étape terminée"),
        *[c.ligne() for c in controles],
        f"Résultat : {'ÉCHEC — ' + erreur_texte if erreur_texte else 'restauration terminée'}",
        f"{len(controles) - len(echecs)}/{len(controles)} contrôles OK, {ligne_rto}, code {code}",
    ]
    for ligne in lignes:
        print(ligne)
    sys.stdout.flush()
    if rapport:
        try:
            Path(rapport).write_text("\n".join(lignes) + "\n", encoding="utf-8")
            logger.info("Rapport écrit : %s", rapport)
        except OSError as erreur:
            logger.error("Rapport non écrit dans %s (errno %s) : le rapport ci-dessus (stdout) fait foi", rapport,
                         erreur.errno)
            return CODE_ECHEC
    return code


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Restauration vérifiée d'une sauvegarde chiffrée (story 7.2-B2a), "
                                                 "hors du VPS")
    parser.add_argument("--fichier", required=True, help="prediction_<UTC>.dump.age, local ou remote:chemin")
    parser.add_argument("--cle-privee", required=True, type=Path, help="Clé privée age (hors ligne), lue seulement")
    parser.add_argument("--cible", required=True, help="URL super-utilisateur d'une instance isolée, avec la base à créer")
    parser.add_argument("--hote-isole-confirme", action="store_true",
                        help="Autorise un hôte autre que 127.0.0.1/localhost/::1 (instance isolée seulement)")
    parser.add_argument("--comparer", help="URL d'une base source au repos : empreinte de chaque ligne comparée")
    parser.add_argument("--rapport", type=Path, help="Fichier où écrire le rapport")
    parser.add_argument("--dossier-travail", type=Path, help="Dossier du fichier déchiffré temporaire")
    args = parser.parse_args(argv)
    if instant_du_nom(Path(args.fichier.replace("\\", "/")).name.split(":")[-1]) is None:
        logger.error("Refus : --fichier doit désigner prediction_<UTC>.dump.age")
        return CODE_REFUS
    return restaurer(args.fichier, args.cle_privee, args.cible, args.hote_isole_confirme, args.comparer,
                     args.rapport, args.dossier_travail)


if __name__ == "__main__":
    sys.exit(main())
