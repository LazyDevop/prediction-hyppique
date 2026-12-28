"""Sauvegarde PostgreSQL chiffrée, copiée hors de l'hôte, avec rétention (story 7.2-B2a).

Usage (image `backend/Dockerfile.sauvegarde`) :
    python -m app.jobs.sauvegarder_postgresql [--dossier /sauvegardes] [--distant sauvegarde:bucket/prediction]
        [--sans-retention-distante]
    python -m app.jobs.sauvegarder_postgresql --simulation   # rétention : affiche, ne supprime rien

Configuration (variables d'environnement, chargées d'un fichier `.env.*`
ignoré par git ; jamais dans une image ni un compose versionné) :
- `DATABASE_URL_SAUVEGARDE` : URL de `sauvegarde_user` (scripts/provisionner_postgresql.py) ;
  seules options d'URL admises : `sslmode`, `sslrootcert` ;
- `SAUVEGARDE_CLE_PUBLIQUE_FICHIER` : fichier des destinataires `age` (clé
  publique `age1…`) ; la clé privée n'est jamais sur l'hôte ;
- `SAUVEGARDE_DOSSIER` (ou `--dossier`) : dossier local des sauvegardes ;
- `SAUVEGARDE_DISTANT` (ou `--distant`) : chemin rclone `remote:bucket/dossier` ;
  identifiants rclone par `RCLONE_CONFIG_<REMOTE>_*` seulement ;
- `SAUVEGARDE_DELAI_MAX_S` (défaut 7200) : durée maximale de `pg_dump | age` ;
- `SAUVEGARDE_ESPACE_MINIMAL_OCTETS` (défaut 1 Gio) : espace libre exigé
  quand aucune sauvegarde locale n'existe encore (sinon 2 × la dernière).

Étapes :
0. Verrou exclusif du dossier (`.sauvegarde.verrou`), espace disque.
1. Transaction REPEATABLE READ en lecture seule, instantané exporté
   (`pg_export_snapshot`) ; comptes de lignes par table, révision Alembic,
   empreintes des agrégats métier (7.2-B3) et des colonnes, dans cet instantané.
2. `pg_dump -Fc -Z zstd:6 --snapshot=…` (le même instant), chiffré à la volée
   par `age -R <fichier de clé publique>` dans `prediction_<UTC>.dump.age.partiel` (mode 0600).
3. En-tête age et taille vérifiés, SHA-256 calculé, puis manifeste
   `prediction_<UTC>.json` ; renommages : `.partiel` n'est jamais une sauvegarde
   (nettoyé à la passe suivante).
4. Copie distante du dump, vérifiée (SHA-256 de la copie relue par
   `rclone cat`), puis du manifeste, vérifié ; un écart retire du distant la
   moitié de paire écrite. Puis rattrapage : les sauvegardes locales gardées
   qui manquent au distant y sont copiées et vérifiées. Sans la clé privée,
   c'est tout ce que l'hôte peut prouver ; seule une restauration prouve la
   sauvegarde. Dès la paire de la passe vérifiée au distant, et avant le
   rattrapage, le marqueur `.derniere-copie-distante.json` (instant, fichier,
   sha256 ; écriture atomique, 0600) est écrit : c'est lui, pas le manifeste
   local, qui dit à la boucle quotidienne que la sauvegarde du jour est faite
   (correctif P13). Un échec de son écriture : code 1, étape « marqueur ».
5. Rétention (`a_conserver`) locale et distante (sauf `--sans-retention-distante` :
   cycle de vie du bucket), seulement après ces vérifications ; la sauvegarde
   qui vient d'être vérifiée n'est jamais supprimée ; les moitiés de paire
   orphelines plus anciennes que la plus ancienne sauvegarde gardée aussi.

Code de sortie : 0 si tout est fait, 1 sinon (les sauvegardes précédentes
restent intactes ; sans copie distante vérifiée, aucune rétention).

Jamais journalisés : une URL avec mot de passe, une clé, un identifiant rclone.
Chaque sous-processus reçoit un environnement minimal (pas de
`DATABASE_URL_*` pour rclone, pas d'identifiant rclone pour pg_dump).
"""

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from sqlalchemy import text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.pool import NullPool

from app.data import migration
from app.data.base_donnees import creer_moteur
from app.data.comptes_postgresql import UTILISATEUR_SAUVEGARDE, VARIABLE_URL_SAUVEGARDE

logger = logging.getLogger("sauvegarder_postgresql")

CODE_OK = 0
CODE_ECHEC = 1

VARIABLE_CLE_PUBLIQUE = "SAUVEGARDE_CLE_PUBLIQUE_FICHIER"
VARIABLE_DOSSIER = "SAUVEGARDE_DOSSIER"
VARIABLE_DISTANT = "SAUVEGARDE_DISTANT"
VARIABLE_DELAI = "SAUVEGARDE_DELAI_MAX_S"
VARIABLE_ESPACE = "SAUVEGARDE_ESPACE_MINIMAL_OCTETS"
VARIABLE_COMMIT = "GIT_COMMIT"
DOSSIER_DEFAUT = "/sauvegardes"
DELAI_DEFAUT_S = 7200
ESPACE_MINIMAL_DEFAUT = 1024 ** 3
VERROU = ".sauvegarde.verrou"
VERROU_PERIME_S = 12 * 3600
# Marqueurs de la boucle quotidienne (correctif P13) : fichiers cachés, que
# `instant_du_nom` ne reconnaît pas (ni rétention, ni orphelins, ni rattrapage).
MARQUEUR_COPIE_DISTANTE = ".derniere-copie-distante.json"
MARQUEUR_ECHEC = ".dernier-echec"
FORMAT_INSTANT = "%Y-%m-%dT%H:%M:%SZ"

