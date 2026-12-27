"""Copie unique SQLite -> PostgreSQL, reprenable et vérifiée (story 7.2-B3).

Usage (depuis backend/, `DATABASE_URL_MIGRATION` = URL de `migration_user`) :
    python -m app.jobs.migrer_vers_postgresql --source copie.db [--taille-lot 20000]
    python -m app.jobs.migrer_vers_postgresql --source copie.db --verifier

Source : une copie SQLite consolidée (`sqlite3 hippique.db ".backup copie.db"`),
ouverte en lecture seule (`file:…?mode=ro&immutable=1`), jamais écrite. Refus
si un `-wal` ou un `-journal` non vide l'accompagne, si sa révision Alembic est
inconnue, si ses colonnes diffèrent de celles des modèles, et, avant la
première écriture, si une valeur serait rejetée par PostgreSQL ou si une ligne
référence un parent absent (`PRAGMA foreign_key_check`). Son empreinte (SHA-256
et taille) est gardée dans le journal, et recalculée en fin de passe.

Cible : la base PostgreSQL de `DATABASE_URL_MIGRATION` (pilote
`postgresql+psycopg://`), à `head`. L'outil s'y connecte en `migration_user`
puis fait `SET ROLE role_proprietaire` (`endosser_proprietaire`). Refus d'un
super-utilisateur ou d'un compte BYPASSRLS, d'une base pas à `head`, et de
toute autre session ouverte sur la base par l'un des cinq utilisateurs de
service ou par `migration_user` (l'api migre à son démarrage) : un seul
écrivain.

Copie : par lots ordonnés par id (`--taille-lot`, au plus 100 000), lus à travers
les modèles SQLAlchemy (instants UTC conscients, booléens, dates) et écrits par
`COPY`. Ordre : courses, chevaux, participations, performances_historiques,
performances_historiques_quarantaine (révision 0007, mêmes contrôles),
cotes_instantanees, puis prediction_runs avec prediction_chevaux : un lot de
runs et toutes leurs lignes de chevaux tiennent dans une même transaction (le
scellement de 0003 refuse un cheval ajouté à un run déjà validé). Chaque lot et
sa progression dans le journal `migration_donnees.journal_import` sont validés
ensemble : une relance reprend après le dernier lot validé.

Fin : séquences remises à `max(id)`, puis contrôles (comptes, `sum(id)`,
empreinte SHA-256 de chaque ligne dans l'ordre des id, agrégats métier,
structure, séquences), une ligne de rapport par contrôle.

Codes de sortie : 0 tout concorde, 1 un contrôle échoue, la copie s'est
interrompue, ou un refus survient après le début des écritures, 2 refus avant
toute écriture de cette passe (une relance peut refuser après qu'une passe
précédente a écrit).

Jamais : écrire dans la source, TRUNCATE ou DELETE dans la cible, désactiver la
RLS, le scellement ou les clés étrangères, journaliser une URL avec mot de
passe ou le contenu d'une ligne.
"""

import argparse
import hashlib
import itertools
import json
import logging
import math
import os
import re
import sqlite3
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import psycopg
from psycopg import sql
from sqlalchemy import (
    Boolean, CheckConstraint, Float, Integer, LargeBinary, String, Table, UniqueConstraint, cast, func, inspect,
    literal_column, select, text,
)
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.pool import NullPool

from app.data import migration
from app.data.base_donnees import SCHEMA_COURSES, SCHEMA_JOURNAL_MIGRATION, creer_moteur
from app.data.comptes_postgresql import (
    UTILISATEUR_MIGRATION, UTILISATEURS, VARIABLE_URL_MIGRATION, MigrationRefusee, endosser_proprietaire,
)
from app.data.models import Base

logger = logging.getLogger("migrer_vers_postgresql")

CODE_OK = 0
CODE_ECHEC = 1
CODE_REFUS = 2

PILOTE = "postgresql+psycopg"
TAILLE_LOT_DEFAUT = 20_000
TAILLE_LOT_MAX = 100_000

# Ordre d'import (clés étrangères) ; les deux dernières sont copiées ensemble.
ORDRE: Tuple[str, ...] = (
    "courses", "chevaux", "participations", "performances_historiques", "performances_historiques_quarantaine",
    "cotes_instantanees", "prediction_runs", "prediction_chevaux",
)
TABLES: Dict[str, Table] = {nom: Base.metadata.tables[f"{SCHEMA_COURSES}.{nom}"] for nom in ORDRE}
RUNS = "prediction_runs"
CHEVAUX = "prediction_chevaux"
# Tables copiées une à une, avant les pronostics (copiés ensemble).
TABLES_SIMPLES: Tuple[str, ...] = tuple(n for n in ORDRE if n not in (RUNS, CHEVAUX))

TABLE_JOURNAL = "journal_import"
JOURNAL = f"{SCHEMA_JOURNAL_MIGRATION}.{TABLE_JOURNAL}"
A_COPIER = "a_copier"
EN_COURS = "en_cours"
TERMINE = "termine"
# Verrou consultatif de session : deux copies ne tournent jamais ensemble.
VERROU = 7_202_003

UTILISATEURS_SERVICE: Tuple[str, ...] = tuple(u for cle, (u, _r) in UTILISATEURS.items() if cle != "MIGRATION")

# Hook de test : appelé après chaque lot validé, avec (table, dernier id).
ApresLot = Callable[[str, int], None]


class Refus(RuntimeError):
    """Refus : code 2 avant toute écriture de la passe, 1 après."""


class ErreurOutil(RuntimeError):
    """Erreur levée par l'outil lui-même : son message ne cite jamais une
    valeur de ligne, il est donc journalisé tel quel."""


@dataclass
class Controle:
    nom: str
    ok: bool
    detail: str = ""

    def ligne(self) -> str:
        return f"{'OK   ' if self.ok else 'ECHEC'} {self.nom}" + (f" : {self.detail}" if self.detail else "")


# -- source