PREFIXE = "prediction_"
SUFFIXE_DUMP = ".dump.age"
SUFFIXE_MANIFESTE = ".json"
SUFFIXE_PARTIEL = ".partiel"
FORMAT_HORODATAGE = "%Y%m%dT%H%M%SZ"
_NOM = re.compile(r"^prediction_(\d{8}T\d{6}Z)(\.dump\.age|\.json)$")
EN_TETE_AGE = b"age-encryption.org/v1\n"
COMPRESSION = "zstd:6"
FORMAT_MANIFESTE = 1

# Rétention (décision du propriétaire, 2026-12-27).
JOURS = 7
SEMAINES = 4
MOIS = 6

_SCHEMAS_SYSTEME = "('pg_catalog', 'information_schema')"

# Options d'URL admises -> variable libpq (même réglage pour la connexion de
# l'instantané, qui les reçoit par l'URL, et pour pg_dump).
OPTIONS_URL = {"sslmode": "PGSSLMODE", "sslrootcert": "PGSSLROOTCERT"}
# Environnement de base transmis aux sous-processus.
_ENV_BASE = ("PATH", "HOME", "LANG", "LC_ALL", "TZ")


class ErreurSauvegarde(RuntimeError):
    """Erreur de l'outil : son message ne contient aucun secret."""


# -- noms et rétention (fonctions pures)

def horodatage(instant: datetime) -> str:
    return instant.astimezone(timezone.utc).strftime(FORMAT_HORODATAGE)


def nom_dump(instant: datetime) -> str:
    return f"{PREFIXE}{horodatage(instant)}{SUFFIXE_DUMP}"


def nom_manifeste_pour(nom_du_dump: str) -> str:
    """`prediction_<UTC>.dump.age` -> `prediction_<UTC>.json`."""
    if not nom_du_dump.endswith(SUFFIXE_DUMP):
        raise ErreurSauvegarde(f"Nom de sauvegarde inattendu : {nom_du_dump} (attendu {PREFIXE}<UTC>{SUFFIXE_DUMP})")
    return nom_du_dump[: -len(SUFFIXE_DUMP)] + SUFFIXE_MANIFESTE


def instant_du_nom(nom: str) -> Optional[datetime]:
    """Instant UTC d'un nom de dump ou de manifeste ; None pour tout autre
    nom (`.partiel` compris)."""
    trouve = _NOM.match(nom)
    if not trouve:
        return None
    return datetime.strptime(trouve.group(1), FORMAT_HORODATAGE).replace(tzinfo=timezone.utc)


def sauvegardes_completes(noms: Iterable[str]) -> List[datetime]:
    """Instants des sauvegardes dont le dump ET le manifeste sont présents,
    du plus ancien au plus récent."""
    dumps, manifestes = set(), set()
    for nom in noms:
        instant = instant_du_nom(nom)
        if instant is None:
            continue
        (dumps if nom.endswith(SUFFIXE_DUMP) else manifestes).add(instant)
    return sorted(dumps & manifestes)


def a_conserver(liste: Iterable[datetime], aujourd_hui: date) -> Set[datetime]:
    """Sauvegardes à garder (instants UTC) :

    - la plus récente de chacun des 7 jours les plus récents qui en ont une ;
    - pour chacune des 4 semaines ISO les plus récentes qui en ont une, la
      plus récente faite un dimanche, sinon la plus récente de la semaine ;
    - pour chacun des 6 mois les plus récents qui en ont une, la plus récente
      faite un 1er du mois, sinon la plus récente du mois.

    Jours, semaines et mois sont comptés parmi ceux qui ont une sauvegarde (un
    trou ne fait rien perdre) et jusqu'à `aujourd_hui` ; une sauvegarde datée
    après `aujourd_hui` (horloge décalée) est toujours gardée. Dates UTC.
    """
    instants = sorted(set(liste))
    gardes: Set[datetime] = {i for i in instants if i.date() > aujourd_hui}
    passes = [i for i in instants if i.date() <= aujourd_hui]

    def plus_recente_par(cle, prefere, nombre: int) -> None:
        groupes: Dict[tuple, List[datetime]] = {}
        for instant in passes:
            groupes.setdefault(cle(instant), []).append(instant)
        for groupe in sorted(groupes, reverse=True)[:nombre]:
            membres = groupes[groupe]
            preferes = [i for i in membres if prefere(i)]
            gardes.add(max(preferes or membres))

    plus_recente_par(lambda i: (i.date(),), lambda i: True, JOURS)
    plus_recente_par(lambda i: tuple(i.date().isocalendar()[:2]), lambda i: i.date().isoweekday() == 7, SEMAINES)
    plus_recente_par(lambda i: (i.year, i.month), lambda i: i.day == 1, MOIS)
    return gardes


def a_supprimer(liste: Iterable[datetime], aujourd_hui: date, protegee: Optional[datetime] = None) -> List[datetime]:
    """Complément de `a_conserver`, sans jamais `protegee` (la sauvegarde
    qui vient d'être vérifiée)."""
    instants = set(liste)
    gardes = a_conserver(instants, aujourd_hui)
    return sorted(i for i in instants - gardes if i != protegee)



def orphelins(noms: Iterable[str]) -> List[str]:
    """Moitiés de paire : dump sans manifeste ou manifeste sans dump."""
    noms = list(noms)
    completes = set(sauvegardes_completes(noms))
    return sorted(n for n in noms if instant_du_nom(n) is not None and instant_du_nom(n) not in completes)


def plan_retention(noms: Iterable[str], aujourd_hui: date,
                   protegee: Optional[datetime] = None) -> Tuple[List[str], List[str]]:
    """(fichiers des sauvegardes complètes à supprimer, moitiés orphelines à
    supprimer). Une orpheline n'est supprimée que si elle est plus ancienne
    que la plus ancienne sauvegarde complète gardée (une passe en cours ou
    interrompue récemment n'est jamais touchée)."""
    noms = list(noms)
    completes = sauvegardes_completes(noms)
    a_retirer = []
    for instant in a_supprimer(completes, aujourd_hui, protegee):
        a_retirer.extend(_fichiers(instant))
    gardees = a_conserver(completes, aujourd_hui) | ({protegee} if protegee in completes else set())
    if not gardees:
        return a_retirer, []
    plus_ancienne = min(gardees)
    return a_retirer, [n for n in orphelins(noms) if instant_du_nom(n) < plus_ancienne]