def message_wal(source: Path, wal: Path, taille: int) -> str:
    return (
        f"Source refusée : {wal.name} n'est pas vide ({taille} octets), la base n'est pas consolidée. "
        f"En faire une copie consolidée, par exemple : sqlite3 {source} \".backup copie.db\" "
        "(ou l'API backup de Python), puis passer la copie à --source"
    )


def verifier_wal(source: Path) -> None:
    """`-wal` non vide (mode WAL) ou `-journal` non vide (journal de retour
    arrière « chaud » : transaction inachevée) : la base n'est pas
    consolidée, et `immutable=1` les ignorerait."""
    for suffixe in ("-wal", "-journal"):
        compagnon = source.with_name(source.name + suffixe)
        if compagnon.exists() and compagnon.stat().st_size > 0:
            raise Refus(message_wal(source, compagnon, compagnon.stat().st_size))


def empreinte_fichier(chemin: Path) -> str:
    """`sha256:<hex>:<taille>` du fichier (lecture seule, par blocs)."""
    hachage = hashlib.sha256()
    taille = 0
    with open(chemin, "rb") as fichier:
        for bloc in iter(lambda: fichier.read(8 * 1024 * 1024), b""):
            hachage.update(bloc)
            taille += len(bloc)
    return f"sha256:{hachage.hexdigest()}:{taille}"


def moteur_source(chemin: Path) -> Engine:
    """SQLite en lecture seule : `mode=ro` (aucune écriture possible) et
    `immutable=1` (ni verrou, ni fichier -shm/-wal créé à côté). La base est
    une copie consolidée : son empreinte, recalculée en fin de passe, prouve
    qu'elle n'a pas changé."""
    uri = chemin.resolve().as_uri() + "?mode=ro&immutable=1"
    return creer_moteur(
        "sqlite://", wal=False, poolclass=NullPool,
        creator=lambda: sqlite3.connect(uri, uri=True, check_same_thread=False),
    )


def verifier_source(cs: Connection) -> str:
    """Révision connue (0001 à head) et colonnes égales à celles des modèles ;
    renvoie la révision."""
    inspecteur = inspect(cs)
    if not inspecteur.has_table(migration.TABLE_VERSION):
        raise Refus("Source refusée : pas de table alembic_version (base d'avant Alembic : la faire migrer "
                    "par le démarrage de l'api, puis en refaire une copie)")
    revisions = [r[0] for r in cs.execute(text(f"SELECT version_num FROM {migration.TABLE_VERSION}"))]
    if len(revisions) != 1:
        raise Refus(f"Source refusée : {len(revisions)} révisions estampillées, une attendue")
    revision = revisions[0]
    if not migration.revision_connue(revision):
        raise Refus(f"Source refusée : révision {revision} inconnue du code (code à {migration.revision_head()})")
    problemes = []
    for nom, table in TABLES.items():
        if not inspecteur.has_table(nom):
            problemes.append(f"table {nom} absente")
            continue
        colonnes = {c["name"] for c in inspecteur.get_columns(nom)}
        attendues = {c.name for c in table.columns}
        for colonne in sorted(attendues - colonnes):
            problemes.append(f"{nom}.{colonne} absente de la source")
        for colonne in sorted(colonnes - attendues):
            problemes.append(f"{nom}.{colonne} en trop dans la source")
    if problemes:
        raise Refus("Source refusée, schéma différent des modèles : " + "; ".join(problemes))
    return revision


def verifier_valeurs(cs: Connection, cible: Connection, tables: Iterable[str]) -> None:
    """Refus avant copie d'une valeur que PostgreSQL rejetterait : texte plus
    long que la colonne cible (`varchar(n)`, non contrôlé par SQLite) ou
    contenant un caractère NUL. Nomme table, colonne et nombre de lignes,
    jamais les valeurs."""
    longueurs = {
        (r[0], r[1]): r[2] for r in cible.execute(text(
            "SELECT table_name, column_name, character_maximum_length FROM information_schema.columns "
            "WHERE table_schema = :s AND character_maximum_length IS NOT NULL"), {"s": SCHEMA_COURSES})
    }
    problemes = []
    for nom in tables:
        table = TABLES[nom]
        colonnes = [c for c in table.columns if isinstance(c.type, String)]
        if not colonnes:
            continue
        mesures = []
        for c in colonnes:
            limite = longueurs.get((nom, c.name))
            mesures.append(func.sum(func.length(c) > limite, type_=Integer) if limite else text("0"))
            # Sur le BLOB : les fonctions de chaîne de SQLite peuvent s'arrêter
            # au premier NUL (length() le fait) ; instr() sur les octets, jamais.
            mesures.append(func.sum(func.instr(cast(c, LargeBinary), literal_column("X'00'")) > 0, type_=Integer))
        ligne = cs.execute(select(*mesures).select_from(table)).one()
        for i, c in enumerate(colonnes):
            trop_longues, nul = ligne[2 * i] or 0, ligne[2 * i + 1] or 0
            if trop_longues:
                problemes.append(f"{nom}.{c.name} : {trop_longues} ligne(s) plus longues que "
                                 f"varchar({longueurs[(nom, c.name)]}) dans la cible")
            if nul:
                problemes.append(f"{nom}.{c.name} : {nul} ligne(s) avec un caractère NUL")
    if problemes:
        raise Refus("Source refusée, valeurs que PostgreSQL rejetterait (révision Alembic à prévoir) : "
                    + "; ".join(problemes))


def verifier_orphelins(cs: Connection) -> None:
    """Refus avant copie d'une ligne dont le parent manque (PostgreSQL la
    rejetterait au milieu de la copie) : `PRAGMA foreign_key_check`, en
    lecture seule, une passe par table copiée. Nomme table, table parente
    et nombre de lignes, jamais les valeurs."""
    problemes = []
    for nom in ORDRE:
        orphelins: Dict[str, int] = {}
        for ligne in cs.exec_driver_sql(f'PRAGMA foreign_key_check("{nom}")'):
            orphelins[ligne[2]] = orphelins.get(ligne[2], 0) + 1
        for parent, nombre in sorted(orphelins.items()):
            problemes.append(f"{nom} -> {parent} : {nombre} ligne(s) sans parent")
    if problemes:
        raise Refus("Source refusée, clés étrangères orphelines (PostgreSQL les rejetterait) : "
                    + "; ".join(problemes))


# -- cible

def verifier_pilote(url: str) -> None:
    """Pilote psycopg 3 exigé (`COPY` et diagnostics de psycopg). L'URL n'est
    jamais citée."""
    try:
        pilote = make_url(url).drivername
    except Exception:  # noqa: BLE001 — le message citerait l'URL
        raise Refus(f"{VARIABLE_URL_MIGRATION} illisible : URL {PILOTE}://… exigée") from None
    if pilote != PILOTE:
        raise Refus(f"{VARIABLE_URL_MIGRATION} : pilote {pilote} refusé, URL {PILOTE}://… exigée (psycopg 3)")


def _conninfo_sans_secret(url: str) -> str:
    u = make_url(url)
    return f"{u.username}@{u.host}:{u.port or 5432}/{u.database}"


def ouvrir_cible(url: str) -> Tuple[Engine, Connection]:
    """Connexion unique de toute la passe, sous `role_proprietaire`, avec le
    verrou consultatif. Refus : URL non PostgreSQL, super-utilisateur ou
    BYPASSRLS, rôle non endossable, autre copie en cours."""
    if make_url(url).get_backend_name() != "postgresql":
        raise Refus(f"{VARIABLE_URL_MIGRATION} doit désigner une base PostgreSQL")
    engine = creer_moteur(url, poolclass=NullPool)
    connexion = engine.connect()
    try:
        brute = connexion.connection.driver_connection
        with brute.cursor() as curseur:
            curseur.execute("SELECT r.rolname, r.rolsuper, r.rolbypassrls FROM pg_roles r "
                            "WHERE r.rolname = session_user")
            nom, super_utilisateur, bypassrls = curseur.fetchone()
        brute.rollback()
        if super_utilisateur:
            raise Refus(f"Compte refusé : {nom} est super-utilisateur ; copier en {UTILISATEUR_MIGRATION}")
        if bypassrls:
            raise Refus(f"Compte refusé : {nom} a l'attribut BYPASSRLS ; copier en {UTILISATEUR_MIGRATION}")
        try:
            endosser_proprietaire(brute)
        except MigrationRefusee as erreur:
            raise Refus(str(erreur)) from None
        with brute.cursor() as curseur:
            curseur.execute("SELECT pg_try_advisory_lock(%s)", (VERROU,))
            libre = curseur.fetchone()[0]
        brute.commit()
        if not libre:
            raise Refus("Une autre copie tourne déjà sur cette base (verrou consultatif pris)")
    except BaseException:
        connexion.close()
        engine.dispose()
        raise
    return engine, connexion


def verifier_cible(cible: Connection) -> None:
    """Base à `head` et aucun autre écrivain connecté : ni utilisateur de
    service, ni autre session de `migration_user` (l'api migre avec lui à
    son démarrage)."""
    with cible.begin():
        present = cible.execute(text("SELECT to_regclass('public.alembic_version') IS NOT NULL")).scalar()
        revisions = (
            [r[0] for r in cible.execute(text("SELECT version_num FROM public.alembic_version"))] if present else []
        )
        actifs = cible.execute(text(
            "SELECT DISTINCT usename FROM pg_stat_activity WHERE datname = current_database() "
            "AND usename = ANY(:u) AND pid <> pg_backend_pid() ORDER BY 1"),
            {"u": [*UTILISATEURS_SERVICE, UTILISATEUR_MIGRATION]}).scalars().all()
    head = migration.revision_head()
    if revisions != [head]:
        raise Refus(f"Cible refusée : révision {revisions or 'aucune'}, {head} exigée (migrer la cible d'abord)")
    if actifs:
        raise Refus(f"Cible refusée : autre(s) session(s) ouverte(s) par {', '.join(actifs)} ; arrêter les "
                    "services, api comprise (un seul écrivain pendant la copie)")


def compter_cible(cible: Connection) -> Dict[str, int]:
    with cible.begin():
        return {nom: cible.execute(select(func.count()).select_from(TABLES[nom])).scalar() for nom in ORDRE}


# -- journal

@dataclass
class EtatTable:
    nom: str
    dernier_id: Optional[int]
    lignes: int
    statut: str
    empreinte: str


def lire_journal(cible: Connection) -> Optional[Dict[str, EtatTable]]:
    with cible.begin():
        if not cible.execute(text("SELECT to_regclass(:j) IS NOT NULL"), {"j": JOURNAL}).scalar():
            return None
        return {
            r[0]: EtatTable(*r) for r in cible.execute(text(
                f"SELECT nom_table, dernier_id, lignes_copiees, statut, empreinte_source FROM {JOURNAL}"))
        }


def creer_journal(cible: Connection, empreinte: str) -> Dict[str, EtatTable]:
    """Schéma et table du journal, une ligne par table, en une transaction
    (sous `role_proprietaire`)."""
    with cible.begin():
        cible.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA_JOURNAL_MIGRATION}"))
        cible.execute(text(f"""
            CREATE TABLE {JOURNAL} (
                nom_table text PRIMARY KEY,
                ordre integer NOT NULL,
                dernier_id bigint,
                lignes_copiees bigint NOT NULL DEFAULT 0,
                statut text NOT NULL DEFAULT '{A_COPIER}'
                    CHECK (statut IN ('{A_COPIER}', '{EN_COURS}', '{TERMINE}')),
                empreinte_source text NOT NULL,
                cree_le timestamptz NOT NULL DEFAULT now(),
                maj_le timestamptz NOT NULL DEFAULT now(),
                termine_le timestamptz
            )"""))
        for ordre, nom in enumerate(ORDRE, start=1):
            cible.execute(text(f"INSERT INTO {JOURNAL} (nom_table, ordre, empreinte_source) VALUES (:t, :o, :e)"),
                          {"t": nom, "o": ordre, "e": empreinte})
    logger.info("Journal %s créé", JOURNAL)
    return {nom: EtatTable(nom, None, 0, A_COPIER, empreinte) for nom in ORDRE}