def _fichiers(instant: datetime) -> Tuple[str, str]:
    nom = nom_dump(instant)
    return nom, nom_manifeste_pour(nom)


def utc(instant: datetime) -> datetime:
    """Instant en UTC : un instant naïf est pris pour de l'UTC (règle du
    projet), un instant conscient est converti."""
    return instant.replace(tzinfo=timezone.utc) if instant.tzinfo is None else instant.astimezone(timezone.utc)


# -- secrets et sous-processus

def message_sans_secret(erreur: BaseException) -> str:
    """Jamais str() d'une exception du pilote ou d'un sous-processus : elle
    pourrait citer une URL. Nos erreurs gardent leur message."""
    if isinstance(erreur, ErreurSauvegarde):
        return str(erreur)
    origine = getattr(erreur, "orig", erreur)
    sqlstate = getattr(origine, "sqlstate", None)
    diagnostic = getattr(origine, "diag", None)
    primaire = getattr(diagnostic, "message_primary", None) if diagnostic is not None else None
    if sqlstate and primaire:
        masque = re.sub(r'"[^"]*"', '"…"', primaire)
        return f"SQLSTATE {sqlstate} : {masque}"
    if isinstance(origine, OSError):
        return f"erreur système (errno {origine.errno})"
    return f"{type(erreur).__name__} (connexion ou requête impossible : vérifier le serveur et {VARIABLE_URL_SAUVEGARDE})"


def binaire(nom: str) -> str:
    chemin = shutil.which(nom)
    if not chemin:
        raise ErreurSauvegarde(f"{nom} introuvable dans le PATH (image backend/Dockerfile.sauvegarde)")
    return chemin


def _env_base() -> Dict[str, str]:
    return {k: os.environ[k] for k in _ENV_BASE if k in os.environ}


def verifier_options_url(url: str) -> None:
    """Seules `sslmode` et `sslrootcert` sont admises dans l'URL : pg_dump et
    la connexion de l'instantané utilisent alors les mêmes réglages."""
    inconnues = sorted(set(make_url(url).query) - set(OPTIONS_URL))
    if inconnues:
        raise ErreurSauvegarde(f"Option(s) d'URL non prises en charge : {', '.join(inconnues)} "
                               f"(admises : {', '.join(OPTIONS_URL)})")


def env_libpq(url: str) -> Dict[str, str]:
    """Environnement minimal de pg_dump / pg_restore : PATH, HOME, LANG…,
    et les variables libpq tirées de l'URL ; le mot de passe passe par
    l'environnement, jamais par la ligne de commande. Pour une URL sans mot
    de passe, `PGPASSWORD` de l'environnement est transmis. Rien d'autre
    (ni `DATABASE_URL_*`, ni identifiant rclone)."""
    verifier_options_url(url)
    u = make_url(url)
    env = _env_base()
    valeurs = {"PGHOST": u.host, "PGPORT": str(u.port) if u.port else None, "PGUSER": u.username,
               "PGPASSWORD": u.password or os.environ.get("PGPASSWORD"), "PGDATABASE": u.database}
    for option, variable in OPTIONS_URL.items():
        if option in u.query:
            valeur = u.query[option]
            valeurs[variable] = valeur if isinstance(valeur, str) else valeur[-1]
    env.update({k: v for k, v in valeurs.items() if v})
    env["PGCONNECT_TIMEOUT"] = os.environ.get("PGCONNECT_TIMEOUT", "15")
    return env


def env_rclone() -> Dict[str, str]:
    """Environnement minimal de rclone : PATH, HOME, LANG… et les seules
    variables `RCLONE_*` (identifiants par `RCLONE_CONFIG_<REMOTE>_*`) ;
    quelques réglages par défaut (les `RCLONE_*` déjà posées l'emportent)."""
    env = _env_base()
    env.update({k: v for k, v in os.environ.items() if k.startswith("RCLONE_")})
    env.setdefault("RCLONE_RETRIES", "3")
    env.setdefault("RCLONE_LOW_LEVEL_RETRIES", "5")
    env.setdefault("RCLONE_CONTIMEOUT", "15s")
    env.setdefault("RCLONE_STATS_LOG_LEVEL", "DEBUG")
    return env


def env_age() -> Dict[str, str]:
    """Environnement minimal d'age : PATH, HOME, LANG…"""
    return _env_base()


def _derniere_ligne(sortie: bytes) -> str:
    lignes = [l.strip() for l in sortie.decode("utf-8", "replace").splitlines() if l.strip()]
    return lignes[-1][:300] if lignes else "aucun message"


def rclone(*arguments: str, sortie=None, verifier: bool = True) -> subprocess.CompletedProcess:
    """Lance rclone (identifiants dans l'environnement). En cas d'échec, seule
    la dernière ligne d'erreur est gardée (jamais d'identifiant : rclone ne
    les affiche pas)."""
    resultat = subprocess.run([binaire("rclone"), *arguments], env=env_rclone(), stdout=sortie or subprocess.PIPE,
                              stderr=subprocess.PIPE, check=False)
    if verifier and resultat.returncode != 0:
        raise ErreurSauvegarde(f"rclone {arguments[0]} en échec (code {resultat.returncode}) : "
                               f"{_derniere_ligne(resultat.stderr)}")
    return resultat


def joindre_distant(distant: str, nom: str) -> str:
    return f"{distant.rstrip('/')}/{nom}" if not distant.endswith(":") else f"{distant}{nom}"


def sha256_fichier(chemin: Path) -> Tuple[str, int]:
    hachage, taille = hashlib.sha256(), 0
    with open(chemin, "rb") as fichier:
        for bloc in iter(lambda: fichier.read(8 * 1024 * 1024), b""):
            hachage.update(bloc)
            taille += len(bloc)
    return hachage.hexdigest(), taille