def _avancer(cible: Connection, nom: str, dernier_id: Optional[int], lignes: int) -> None:
    cible.execute(text(
        f"UPDATE {JOURNAL} SET dernier_id = GREATEST(dernier_id, CAST(:d AS bigint)), "
        f"lignes_copiees = lignes_copiees + :n, statut = '{EN_COURS}', maj_le = now() WHERE nom_table = :t"),
        {"d": dernier_id, "n": lignes, "t": nom})


def _terminer(cible: Connection, noms: Sequence[str]) -> None:
    with cible.begin():
        cible.execute(text(
            f"UPDATE {JOURNAL} SET statut = '{TERMINE}', maj_le = now(), termine_le = now() "
            "WHERE nom_table = ANY(:t)"), {"t": list(noms)})


# -- normalisation (copie et empreinte)

def convertir(colonne, valeur):
    """Valeur Python lue par le modèle -> valeur écrite : un entier stocké en
    REAL par SQLite redevient int, un entier d'une colonne Float devient float."""
    if valeur is None:
        return None
    type_ = colonne.type
    if isinstance(type_, Boolean):
        return bool(valeur)
    if isinstance(type_, Integer) and isinstance(valeur, float) and valeur.is_integer():
        return int(valeur)
    if isinstance(type_, Float) and isinstance(valeur, int) and not isinstance(valeur, bool):
        return float(valeur)
    return valeur


def jeton(valeur):
    """Forme canonique d'une valeur pour l'empreinte, identique des deux côtés."""
    if valeur is None or isinstance(valeur, (bool, int)):
        return valeur
    if isinstance(valeur, float):
        return repr(valeur)
    if isinstance(valeur, datetime):
        if valeur.tzinfo is None:
            valeur = valeur.replace(tzinfo=timezone.utc)
        return valeur.astimezone(timezone.utc).isoformat()
    if isinstance(valeur, date):
        return valeur.isoformat()
    return str(valeur)


def ligne_canonique(table: Table, ligne) -> bytes:
    return json.dumps([jeton(convertir(c, v)) for c, v in zip(table.columns, ligne)],
                      ensure_ascii=False, separators=(",", ":")).encode("utf-8")


# -- copie

def _copier_lignes(cible: Connection, table: Table, lignes: Sequence) -> None:
    """COPY dans une table temporaire (`ON COMMIT DELETE ROWS`), puis INSERT
    … SELECT dans la vraie table : PostgreSQL refuse COPY FROM sur une table
    sous RLS (« COPY FROM not supported with row-level security »), et l'INSERT
    passe par les politiques, les clés étrangères et le scellement comme toute
    écriture. Même transaction que l'appelant."""
    if not lignes:
        return
    colonnes = list(table.columns)
    liste = sql.SQL(", ").join(sql.Identifier(c.name) for c in colonnes)
    cible_sql = sql.SQL("{}.{}").format(sql.Identifier(SCHEMA_COURSES), sql.Identifier(table.name))
    tampon = sql.Identifier(f"tampon_{table.name}")
    with cible.connection.driver_connection.cursor() as curseur:
        curseur.execute(sql.SQL(
            "CREATE TEMPORARY TABLE IF NOT EXISTS {} (LIKE {} INCLUDING DEFAULTS) ON COMMIT DELETE ROWS"
        ).format(tampon, cible_sql))
        with curseur.copy(sql.SQL("COPY pg_temp.{} ({}) FROM STDIN").format(tampon, liste)) as copie:
            for ligne in lignes:
                copie.write_row([convertir(c, v) for c, v in zip(colonnes, ligne)])
        curseur.execute(sql.SQL("INSERT INTO {} ({}) SELECT {} FROM pg_temp.{} ORDER BY id").format(
            cible_sql, liste, liste, tampon))
        if curseur.rowcount != len(lignes):
            raise ErreurOutil(f"{table.name} : {curseur.rowcount} lignes insérées sur {len(lignes)}")


def _lot(cs: Connection, table: Table, apres: Optional[int], taille: int):
    requete = select(table).order_by(table.c.id).limit(taille)
    if apres is not None:
        requete = requete.where(table.c.id > apres)
    return cs.execute(requete).all()


def copier_table(cs: Connection, cible: Connection, etat: EtatTable, taille: int,
                 apres_lot: Optional[ApresLot]) -> None:
    table = TABLES[etat.nom]
    if etat.statut == TERMINE:
        logger.info("%s : déjà copiée (%d lignes), ignorée", etat.nom, etat.lignes)
        return
    dernier = etat.dernier_id
    if dernier is not None:
        logger.info("%s : reprise après l'id %d (%d lignes déjà copiées)", etat.nom, dernier, etat.lignes)
    while True:
        debut = time.monotonic()
        lignes = _lot(cs, table, dernier, taille)
        if not lignes:
            break
        premier, dernier = lignes[0].id, lignes[-1].id
        with cible.begin():
            _copier_lignes(cible, table, lignes)
            _avancer(cible, etat.nom, dernier, len(lignes))
        logger.info("%s : ids %d..%d, %d lignes, %.2f s", etat.nom, premier, dernier, len(lignes),
                    time.monotonic() - debut)
        if apres_lot:
            apres_lot(etat.nom, dernier)
        if len(lignes) < taille:
            break
    _terminer(cible, [etat.nom])
    logger.info("%s : copie terminée", etat.nom)


def copier_pronostics(cs: Connection, cible: Connection, runs: EtatTable, chevaux: EtatTable, taille: int,
                      apres_lot: Optional[ApresLot]) -> None:
    """Runs par plage d'id ; chaque lot écrit ses runs et toutes leurs lignes
    de chevaux dans la même transaction (scellement 0003)."""
    if runs.statut == TERMINE and chevaux.statut == TERMINE:
        logger.info("%s et %s : déjà copiées, ignorées", RUNS, CHEVAUX)
        return
    t_runs, t_chevaux = TABLES[RUNS], TABLES[CHEVAUX]
    dernier = runs.dernier_id
    if dernier is not None:
        logger.info("%s : reprise après le run %d", RUNS, dernier)
    while True:
        debut = time.monotonic()
        lot_runs = _lot(cs, t_runs, dernier, taille)
        if not lot_runs:
            break
        bas, haut = lot_runs[0].id, lot_runs[-1].id
        requete = select(t_chevaux).where(t_chevaux.c.run_id <= haut).order_by(t_chevaux.c.id)
        if dernier is not None:
            requete = requete.where(t_chevaux.c.run_id > dernier)
        lot_chevaux = cs.execute(requete).all()
        with cible.begin():
            _copier_lignes(cible, t_runs, lot_runs)
            _copier_lignes(cible, t_chevaux, lot_chevaux)
            _avancer(cible, RUNS, haut, len(lot_runs))
            _avancer(cible, CHEVAUX, max((c.id for c in lot_chevaux), default=None), len(lot_chevaux))
        dernier = haut
        logger.info("%s : runs %d..%d, %d runs et %d lignes de chevaux, %.2f s", RUNS, bas, haut,
                    len(lot_runs), len(lot_chevaux), time.monotonic() - debut)
        if apres_lot:
            apres_lot(RUNS, haut)
        if len(lot_runs) < taille:
            break
    _terminer(cible, [RUNS, CHEVAUX])
    logger.info("%s et %s : copie terminée", RUNS, CHEVAUX)


# -- séquences

def _sequence(cible: Connection, nom: str) -> str:
    return cible.execute(text("SELECT pg_get_serial_sequence(:t, 'id')"),
                         {"t": f"{SCHEMA_COURSES}.{nom}"}).scalar()


def etat_sequences(cible: Connection) -> Dict[str, Tuple[str, int, bool, Optional[int]]]:
    """Par table : (séquence, last_value, is_called, max(id))."""
    etats = {}
    with cible.begin():
        for nom in ORDRE:
            sequence = _sequence(cible, nom)
            dernier, appelee = cible.execute(text(f"SELECT last_value, is_called FROM {sequence}")).one()
            maximum = cible.execute(select(func.max(TABLES[nom].c.id))).scalar()
            etats[nom] = (sequence, dernier, appelee, maximum)
    return etats


def sequence_prete(dernier: int, appelee: bool, maximum: Optional[int]) -> bool:
    """Vrai si la prochaine valeur dépasse max(id)."""
    if maximum is None:
        return True
    return dernier > maximum or (appelee and dernier >= maximum)


def recaler_sequences(cible: Connection) -> None:
    """`max(id)` pour chaque table (is_called faux si elle est vide) ; une
    séquence déjà prête n'est pas réécrite."""
    for nom, (sequence, dernier, appelee, maximum) in etat_sequences(cible).items():
        if maximum is None:
            if dernier == 1 and not appelee:
                continue
            valeur, appelee_voulue = 1, False
        elif sequence_prete(dernier, appelee, maximum) and dernier == maximum:
            continue
        else:
            valeur, appelee_voulue = maximum, True
        with cible.begin():
            cible.execute(text("SELECT setval(CAST(:s AS regclass), :v, :c)"),
                          {"s": sequence, "v": valeur, "c": appelee_voulue})
        logger.info("Séquence %s remise à %d (is_called=%s)", sequence, valeur, appelee_voulue)


# -- contrôles

def _flux(connexion: Connection, requete):
    return connexion.execution_options(stream_results=True, yield_per=5_000).execute(requete)


def _comparer_lignes(cs: Connection, cible: Connection, table: Table) -> Controle:
    """SHA-256 de toutes les lignes dans l'ordre des id, des deux côtés ; en
    cas d'écart, le premier id qui diffère (jamais le contenu)."""
    requete = select(table).order_by(table.c.id)
    source, cible_h = hashlib.sha256(), hashlib.sha256()
    premier_ecart = None
    with cible.begin():
        lignes_cible = iter(_flux(cible, requete))
        for ls, lc in itertools.zip_longest(iter(_flux(cs, requete)), lignes_cible):
            bs = ligne_canonique(table, ls) if ls is not None else b""
            bc = ligne_canonique(table, lc) if lc is not None else b""
            source.update(bs + b"\n")
            cible_h.update(bc + b"\n")
            if premier_ecart is None and bs != bc:
                premier_ecart = (ls or lc).id
    a, b = source.hexdigest(), cible_h.hexdigest()
    if a == b:
        return Controle(f"{table.name}.empreinte", True, a[:16])
    return Controle(f"{table.name}.empreinte", False, f"source {a[:16]} / cible {b[:16]}, premier écart à l'id {premier_ecart}")


def _egal(nom: str, source, cible, detail: Optional[str] = None) -> Controle:
    if source == cible:
        return Controle(nom, True, detail if detail is not None else str(source))
    return Controle(nom, False, detail if detail is not None else f"source {source} / cible {cible}")


def _des_deux_cotes(cs: Connection, cible: Connection, fonction):
    with cible.begin():
        return fonction(cs), fonction(cible)


def _ecarts(a: dict, b: dict) -> str:
    differents = sum(1 for k in set(a) | set(b) if a.get(k) != b.get(k))
    return f"{differents} groupe(s) différent(s) sur {len(set(a) | set(b))}"


def _cle_tri(cle: tuple) -> tuple:
    """Tri des groupes indépendant du SQL et de la collation : None d'abord,
    puis nombres, puis textes (comparés en Python)."""
    return tuple((v is not None, isinstance(v, str), v if isinstance(v, (int, float)) else 0, str(v)) for v in cle)


def _trie(groupes: dict) -> list:
    return sorted(groupes.items(), key=lambda kv: _cle_tri(kv[0]))