def sha256_distant(chemin_distant: str) -> Tuple[str, int]:
    """SHA-256 et taille de la copie distante, relue en flux (`rclone cat`)."""
    hachage, taille = hashlib.sha256(), 0
    with tempfile.TemporaryFile() as erreurs:
        processus = subprocess.Popen([binaire("rclone"), "cat", chemin_distant], env=env_rclone(),
                                     stdout=subprocess.PIPE, stderr=erreurs)
        for bloc in iter(lambda: processus.stdout.read(8 * 1024 * 1024), b""):
            hachage.update(bloc)
            taille += len(bloc)
        processus.stdout.close()
        code = processus.wait()
        if code != 0:
            erreurs.seek(0)
            raise ErreurSauvegarde(f"rclone cat en échec (code {code}) : {_derniere_ligne(erreurs.read())}")
    return hachage.hexdigest(), taille


# -- clé publique

def lire_destinataires(chemin: Path) -> List[str]:
    """Destinataires `age1…` du fichier de clé publique (commentaires
    ignorés, BOM toléré). Refus d'une clé privée (`AGE-SECRET-KEY-…`) : elle
    n'a rien à faire sur l'hôte."""
    try:
        contenu = Path(chemin).read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise ErreurSauvegarde(f"{VARIABLE_CLE_PUBLIQUE} : fichier illisible en UTF-8 (une clé publique age1… "
                               "par ligne attendue)") from None
    except OSError as erreur:
        raise ErreurSauvegarde(f"Clé publique illisible ({VARIABLE_CLE_PUBLIQUE}, errno {erreur.errno})") from None
    if "AGE-SECRET-KEY-" in contenu.upper():
        raise ErreurSauvegarde(f"{VARIABLE_CLE_PUBLIQUE} désigne une clé PRIVÉE : refus ; seule la clé publique "
                               "(age1…) va sur l'hôte, la clé privée reste hors ligne")
    destinataires = [l.strip() for l in contenu.splitlines() if l.strip() and not l.strip().startswith("#")]
    if not destinataires or not all(re.fullmatch(r"age1[0-9a-z]{20,}", d) for d in destinataires):
        raise ErreurSauvegarde(f"{VARIABLE_CLE_PUBLIQUE} : une clé publique age (age1…) par ligne attendue")
    return destinataires


def empreinte_destinataires(destinataires: Sequence[str]) -> str:
    """Empreinte de la (des) clé(s) publique(s), pour savoir quelle clé
    privée ouvre la sauvegarde sans écrire la clé elle-même."""
    return "sha256:" + hashlib.sha256("\n".join(sorted(destinataires)).encode("ascii")).hexdigest()[:16]


# -- état de la base dans l'instantané

def tables_utilisateur(connexion: Connection) -> List[Tuple[str, str]]:
    return [tuple(r) for r in connexion.execute(text(
        "SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        f"WHERE c.relkind IN ('r', 'p') AND n.nspname NOT IN {_SCHEMAS_SYSTEME} "
        "AND n.nspname NOT LIKE 'pg\\_toast%' AND n.nspname NOT LIKE 'pg\\_temp%' ORDER BY 1, 2"))]


def compter_lignes(connexion: Connection) -> Dict[str, int]:
    """Lignes par table (`schéma.table`), toutes tables hors catalogue."""
    comptes = {}
    for schema, table in tables_utilisateur(connexion):
        nom = f'"{schema}"."{table}"'
        comptes[f"{schema}.{table}"] = connexion.execute(text(f"SELECT count(*) FROM {nom}")).scalar()
    return comptes


def lire_revision(connexion: Connection) -> Optional[str]:
    if not connexion.execute(text("SELECT to_regclass('public.alembic_version') IS NOT NULL")).scalar():
        return None
    revisions = connexion.execute(text("SELECT version_num FROM public.alembic_version")).scalars().all()
    return revisions[0] if len(revisions) == 1 else None


def empreinte_colonnes(connexion: Connection) -> str:
    """SHA-256 des colonnes (schéma, table, nom, type, nullabilité, défaut)
    de toutes les tables hors catalogue : la restauration prouve que la
    structure n'a pas changé."""
    # pg_catalog plutôt qu'information_schema : ce dernier filtre selon les
    # droits de l'utilisateur, pas le catalogue.
    lignes = connexion.execute(text(
        "SELECT n.nspname, c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, "
        "pg_get_expr(d.adbin, d.adrelid) FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
        "LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
        f"WHERE c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped "
        f"AND n.nspname NOT IN {_SCHEMAS_SYSTEME} AND n.nspname NOT LIKE 'pg\\_%' "
        "ORDER BY 1, 2, 3")).all()
    texte = json.dumps([list(map(lambda v: None if v is None else str(v), l)) for l in lignes], separators=(",", ":"))
    return hashlib.sha256(texte.encode("utf-8")).hexdigest()


def etat_base(connexion: Connection) -> dict:
    """Comptes, révision, empreintes des agrégats (si la base est à head)
    et des colonnes, version du serveur : dans la transaction de `connexion`."""
    from app.jobs.migrer_vers_postgresql import empreintes_agregats

    revision = lire_revision(connexion)
    etat = {
        "serveur": connexion.execute(text("SHOW server_version")).scalar(),
        "base": connexion.execute(text("SELECT current_database()")).scalar(),
        "revision": revision,
        "lignes": compter_lignes(connexion),
        "colonnes": empreinte_colonnes(connexion),
        "agregats": None,
    }
    if revision == migration.revision_head():
        etat["agregats"] = empreintes_agregats(connexion)
    else:
        logger.warning("Base à la révision %s, pas %s : agrégats métier non calculés", revision,
                       migration.revision_head())
    return etat


# -- fichiers, verrou, espace