def controles_donnees(cs: Connection, cible: Connection) -> List[Controle]:
    resultats = []
    for nom in ORDRE:
        table = TABLES[nom]
        (ns, ss), (nc, sc) = _des_deux_cotes(
            cs, cible, lambda c: tuple(c.execute(select(func.count(), func.sum(table.c.id)).select_from(table)).one()))
        resultats.append(_egal(f"{nom}.lignes", ns, nc))
        resultats.append(_egal(f"{nom}.somme_id", ss, sc))
        resultats.append(_comparer_lignes(cs, cible, table))
    resultats.extend(agregats(cs, cible))
    return resultats


def _groupes(connexion: Connection, *colonnes, table: Table) -> Dict[tuple, int]:
    """{clé normalisée: nombre} : comparé comme dictionnaire, sans dépendre
    de l'ordre ni de la collation de chaque base."""
    requete = select(*colonnes, func.count()).select_from(table).group_by(*colonnes)
    groupes: Dict[tuple, int] = {}
    for r in connexion.execute(requete):
        cle = tuple(jeton(v) for v in r[:-1])
        groupes[cle] = groupes.get(cle, 0) + r[-1]
    return groupes


def _probabilites(connexion: Connection) -> Dict[str, float]:
    runs, chevaux = TABLES[RUNS], TABLES[CHEVAUX]
    valeurs: Dict[str, list] = {}
    requete = select(runs.c.variante, chevaux.c.probabilite).select_from(
        chevaux.join(runs, chevaux.c.run_id == runs.c.id))
    for variante, probabilite in _flux(connexion, requete):
        valeurs.setdefault(variante, []).append(probabilite)
    # fsum : somme exacte, indépendante de l'ordre de lecture des deux bases.
    return {v: round(math.fsum(p), 6) for v, p in sorted(valeurs.items())}


def mesures_agregats() -> Dict[str, Callable[[Connection], object]]:
    """Agrégats métier, par nom de contrôle : chacun se calcule sur une seule
    base. Partagés avec la sauvegarde (7.2-B2a), qui garde leur empreinte
    dans le manifeste, et la restauration, qui la recalcule."""
    courses, participations = TABLES["courses"], TABLES["participations"]
    performances, cotes = TABLES["performances_historiques"], TABLES["cotes_instantanees"]
    runs, chevaux = TABLES[RUNS], TABLES[CHEVAUX]
    return {
        "agregat.courses_par_date": lambda c: _groupes(c, courses.c.date, table=courses),
        "agregat.participations_rang_et_cote_direct": lambda c: tuple(c.execute(select(
            func.sum(participations.c.rang_arrivee), func.count(participations.c.cote_direct))).one()),
        "agregat.performances_somme_rang": lambda c: c.execute(select(func.sum(performances.c.rang))).scalar(),
        "agregat.runs_par_variante_statut": lambda c: _groupes(c, runs.c.variante, runs.c.statut, table=runs),
        "agregat.chevaux_par_run": lambda c: _groupes(c, chevaux.c.run_id, table=chevaux),
        "agregat.somme_probabilite_par_variante": _probabilites,
        "agregat.instantanes_par_cible": lambda c: _groupes(c, cotes.c.cible_minutes, table=cotes),
    }


def _canonique(valeur):
    """Forme JSON stable d'une mesure : dictionnaire en liste triée de
    paires, tuples en listes, valeurs par `jeton`."""
    if isinstance(valeur, dict):
        paires = [[_canonique(k), _canonique(v)] for k, v in valeur.items()]
        return sorted(paires, key=lambda p: json.dumps(p, sort_keys=True, ensure_ascii=False))
    if isinstance(valeur, (tuple, list)):
        return [_canonique(v) for v in valeur]
    return jeton(valeur)