def ouvrir_ecriture_0600(chemin: Path):
    """Fichier neuf, mode 0600 (refus s'il existe déjà)."""
    descripteur = os.open(str(chemin), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    return os.fdopen(descripteur, "wb")


class Verrou:
    """Verrou exclusif d'un dossier de sauvegardes : fichier créé par
    O_CREAT|O_EXCL (portable), avec pid et heure UTC, retiré par `liberer`.
    Un verrou existant fait refuser la passe ; plus vieux que 12 h, il est
    signalé comme périmé, jamais retiré automatiquement."""

    def __init__(self, dossier: Path):
        self.chemin = Path(dossier) / VERROU
        self.pris = False

    def prendre(self) -> None:
        try:
            descripteur = os.open(str(self.chemin), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            raise ErreurSauvegarde(self._message_occupe()) from None
        with os.fdopen(descripteur, "w", encoding="utf-8") as fichier:
            fichier.write(f"pid {os.getpid()} depuis {datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}\n")
        self.pris = True

    def liberer(self) -> None:
        if self.pris:
            self.chemin.unlink(missing_ok=True)
            self.pris = False

    def _message_occupe(self) -> str:
        try:
            age = time.time() - self.chemin.stat().st_mtime
            contenu = self.chemin.read_text(encoding="utf-8", errors="replace").strip()[:80]
        except OSError:
            age, contenu = 0, "illisible"
        message = f"Verrou {self.chemin} présent ({contenu}) : une autre sauvegarde tourne sur ce dossier, refus"
        if age > VERROU_PERIME_S:
            message += (f" ; verrou de plus de 12 h ({age / 3600:.0f} h), probablement laissé par une passe "
                        f"interrompue : vérifier qu'aucune sauvegarde ne tourne, puis supprimer {self.chemin} "
                        "à la main")
        return message


def nettoyer_partiels(dossier: Path) -> None:
    """Restes d'une passe interrompue : jamais comptés comme sauvegarde.
    Appelé seulement sous le verrou."""
    for chemin in sorted(dossier.glob(f"{PREFIXE}*{SUFFIXE_PARTIEL}")):
        chemin.unlink(missing_ok=True)
        logger.info("Fichier partiel d'une passe interrompue supprimé : %s", chemin.name)
    # Temporaires des marqueurs (`ecrire_atomique_0600` interrompue).
    for marqueur in (MARQUEUR_COPIE_DISTANTE, MARQUEUR_ECHEC):
        for chemin in sorted(dossier.glob(f"{marqueur}.*.tmp")):
            chemin.unlink(missing_ok=True)
            logger.info("Temporaire de marqueur d'une écriture interrompue supprimé : %s", chemin.name)


def _entier_positif(variable: str, defaut: int) -> int:
    valeur = os.environ.get(variable)
    if not valeur:
        return defaut
    try:
        nombre = int(valeur)
    except ValueError:
        nombre = 0
    if nombre <= 0:
        raise ErreurSauvegarde(f"{variable} : entier positif attendu")
    return nombre


def verifier_espace(dossier: Path) -> int:
    """Refus si l'espace libre est sous 2 × la taille de la dernière
    sauvegarde locale (ou `SAUVEGARDE_ESPACE_MINIMAL_OCTETS`, 1 Gio par
    défaut, s'il n'y en a pas). Renvoie l'espace exigé."""
    dumps = sorted(dossier.glob(f"{PREFIXE}*{SUFFIXE_DUMP}"))
    exige = 2 * dumps[-1].stat().st_size if dumps else _entier_positif(VARIABLE_ESPACE, ESPACE_MINIMAL_DEFAUT)
    libre = shutil.disk_usage(dossier).free
    if libre < exige:
        raise ErreurSauvegarde(
            f"Espace libre insuffisant dans {dossier} : {libre} octets, {exige} exigés ("
            + ("2 × la dernière sauvegarde" if dumps else VARIABLE_ESPACE) + ") ; rien n'a été écrit")
    return exige


def verifier_en_tete_age(chemin: Path) -> None:
    with open(chemin, "rb") as fichier:
        debut = fichier.read(len(EN_TETE_AGE))
    if debut != EN_TETE_AGE:
        raise ErreurSauvegarde(f"{chemin.name} : en-tête age absent, fichier non chiffré ou tronqué")


@dataclass
class Configuration:
    url: str
    cle_publique: Path
    dossier: Path
    distant: str
    retention_distante: bool = field(default=True)


def configuration(args) -> Configuration:
    url = os.environ.get(VARIABLE_URL_SAUVEGARDE)
    if not url:
        raise ErreurSauvegarde(f"{VARIABLE_URL_SAUVEGARDE} absente : URL de {UTILISATEUR_SAUVEGARDE} exigée")
    try:
        backend = make_url(url).get_backend_name()
    except Exception:  # noqa: BLE001 — le message citerait l'URL
        raise ErreurSauvegarde(f"{VARIABLE_URL_SAUVEGARDE} illisible") from None
    if backend != "postgresql":
        raise ErreurSauvegarde(f"{VARIABLE_URL_SAUVEGARDE} doit désigner une base PostgreSQL")
    verifier_options_url(url)
    cle = os.environ.get(VARIABLE_CLE_PUBLIQUE)
    if not cle:
        raise ErreurSauvegarde(f"{VARIABLE_CLE_PUBLIQUE} absente : fichier de la clé publique age exigé")
    distant = args.distant or os.environ.get(VARIABLE_DISTANT)
    if not distant:
        raise ErreurSauvegarde(f"{VARIABLE_DISTANT} absente : chemin rclone remote:bucket/dossier exigé")
    dossier = Path(args.dossier or os.environ.get(VARIABLE_DOSSIER) or DOSSIER_DEFAUT)
    if not dossier.is_dir():
        raise ErreurSauvegarde(f"Dossier des sauvegardes absent : {dossier}")
    return Configuration(url, Path(cle), dossier, distant, retention_distante=not args.sans_retention_distante)


# -- étapes

def dumper(config: Configuration, partiel: Path, delai: int) -> dict:
    """Instantané, état de la base, puis pg_dump | age vers `partiel`.
    Renvoie l'état de la base (comptes, révision, empreintes)."""
    engine = creer_moteur(config.url, poolclass=NullPool)
    try:
        with engine.connect() as connexion:
            connexion = connexion.execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
            with connexion.begin():
                instantane = connexion.execute(text("SELECT pg_export_snapshot()")).scalar()
                debut = time.monotonic()
                etat = etat_base(connexion)
                etat["duree_etat_s"] = round(time.monotonic() - debut, 1)
                logger.info("Instantané exporté ; état lu en %.1f s : révision %s, %d tables, %d lignes",
                            etat["duree_etat_s"], etat["revision"], len(etat["lignes"]), sum(etat["lignes"].values()))
                debut = time.monotonic()
                _pg_dump_chiffre(config.url, instantane, config.cle_publique, partiel, delai)
                etat["duree_pg_dump_age_s"] = round(time.monotonic() - debut, 1)
                logger.info("pg_dump | age terminé en %.1f s", etat["duree_pg_dump_age_s"])
    finally:
        engine.dispose()
    return etat


def _arreter(*processus) -> None:
    for p in processus:
        if p is not None and p.poll() is None:
            p.kill()
    for p in processus:
        if p is not None:
            try:
                p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                logger.error("Processus %s non arrêté après kill", p.pid)


def _pg_dump_chiffre(url: str, instantane: str, destinataires_fichier: Path, partiel: Path, delai: int) -> None:
    """pg_dump | age -> `partiel`. Le code et le message d'age sont lus en
    premier : si age échoue, pg_dump reçoit SIGPIPE, conséquence et non
    cause. Les deux processus sont tués et attendus en cas d'erreur ou au
    bout de `delai` secondes."""
    pg_dump, age = binaire("pg_dump"), binaire("age")
    with ouvrir_ecriture_0600(partiel) as sortie, tempfile.TemporaryFile() as err_dump, \
            tempfile.TemporaryFile() as err_age:
        dump = chiffre = None
        try:
            dump = subprocess.Popen(
                [pg_dump, "--format=custom", f"--compress={COMPRESSION}", f"--snapshot={instantane}",
                 "--no-password"],
                env=env_libpq(url), stdout=subprocess.PIPE, stderr=err_dump)
            chiffre = subprocess.Popen([age, "--encrypt", "-R", str(destinataires_fichier)], stdin=dump.stdout,
                                       stdout=sortie, stderr=err_age, env=env_age())
            dump.stdout.close()  # age seul lit le tube : pg_dump reçoit SIGPIPE si age s'arrête
            fin = time.monotonic() + delai
            try:
                code_age = chiffre.wait(timeout=delai)
                code_dump = dump.wait(timeout=max(1.0, fin - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise ErreurSauvegarde(f"pg_dump | age dépasse {delai} s ({VARIABLE_DELAI}) : processus arrêtés") \
                    from None
        except BaseException:
            _arreter(dump, chiffre)
            raise
        sortie.flush()
        os.fsync(sortie.fileno())
        err_age.seek(0)
        message_age = _derniere_ligne(err_age.read())
        err_dump.seek(0)
        message_dump = _derniere_ligne(err_dump.read())
        if code_age != 0:
            logger.error("age : code %d : %s", code_age, message_age)
            if code_dump != 0:
                logger.error("pg_dump : code %d (probablement la conséquence de l'arrêt d'age) : %s", code_dump,
                             message_dump)
            raise ErreurSauvegarde(f"age en échec (code {code_age}) : {message_age}")
        if code_dump != 0:
            logger.error("pg_dump : code %d : %s", code_dump, message_dump)
            raise ErreurSauvegarde(f"pg_dump en échec (code {code_dump}) : {message_dump}")


def version_pg_dump() -> str:
    resultat = subprocess.run([binaire("pg_dump"), "--version"], capture_output=True, text=True, check=False,
                              env=_env_base())
    return resultat.stdout.strip()


def ecrire_manifeste(chemin_partiel: Path, manifeste: dict) -> None:
    with ouvrir_ecriture_0600(chemin_partiel) as fichier:
        fichier.write((json.dumps(manifeste, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
        fichier.flush()
        os.fsync(fichier.fileno())


def ecrire_atomique_0600(chemin: Path, contenu: bytes) -> None:
    """Écrit `chemin` d'un coup : fichier temporaire du même dossier (mode
    0600, fsync), puis `os.replace`. Un lecteur voit l'ancien contenu ou le
    nouveau, jamais un fichier à moitié écrit. `mkstemp` crée le fichier en
    0600. Le renommage n'est pas synchronisé au niveau du dossier : une
    panne peut seulement perdre la nouvelle version (côté sûr : une
    sauvegarde de plus)."""
    descripteur, temporaire = tempfile.mkstemp(dir=str(chemin.parent), prefix=chemin.name + ".", suffix=".tmp")
    try:
        with os.fdopen(descripteur, "wb") as fichier:
            fichier.write(contenu)
            fichier.flush()
            os.fsync(fichier.fileno())
        os.replace(temporaire, chemin)
    except BaseException:
        Path(temporaire).unlink(missing_ok=True)
        raise


def ecrire_marqueur_copie_distante(dossier: Path, instant: datetime, fichier: str, sha256: str) -> None:
    """Marqueur lu par la boucle quotidienne : la paire de cette passe est
    copiée et vérifiée hors de l'hôte (correctif P13)."""
    contenu = {"instant": utc(instant).strftime(FORMAT_INSTANT), "fichier": fichier, "sha256": sha256}
    ecrire_atomique_0600(Path(dossier) / MARQUEUR_COPIE_DISTANTE,
                         (json.dumps(contenu, sort_keys=True) + "\n").encode("utf-8"))


def retirer_distant(chemin_distant: str) -> None:
    """Suppression distante au mieux (après un échec) : journalisée."""
    resultat = rclone("deletefile", chemin_distant, verifier=False)
    if resultat.returncode == 0:
        logger.warning("Copie distante retirée : %s", chemin_distant.rsplit("/", 1)[-1])
    else:
        logger.error("Copie distante %s non retirée (code %d) : %s", chemin_distant.rsplit("/", 1)[-1],
                     resultat.returncode, _derniere_ligne(resultat.stderr))


def copier_et_verifier(distant: str, chemin: Path, sha256: str, taille: int) -> None:
    cible = joindre_distant(distant, chemin.name)
    debut = time.monotonic()
    rclone("copyto", str(chemin), cible)
    distant_sha, distant_taille = sha256_distant(cible)
    if (distant_sha, distant_taille) != (sha256, taille):
        raise ErreurSauvegarde(f"Copie distante de {chemin.name} différente : sha256 {distant_sha[:16]}…, "
                               f"{distant_taille} octets (local {sha256[:16]}…, {taille} octets)")
    logger.info("Copie distante de %s vérifiée (sha256 %s…, %d octets) en %.1f s", chemin.name, sha256[:16],
                taille, time.monotonic() - debut)


def televerser_paire(distant: str, dump: Path, manifeste: Path, sha256: str, taille: int) -> None:
    """Dump copié et vérifié AVANT le manifeste, puis manifeste copié et
    vérifié ; un échec retire du distant ce que cet appel y a écrit (jamais
    de moitié de paire laissée par la passe)."""
    ecrits: List[str] = []
    try:
        ecrits.append(joindre_distant(distant, dump.name))
        copier_et_verifier(distant, dump, sha256, taille)
        ecrits.append(joindre_distant(distant, manifeste.name))
        copier_et_verifier(distant, manifeste, *sha256_fichier(manifeste))
    except BaseException:
        for chemin_distant in reversed(ecrits):
            retirer_distant(chemin_distant)
        raise


def lister_local(dossier: Path) -> List[str]:
    return [p.name for p in dossier.iterdir() if p.is_file()]


def lister_distant(distant: str) -> List[str]:
    resultat = rclone("lsf", "--files-only", distant)
    return [l.strip() for l in resultat.stdout.decode("utf-8", "replace").splitlines() if l.strip()]


def rattraper(dossier: Path, distant: str, aujourd_hui: date, protegee: Optional[datetime]) -> List[str]:
    """Copie (et vérifie) au distant les sauvegardes locales complètes
    gardées par la rétention qui y manquent (passe précédente dont la copie
    distante avait échoué). Renvoie leurs noms."""
    locales = sauvegardes_completes(lister_local(dossier))
    distantes = set(sauvegardes_completes(lister_distant(distant)))
    copiees = []
    for instant in sorted(a_conserver(locales, aujourd_hui) - distantes - {protegee}):
        nom_d, nom_m = _fichiers(instant)
        try:
            manifeste = json.loads((dossier / nom_m).read_text(encoding="utf-8"))
            attendu = (manifeste["sha256"], manifeste["taille"])
        except (OSError, ValueError, KeyError, TypeError):
            raise ErreurSauvegarde(f"Rattrapage : manifeste local {nom_m} illisible") from None
        if sha256_fichier(dossier / nom_d) != attendu:
            raise ErreurSauvegarde(f"Rattrapage : {nom_d} ne correspond plus à son manifeste (copie locale altérée)")
        televerser_paire(distant, dossier / nom_d, dossier / nom_m, *attendu)
        logger.info("Rattrapage : %s copiée au distant", nom_d)
        copiees.append(nom_d)
    return copiees


def retention_locale(dossier: Path, aujourd_hui: date, protegee: Optional[datetime], simulation: bool) -> List[str]:
    completes, orphelines = plan_retention(lister_local(dossier), aujourd_hui, protegee)
    if not simulation:
        for nom in completes + orphelines:
            (dossier / nom).unlink(missing_ok=True)
    _journaliser_retention("locale", completes, orphelines, simulation)
    return completes + orphelines


def retention_distante(distant: str, aujourd_hui: date, protegee: Optional[datetime], simulation: bool) -> List[str]:
    completes, orphelines = plan_retention(lister_distant(distant), aujourd_hui, protegee)
    if not simulation:
        for nom in completes + orphelines:
            rclone("deletefile", joindre_distant(distant, nom))
    _journaliser_retention("distante", completes, orphelines, simulation)
    return completes + orphelines


def _journaliser_retention(lieu: str, completes: List[str], orphelines: List[str], simulation: bool) -> None:
    verbe = "serait supprimé" if simulation else "supprimé"
    for nom, nature in [(n, "") for n in completes] + [(n, " (moitié de paire orpheline)") for n in orphelines]:
        logger.info("Rétention %s : %s%s %s", lieu, nom, nature, verbe)
        if simulation:
            print(f"[simulation] rétention {lieu} : {nom}{nature} {verbe}")
    if not completes and not orphelines:
        logger.info("Rétention %s : rien à supprimer", lieu)


def sauvegarder(config: Configuration, maintenant: Optional[datetime] = None) -> int:
    debut_total = time.monotonic()
    instant = utc(maintenant or datetime.now(timezone.utc)).replace(microsecond=0)
    dump = config.dossier / nom_dump(instant)
    manifeste = config.dossier / nom_manifeste_pour(dump.name)
    dump_partiel = dump.with_name(dump.name + SUFFIXE_PARTIEL)
    manifeste_partiel = manifeste.with_name(manifeste.name + SUFFIXE_PARTIEL)
    verrou = Verrou(config.dossier)
    etape = "préparation"
    try:
        destinataires = lire_destinataires(config.cle_publique)
        delai = _entier_positif(VARIABLE_DELAI, DELAI_DEFAUT_S)
        verrou.prendre()
        nettoyer_partiels(config.dossier)
        if dump.exists() or manifeste.exists():
            raise ErreurSauvegarde(f"{dump.name} existe déjà : rien n'est écrasé")
        verifier_espace(config.dossier)
        u = make_url(config.url)
        logger.info("Sauvegarde de %s@%s:%s/%s vers %s", u.username, u.host, u.port or 5432, u.database, dump.name)

        etape = "dump"
        debut = time.monotonic()
        etat = dumper(config, dump_partiel, delai)
        duree_dump = time.monotonic() - debut

        etape = "vérification locale"
        verifier_en_tete_age(dump_partiel)
        sha256, taille = sha256_fichier(dump_partiel)
        if taille <= len(EN_TETE_AGE):
            raise ErreurSauvegarde(f"{dump.name} : taille {taille} octets, sauvegarde vide")
        ecrire_manifeste(manifeste_partiel, {
            "format": FORMAT_MANIFESTE,
            "fichier": dump.name,
            "cree_le": instant.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "taille": taille,
            "sha256": sha256,
            "serveur": etat["serveur"],
            "base": etat["base"],
            "revision": etat["revision"],
            "lignes": etat["lignes"],
            "colonnes": etat["colonnes"],
            "agregats": etat["agregats"],
            "destinataire": empreinte_destinataires(destinataires),
            "destinataires": [empreinte_destinataires([d]) for d in destinataires],
            "pg_dump": version_pg_dump(),
            "outil_commit": os.environ.get(VARIABLE_COMMIT) or "inconnu",
            "compression": COMPRESSION,
            "duree_etat_s": etat["duree_etat_s"],
            "duree_pg_dump_age_s": etat["duree_pg_dump_age_s"],
            "duree_dump_s": round(duree_dump, 1),
        })
        os.replace(dump_partiel, dump)
        try:
            os.replace(manifeste_partiel, manifeste)
        except BaseException:
            dump.unlink(missing_ok=True)  # jamais de dump sans manifeste laissé par la passe
            raise
        logger.info("Sauvegarde locale %s : %d octets, sha256 %s…, dump %.1f s", dump.name, taille, sha256[:16],
                    duree_dump)

        etape = "copie distante"
        televerser_paire(config.distant, dump, manifeste, sha256, taille)

        # Correctif P13 : « faite » = paire de cette passe vérifiée hors de
        # l'hôte ; écrit avant rattrapage et rétention (un échec de ceux-ci
        # ne refait pas la sauvegarde du jour).
        etape = "marqueur"
        ecrire_marqueur_copie_distante(config.dossier, instant, dump.name, sha256)
        logger.info("Marqueur %s écrit : copie distante de %s vérifiée", MARQUEUR_COPIE_DISTANTE, dump.name)

        etape = "rattrapage distant"
        aujourd_hui = instant.date()
        rattraper(config.dossier, config.distant, aujourd_hui, instant)

        etape = "rétention locale"
        retention_locale(config.dossier, aujourd_hui, instant, simulation=False)
        etape = "rétention distante"
        if config.retention_distante:
            retention_distante(config.distant, aujourd_hui, instant, simulation=False)
        else:
            logger.info("Rétention distante désactivée (--sans-retention-distante) : cycle de vie du bucket")
    except Exception as erreur:  # noqa: BLE001 — aucune trace : elle pourrait citer l'URL
        logger.error("Sauvegarde en échec à l'étape « %s » : %s", etape, message_sans_secret(erreur))
        if verrou.pris:  # jamais les fichiers d'une autre passe
            for chemin in (dump_partiel, manifeste_partiel):
                chemin.unlink(missing_ok=True)
        if etape in ("copie distante", "rattrapage distant"):
            logger.error("Copie locale gardée (%s) ; aucune rétention appliquée", dump.name)
        elif etape == "marqueur":
            logger.error("Copies locale et distante gardées (%s) ; marqueur %s non écrit : la boucle quotidienne "
                         "réessaiera ; aucune rétention appliquée", dump.name, MARQUEUR_COPIE_DISTANTE)
        return CODE_ECHEC
    finally:
        verrou.liberer()
    logger.info("Sauvegarde terminée en %.1f s : %s (%d octets, sha256 %s…)", time.monotonic() - debut_total,
                dump.name, taille, sha256[:16])
    return CODE_OK


def simuler_retention(dossier: Path, distant: Optional[str], aujourd_hui: date) -> int:
    """Affiche ce que la rétention supprimerait, ne supprime rien, ne
    sauvegarde rien."""
    try:
        retention_locale(dossier, aujourd_hui, None, simulation=True)
        if distant:
            retention_distante(distant, aujourd_hui, None, simulation=True)
    except Exception as erreur:  # noqa: BLE001
        logger.error("Simulation en échec : %s", message_sans_secret(erreur))
        return CODE_ECHEC
    return CODE_OK


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Sauvegarde PostgreSQL chiffrée par age, copiée hors de l'hôte "
                                                 "(story 7.2-B2a)")
    parser.add_argument("--dossier", help=f"Dossier local des sauvegardes ({VARIABLE_DOSSIER}, défaut {DOSSIER_DEFAUT})")
    parser.add_argument("--distant", help=f"Chemin rclone remote:bucket/dossier ({VARIABLE_DISTANT})")
    parser.add_argument("--sans-retention-distante", action="store_true",
                        help="Ne supprime rien au distant (rétention confiée au cycle de vie du bucket, "
                             "obligatoire avec le verrouillage d'objet)")
    parser.add_argument("--simulation", action="store_true",
                        help="Rétention seulement : affiche ce qui serait supprimé, ne supprime ni ne sauvegarde rien")
    args = parser.parse_args(argv)
    if args.simulation:
        dossier = Path(args.dossier or os.environ.get(VARIABLE_DOSSIER) or DOSSIER_DEFAUT)
        if not dossier.is_dir():
            logger.error("Dossier des sauvegardes absent : %s", dossier)
            return CODE_ECHEC
        return simuler_retention(dossier, args.distant or os.environ.get(VARIABLE_DISTANT),
                                 datetime.now(timezone.utc).date())
    try:
        config = configuration(args)
    except ErreurSauvegarde as erreur:
        logger.error("Sauvegarde refusée : %s", erreur)
        return CODE_ECHEC
    return sauvegarder(config)


if __name__ == "__main__":
    sys.exit(main())