def empreinte_mesure(valeur) -> str:
    """SHA-256 de la forme canonique d'une mesure d'agrégat."""
    texte = json.dumps(_canonique(valeur), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(texte.encode("utf-8")).hexdigest()


def empreintes_agregats(connexion: Connection) -> Dict[str, str]:
    """Empreinte de chaque agrégat métier d'une base (dans la transaction en
    cours de `connexion`)."""
    return {nom: empreinte_mesure(mesure(connexion)) for nom, mesure in mesures_agregats().items()}


def agregats(cs: Connection, cible: Connection) -> List[Controle]:
    mesures = mesures_agregats()
    resultats = []

    a, b = _des_deux_cotes(cs, cible, mesures["agregat.courses_par_date"])
    resultats.append(_egal("agregat.courses_par_date", a, b,
                           f"{len(a)} dates" if a == b else _ecarts(a, b)))

    a, b = _des_deux_cotes(cs, cible, mesures["agregat.participations_rang_et_cote_direct"])
    resultats.append(_egal("agregat.participations_rang_et_cote_direct", a, b,
                           f"somme(rang_arrivee) {a[0]}, cote_direct non nulle {a[1]}" if a == b
                           else f"source {a} / cible {b}"))

    a, b = _des_deux_cotes(cs, cible, mesures["agregat.performances_somme_rang"])
    resultats.append(_egal("agregat.performances_somme_rang", a, b))

    a, b = _des_deux_cotes(cs, cible, mesures["agregat.runs_par_variante_statut"])
    resultats.append(_egal("agregat.runs_par_variante_statut", a, b,
                           ", ".join(f"{'/'.join(map(str, k))} {n}" for k, n in _trie(a)) if a == b
                           else _ecarts(a, b)))

    a, b = _des_deux_cotes(cs, cible, mesures["agregat.chevaux_par_run"])
    resultats.append(_egal("agregat.chevaux_par_run", a, b, f"{len(a)} runs" if a == b else _ecarts(a, b)))

    a, b = _des_deux_cotes(cs, cible, mesures["agregat.somme_probabilite_par_variante"])
    resultats.append(_egal("agregat.somme_probabilite_par_variante", a, b,
                           ", ".join(f"{k} {v:.6f}" for k, v in a.items()) if a == b
                           else f"source {a} / cible {b}"))

    a, b = _des_deux_cotes(cs, cible, mesures["agregat.instantanes_par_cible"])
    resultats.append(_egal("agregat.instantanes_par_cible", a, b,
                           ", ".join(f"{k[0]} min {n}" for k, n in _trie(a)) if a == b else _ecarts(a, b)))
    return resultats


def controles_structure(cible: Connection) -> List[Controle]:
    """Chaque index, contrainte unique, contrainte CHECK et clé étrangère des
    modèles présent dans PostgreSQL, clés étrangères validées, séquences au
    moins à max(id)."""
    resultats = []
    with cible.begin():
        inspecteur = inspect(cible)
        for nom in ORDRE:
            table = TABLES[nom]
            manquants = []
            index = {i["name"]: i for i in inspecteur.get_indexes(nom, schema=SCHEMA_COURSES)}
            uniques = inspecteur.get_unique_constraints(nom, schema=SCHEMA_COURSES)
            ensembles_uniques = [set(u["column_names"]) for u in uniques] + [
                set(i["column_names"]) for i in index.values() if i["unique"]]
            for attendu in table.indexes:
                trouve = index.get(attendu.name)
                colonnes = [c.name for c in attendu.columns]
                if trouve is None or trouve["column_names"] != colonnes or bool(trouve["unique"]) != bool(attendu.unique):
                    manquants.append(f"index {attendu.name}")
                elif attendu.dialect_options["postgresql"].get("where") is not None and not trouve.get(
                        "dialect_options", {}).get("postgresql_where"):
                    manquants.append(f"index partiel {attendu.name} (sans WHERE)")
            for contrainte in table.constraints:
                if isinstance(contrainte, UniqueConstraint):
                    colonnes = {c.name for c in contrainte.columns}
                    if colonnes not in ensembles_uniques:
                        manquants.append(f"unique {contrainte.name or sorted(colonnes)}")
            nb_uniques = sum(isinstance(c, UniqueConstraint) for c in table.constraints)
            nb_checks = sum(isinstance(c, CheckConstraint) and bool(c.name) for c in table.constraints)
            checks = {c["name"] for c in inspecteur.get_check_constraints(nom, schema=SCHEMA_COURSES)}
            for contrainte in table.constraints:
                if isinstance(contrainte, CheckConstraint) and contrainte.name and contrainte.name not in checks:
                    manquants.append(f"check {contrainte.name}")
            fks = {
                (tuple(f["constrained_columns"]), f["referred_schema"], f["referred_table"],
                 tuple(f["referred_columns"]))
                for f in inspecteur.get_foreign_keys(nom, schema=SCHEMA_COURSES)
            }
            for fk in table.foreign_key_constraints:
                cle = (tuple(c.name for c in fk.columns), fk.referred_table.schema, fk.referred_table.name,
                       tuple(e.column.name for e in fk.elements))
                if cle not in fks:
                    manquants.append(f"clé étrangère {cle[0]} -> {cle[2]}")
            resultats.append(Controle(f"{nom}.structure", not manquants,
                                      "manque " + ", ".join(manquants) if manquants else
                                      f"{len(table.indexes)} index, {nb_uniques} unique(s), {nb_checks} check(s), "
                                      f"{len(table.foreign_key_constraints)} clé(s) étrangère(s)"))
        non_validees = cible.execute(text(
            "SELECT conrelid::regclass::text || '.' || conname FROM pg_constraint "
            "WHERE contype IN ('f', 'c') AND NOT convalidated AND connamespace = CAST(:s AS regnamespace) "
            "ORDER BY 1"), {"s": SCHEMA_COURSES}).scalars().all()
    resultats.append(Controle("structure.contraintes_validees", not non_validees,
                              ", ".join(non_validees) if non_validees else "toutes validées"))
    for nom, (sequence, dernier, appelee, maximum) in etat_sequences(cible).items():
        resultats.append(Controle(f"{nom}.sequence", sequence_prete(dernier, appelee, maximum),
                                  f"last_value {dernier}, is_called {appelee}, max(id) {maximum}"))
    return resultats


def controle_journal(journal: Optional[Dict[str, EtatTable]]) -> Controle:
    if journal is None:
        return Controle("journal", False, f"{JOURNAL} absent (copie jamais lancée)")
    incomplets = [n for n in ORDRE if n not in journal or journal[n].statut != TERMINE]
    return Controle("journal", not incomplets,
                    "toutes les tables terminées" if not incomplets else "non terminées : " + ", ".join(incomplets))


# -- ensemble

def _message_sans_secret(erreur: BaseException) -> str:
    """Jamais str() d'une exception du pilote : elle peut citer une valeur
    de ligne ; les valeurs entre guillemets du message sont masquées. Les
    exceptions de l'outil (`Refus`, `ErreurOutil`) gardent leur message ;
    toute autre exception est réduite à son type."""
    if isinstance(erreur, (Refus, ErreurOutil)):
        return str(erreur)
    if isinstance(erreur, psycopg.Error) or isinstance(getattr(erreur, "orig", None), psycopg.Error):
        origine = erreur if isinstance(erreur, psycopg.Error) else erreur.orig
        diagnostic = getattr(origine, "diag", None)
        primaire = diagnostic.message_primary if diagnostic is not None else None
        if primaire and origine.sqlstate:
            morceaux = [f"SQLSTATE {origine.sqlstate}", re.sub(r'"[^"]*"', '"…"', primaire)]
            for libelle, valeur in (("table", diagnostic.table_name), ("colonne", diagnostic.column_name),
                                    ("contrainte", diagnostic.constraint_name)):
                if valeur:
                    morceaux.append(f"{libelle} {valeur}")
            return " ; ".join(morceaux)
        return "connexion ou requête impossible (vérifier le serveur et " + VARIABLE_URL_MIGRATION + ")"
    if isinstance(erreur, OSError):
        return f"erreur système (errno {erreur.errno})"
    return type(erreur).__name__


def migrer(source: Path, url: str, taille_lot: int = TAILLE_LOT_DEFAUT, verifier_seulement: bool = False,
           apres_lot: Optional[ApresLot] = None) -> int:
    """Une passe complète ; renvoie le code de sortie. `apres_lot` : hook de
    test, appelé après chaque lot validé."""
    debut = time.monotonic()
    ecriture_commencee = False
    moteur_s = moteur_c = None
    cs = cible = None
    try:
        verifier_pilote(url)
        # 1. Source : rien n'est lu si elle n'est pas consolidée.
        source = Path(source)
        if not source.is_file():
            raise Refus(f"Source introuvable : {source}")
        verifier_wal(source)
        empreinte = empreinte_fichier(source)
        logger.info("Source %s : %s", source.name, empreinte)
        moteur_s = moteur_source(source)
        cs = moteur_s.connect()
        revision_source = verifier_source(cs)
        logger.info("Source à la révision %s, colonnes conformes aux modèles", revision_source)

        # 2. Cible : compte, rôle, verrou, révision, aucun écrivain.
        moteur_c, cible = ouvrir_cible(url)
        logger.info("Cible %s, sous role_proprietaire", _conninfo_sans_secret(url))
        verifier_cible(cible)
        journal = lire_journal(cible)
        comptes = compter_cible(cible)
        if journal is None:
            non_vides = [f"{n} ({c})" for n, c in comptes.items() if c]
            if non_vides:
                raise Refus("Cible refusée : tables non vides sans journal de copie : " + ", ".join(non_vides))
        else:
            manquantes = [n for n in ORDRE if n not in journal]
            if manquantes and not verifier_seulement:
                raise Refus(f"Cible refusée : journal {JOURNAL} incomplet, aucune ligne pour "
                            + ", ".join(manquantes) + " (modifié hors de l'outil ?) ; repartir d'une base neuve")
            autres = sorted({e.empreinte for e in journal.values()} - {empreinte})
            if autres:
                raise Refus("Cible refusée : le journal vient d'une autre source (empreinte "
                            f"{autres[0][:23]}…, source {empreinte[:23]}…)")
            if not verifier_seulement:
                ecarts = [f"{n} (journal {journal[n].lignes}, table {comptes[n]})"
                          for n in ORDRE if n in journal and journal[n].lignes != comptes[n]]
                if ecarts:
                    raise Refus("Cible refusée : lignes écrites hors de l'outil : " + ", ".join(ecarts))

        # 3. Copie.
        if not verifier_seulement:
            a_copier = [n for n in ORDRE if journal is None or n not in journal or journal[n].statut != TERMINE]
            if a_copier:
                with cible.begin():
                    verifier_valeurs(cs, cible, a_copier)
                verifier_orphelins(cs)
            # Première écriture possible de la passe (journal, lots ou séquences) :
            # un refus ou une erreur ensuite rend le code 1.
            ecriture_commencee = True
            if a_copier:
                if journal is None:
                    journal = creer_journal(cible, empreinte)
                for nom in TABLES_SIMPLES:
                    copier_table(cs, cible, journal[nom], taille_lot, apres_lot)
                copier_pronostics(cs, cible, journal[RUNS], journal[CHEVAUX], taille_lot, apres_lot)
            else:
                logger.info("Toutes les tables sont déjà copiées : contrôles seulement")
            recaler_sequences(cible)
            journal = lire_journal(cible)

        # 4. Contrôles.
        logger.info("Contrôles…")
        controles = [controle_journal(journal)]
        controles.extend(controles_donnees(cs, cible))
        controles.extend(controles_structure(cible))
        controles.append(_egal("source.empreinte_inchangee", empreinte, empreinte_fichier(source),
                               "fichier source identique avant et après"))
    except Refus as erreur:
        logger.error("Refus : %s", erreur)
        return CODE_ECHEC if ecriture_commencee else CODE_REFUS
    except Exception as erreur:  # noqa: BLE001 — aucune trace : elle pourrait citer une valeur
        logger.error("Copie interrompue (%s) : %s. Relancer la même commande reprend après le dernier lot validé",
                     type(erreur).__name__, _message_sans_secret(erreur))
        return CODE_ECHEC
    finally:
        for connexion in (cs, cible):
            if connexion is not None:
                try:
                    connexion.close()
                except Exception:  # noqa: BLE001
                    pass
        for moteur in (moteur_s, moteur_c):
            if moteur is not None:
                moteur.dispose()

    echecs = [c for c in controles if not c.ok]
    print("Rapport de copie SQLite -> PostgreSQL")
    for controle in controles:
        print(controle.ligne())
    print(f"{len(controles) - len(echecs)}/{len(controles)} contrôles OK, durée {time.monotonic() - debut:.0f} s")
    sys.stdout.flush()
    return CODE_OK if not echecs else CODE_ECHEC


def _taille_lot(valeur: str) -> int:
    taille = int(valeur)
    if not 1 <= taille <= TAILLE_LOT_MAX:
        raise argparse.ArgumentTypeError(f"entre 1 et {TAILLE_LOT_MAX}")
    return taille


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Copie SQLite -> PostgreSQL, reprenable et vérifiée (story 7.2-B3)")
    parser.add_argument("--source", required=True, type=Path, help="Copie SQLite consolidée (lue seulement)")
    parser.add_argument("--taille-lot", type=_taille_lot, default=TAILLE_LOT_DEFAUT,
                        help=f"Lignes (ou runs) par transaction, {TAILLE_LOT_DEFAUT} par défaut, {TAILLE_LOT_MAX} au plus")
    parser.add_argument("--verifier", action="store_true", help="Contrôles seulement, aucune écriture")
    args = parser.parse_args(argv)
    url = os.environ.get(VARIABLE_URL_MIGRATION)
    if not url:
        logger.error("%s absente : URL de %s exigée", VARIABLE_URL_MIGRATION, UTILISATEUR_MIGRATION)
        return CODE_REFUS
    return migrer(args.source, url, args.taille_lot, args.verifier)


if __name__ == "__main__":
    sys.exit(main())
