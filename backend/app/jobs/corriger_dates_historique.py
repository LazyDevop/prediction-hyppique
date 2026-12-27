"""Correction unique des dates de l'historique (jour de course = date de Paris).

Jusqu'au correctif du 2026-12-26, `pmu_client._epoch_ms_to_date` convertissait
les époques PMU (minuit à Paris) dans le fuseau de la machine : dans un
conteneur en UTC, chaque performance passée était datée de la veille. Ce job
répare les lignes de `performances_historiques` dont le décalage est prouvé.

Usage (depuis backend/, `DATABASE_URL` de la base à corriger) :
    python -m app.jobs.corriger_dates_historique              # simulation, rien n'est écrit
    python -m app.jobs.corriger_dates_historique --appliquer

Classement de chaque ligne `r` (décisions du propriétaire, 2026-12-27) :

- **correcte** : le cheval a une participation à une course de
  `r.hippodrome` datée `r.date_course` ;
- **invérifiable** : aucune ni ce jour-là ni le lendemain ; jamais modifiée
  (la redater ou la redemander est une décision à part) ;
- **décalage prouvé** : aucune ce jour-là, et une le lendemain dans une
  course de même discipline (connue des deux côtés : une discipline absente
  ne prouve rien) et de même distance (comparée si elle est connue des deux
  côtés). Alors :
  - aucune ligne du même cheval et du même hippodrome datée du lendemain :
    `r.date_course` avance d'un jour (**à redater**) ;
  - exactement une, de même discipline et de même distance, qui n'est pas
    elle-même un décalage prouvé : `r` est un **doublon**, copié dans
    `performances_historiques_quarantaine` (motif `doublon_decale`, id de la
    ligne gardée) puis supprimé de `performances_historiques`, dans la même
    transaction ;
- **conflit** : tout autre cas (course du lendemain ou jumeau d'une autre
  discipline ou distance, discipline absente, plusieurs jumeaux, chaîne
  J/J+1/J+2 : toutes ses lignes) : compté, cité en exemple, jamais modifié.

Le rapport compte aussi les doublons dont le rang ou le nombre de partants
diffère de leur jumeau (information, sans effet sur la correction).

Simulation (par défaut) : aucune écriture ; comptes, répartition par année
et jusqu'à 5 exemples par catégorie (doublons, doublons avec écart de rang
ou de partants, à redater, conflits par motif, invérifiables), répartis sur
les années. `--appliquer` :

- SQLite : verrou d'écriture pris d'entrée, puis sauvegarde dédiée
  `<base>.avant-correction-dates-<horodatage UTC>.bak` par l'API de
  sauvegarde, à côté de la base, sans rotation ni suppression d'aucun
  fichier ; refus avant toute écriture si la place libre manque (1,2 fois la
  base et son `-wal`). Le chemin de la sauvegarde est journalisé, que la
  correction réussisse ou échoue.
- PostgreSQL : le compte de `DATABASE_URL` doit passer la garde des comptes
  de service (dès la simulation) et porter `role_ingestion` ; transaction
  SERIALIZABLE (un écrivain concurrent la fait échouer au lieu de s'y
  glisser). Aucune sauvegarde par le job : avertissement dans le journal et
  le rapport, un pg_dump doit avoir été pris avant.
- Puis tout en une transaction : chaque ligne écrite est vérifiée telle
  qu'analysée ; avant validation, nouvelle analyse (plus rien à corriger,
  correctes augmentées des lignes redatées, invérifiables et conflits
  inchangés, quarantaine augmentée du nombre de doublons, la ligne gardée de
  chaque doublon de cette correction présente dans l'historique, total
  historique + quarantaine inchangé). Sinon tout est annulé.

Une relance ne trouve plus rien à corriger (les conflits restent comptés).

En cas d'échec : rapport de l'analyse s'il a été calculé, puis « base
inchangée (transaction annulée) », avec « sauvegarde conservée : <chemin> »
si la sauvegarde avait été écrite. Le message du pilote n'est gardé que
pour une OperationalError (message principal, sans valeur de ligne) :
SQLite verrouillée → arrêter les écrivains puis relancer ; échec de
sérialisation PostgreSQL (40001) → relancer.

Codes de sortie : 0 succès (simulation, correction, ou rien à corriger) ;
1 correction refusée ou en échec, base inchangée (transaction annulée) ;
3 base pas à `head`, ou compte refusé (garde des comptes, ou compte sans
`role_ingestion`).
"""

import argparse
import logging
import os
import shutil
import sqlite3
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from sqlalchemy import Date, Float, Integer, String, bindparam, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from app.data import comptes_postgresql, migration
from app.data.base_donnees import InstantUTC, est_sqlite, maintenant_utc
from app.data.comptes_postgresql import ROLE_INGESTION
from app.data.repository import Repository

logger = logging.getLogger("corriger_dates_historique")

CODE_OK = 0
CODE_ECHEC = 1
CODE_REFUS_COMPTE = migration.CODE_BASE_NON_A_JOUR

MOTIF_DOUBLON = "doublon_decale"
NB_EXEMPLES_PAR_CATEGORIE = 5
TAILLE_LOT = 500
ETIQUETTE_SAUVEGARDE = "correction-dates"
MARGE_ESPACE_SAUVEGARDE = 1.2
# Deux distances égales à moins d'un demi-mètre près (flottants).
TOLERANCE_DISTANCE = 0.5

# Motifs de conflit.
COURSE_DIFFERENTE = "course_du_lendemain_differente"
JUMEAU_DIFFERENT = "jumeau_different"
PLUSIEURS_JUMEAUX = "plusieurs_jumeaux"
CHAINE = "chaine"


class CorrectionRefusee(RuntimeError):
    """Refus ou incohérence : rien n'est écrit (transaction annulée)."""


@dataclass(frozen=True)
class Contenu:
    """Ce qui identifie une course passée : discipline et distance ; rang et
    nombre de partants pour l'information sur les doublons."""
    discipline: Optional[str]
    distance: Optional[float]
    rang: Optional[int] = None
    nb_participants: Optional[int] = None


@dataclass(frozen=True)
class Candidat:
    """Ligne sans participation du cheval à une course de son hippodrome ce jour-là."""
    id: int
    cheval_id: int
    hippodrome: Optional[str]
    date_course: Optional[date]
    contenu: Contenu


@dataclass(frozen=True)
class Jumeau:
    id: int
    contenu: Contenu


@dataclass
class Decalage:
    id: int
    cheval_id: int
    hippodrome: Optional[str]
    date_course: date
    # Id de la ligne gardée (doublon), ou du premier jumeau (conflit).
    jumeau_id: Optional[int]
    # None pour un doublon ou une ligne à redater ; le motif d'un conflit.
    motif_conflit: Optional[str] = None
    ecart_rang_ou_partants: bool = False

    @property
    def doublon(self) -> bool:
        return self.motif_conflit is None and self.jumeau_id is not None


@dataclass
class Bilan:
    lignes: int = 0
    correctes: int = 0
    inverifiables: int = 0
    # Décalages prouvés à corriger (doublons et lignes à redater).
    decalages: List[Decalage] = field(default_factory=list)
    conflits: List[Decalage] = field(default_factory=list)
    par_annee: Dict[Optional[int], Counter] = field(default_factory=dict)
    # Les lignes invérifiables elles-mêmes, pour les exemples du rapport.
    inverifiables_lignes: List["Candidat"] = field(default_factory=list)
    applique: bool = False
    # Correction tentée puis annulée (refus ou échec) : le rapport le dit.
    echec: bool = False
    sauvegarde: Optional[str] = None
    # Correction PostgreSQL : aucune sauvegarde par le job (pg_dump préalable).
    sans_sauvegarde_postgresql: bool = False

    @property
    def doublons(self) -> int:
        return sum(1 for d in self.decalages if d.doublon)

    @property
    def redatees(self) -> int:
        return len(self.decalages) - self.doublons

    @property
    def a_corriger(self) -> int:
        return len(self.decalages)

    @property
    def doublons_ecarts(self) -> int:
        return sum(1 for d in self.decalages if d.doublon and d.ecart_rang_ou_partants)

    def compter(self, annee: Optional[int], categorie: str) -> None:
        self.par_annee.setdefault(annee, Counter())[categorie] += 1


def meme_course(a: Contenu, b: Contenu) -> bool:
    """Même discipline, connue des deux côtés (une discipline absente ne
    prouve rien : conflit), et même distance si elle est connue des deux
    côtés."""
    if a.discipline is None or b.discipline is None or a.discipline != b.discipline:
        return False
    if a.distance is None or b.distance is None:
        return True
    return abs(a.distance - b.distance) < TOLERANCE_DISTANCE


def _annee(jour: Optional[date]) -> Optional[int]:
    return jour.year if jour is not None else None


def classer(lignes: int, candidats: Sequence[Candidat], courses_lendemain: Dict[int, List[Contenu]],
            jumeaux: Dict[int, List[Jumeau]], total_par_annee: Optional[Dict[Optional[int], int]] = None) -> Bilan:
    """Classement (fonction pure) des lignes sans course ce jour-là ; les
    autres sont correctes. `courses_lendemain` et `jumeaux` : par id de
    candidat, les courses courues le lendemain et les lignes datées du
    lendemain (même cheval, même hippodrome).

    Chaîne J/J+1/J+2 : un décalage prouvé dont le jumeau est lui-même un
    décalage prouvé. Toutes les lignes de la chaîne sont des conflits :
    aucune n'est redatée ni mise en quarantaine, si bien que la relance et la
    vérification avant validation retrouvent le même classement. (En base,
    la course du lendemain qui prouve le décalage rend le jumeau correct : la
    chaîne ne peut naître que d'une incohérence ; elle est gardée par
    précaution.)"""
    bilan = Bilan(lignes=lignes)
    prouves = {
        c.id for c in candidats
        if c.date_course is not None and any(meme_course(c.contenu, k) for k in courses_lendemain.get(c.id, ()))
    }
    chaine = set()
    for c in candidats:
        lies = [j.id for j in jumeaux.get(c.id, []) if j.id in prouves]
        if c.id in prouves and lies:
            chaine.add(c.id)
            chaine.update(lies)
    for c in candidats:
        annee = _annee(c.date_course)
        courses = courses_lendemain.get(c.id, [])
        if c.date_course is None or not courses:
            bilan.inverifiables += 1
            bilan.compter(annee, "inverifiables")
            bilan.inverifiables_lignes.append(c)
            continue
        jum = jumeaux.get(c.id, [])
        decalage = Decalage(c.id, c.cheval_id, c.hippodrome, c.date_course, jum[0].id if jum else None)
        if c.id not in prouves:
            decalage.motif_conflit = COURSE_DIFFERENTE
        elif len(jum) > 1:
            decalage.motif_conflit = PLUSIEURS_JUMEAUX
        elif c.id in chaine:
            decalage.motif_conflit = CHAINE
        elif jum and not meme_course(c.contenu, jum[0].contenu):
            decalage.motif_conflit = JUMEAU_DIFFERENT
        if decalage.motif_conflit is not None:
            bilan.conflits.append(decalage)
            bilan.compter(annee, "conflits")
            continue
        if jum:
            j = jum[0].contenu
            decalage.ecart_rang_ou_partants = (c.contenu.rang != j.rang
                                               or c.contenu.nb_participants != j.nb_participants)
            bilan.compter(annee, "doublons")
        else:
            bilan.compter(annee, "a_redater")
        bilan.decalages.append(decalage)
    bilan.correctes = lignes - len(candidats)
    for annee, total in (total_par_annee or {}).items():
        compteur = bilan.par_annee.setdefault(annee, Counter())
        compteur["lignes"] = total
        compteur["correctes"] = total - sum(compteur[k] for k in ("doublons", "a_redater", "conflits",
                                                                   "inverifiables"))
    return bilan


# -- lecture

def _lendemain(connexion: Connection, colonne: str) -> str:
    """Expression SQL de `colonne` + 1 jour, propre au dialecte (date ISO en
    texte sur SQLite, type `date` sur PostgreSQL)."""
    if connexion.dialect.name == "sqlite":
        return f"date({colonne}, '+1 day')"
    return f"({colonne} + 1)"


def _materialise(connexion: Connection) -> str:
    """`MATERIALIZED` : PostgreSQL 12+, SQLite 3.35+ ; sans lui, une version
    plus ancienne de SQLite planifie seule (même résultat, plus lent)."""
    if connexion.dialect.name == "sqlite" and sqlite3.sqlite_version_info < (3, 35, 0):
        return ""
    return "MATERIALIZED "


def _requete(connexion: Connection):
    """Une passe : les candidats (`genre='ligne'`), les courses courues le
    lendemain (`'course'`) et les lignes datées du lendemain (`'jumeau'`).
    Les courses courues sont matérialisées une fois, sans table temporaire :
    le compte de l'ingestion n'a pas le droit TEMPORARY sur PostgreSQL."""
    lendemain = _lendemain(connexion, "c.date_course")
    m = _materialise(connexion)
    return text(f"""
        WITH courues AS {m}(
            SELECT DISTINCT p.cheval_id AS cheval_id, co.hippodrome AS hippodrome, co.date AS jour,
                   co.discipline AS discipline, co.distance AS distance
            FROM participations p JOIN courses co ON co.id = p.course_id
        ),
        candidats AS {m}(
            SELECT ph.id, ph.cheval_id, ph.hippodrome, ph.date_course, ph.discipline, ph.distance, ph.rang,
                   ph.nb_participants
            FROM performances_historiques ph
            LEFT JOIN courues jour_meme
                ON jour_meme.cheval_id = ph.cheval_id AND jour_meme.hippodrome = ph.hippodrome
                AND jour_meme.jour = ph.date_course
            WHERE jour_meme.cheval_id IS NULL
        )
        SELECT 'ligne' AS genre, c.id AS id, c.cheval_id AS cheval_id, c.hippodrome AS hippodrome,
               c.date_course AS date_course, c.discipline AS discipline, c.distance AS distance, c.rang AS rang,
               c.nb_participants AS nb_participants, CAST(NULL AS INTEGER) AS autre_id
        FROM candidats c
        UNION ALL
        SELECT 'course', c.id, NULL, NULL, NULL, d.discipline, d.distance, NULL, NULL, NULL
        FROM candidats c JOIN courues d
            ON d.cheval_id = c.cheval_id AND d.hippodrome = c.hippodrome AND d.jour = {lendemain}
        UNION ALL
        SELECT 'jumeau', c.id, NULL, NULL, NULL, j.discipline, j.distance, j.rang, j.nb_participants, j.id
        FROM candidats c JOIN performances_historiques j
            ON j.cheval_id = c.cheval_id AND j.hippodrome = c.hippodrome AND j.date_course = {lendemain}
    """).columns(genre=String, id=Integer, cheval_id=Integer, hippodrome=String, date_course=Date,
                 discipline=String, distance=Float, rang=Integer, nb_participants=Integer, autre_id=Integer)


def _par_annee(connexion: Connection) -> Dict[Optional[int], int]:
    totaux: Dict[Optional[int], int] = {}
    requete = text("SELECT date_course, count(*) AS n FROM performances_historiques GROUP BY date_course").columns(
        date_course=Date, n=Integer)
    for jour, nombre in connexion.execute(requete):
        totaux[_annee(jour)] = totaux.get(_annee(jour), 0) + nombre
    return totaux


def analyser(connexion: Connection) -> Bilan:
    """Lecture seule : classe chaque ligne de l'historique."""
    lignes = connexion.execute(text("SELECT count(*) FROM performances_historiques")).scalar()
    candidats: List[Candidat] = []
    courses: Dict[int, List[Contenu]] = {}
    jumeaux: Dict[int, List[Jumeau]] = {}
    for r in connexion.execute(_requete(connexion)):
        contenu = Contenu(r.discipline, r.distance, r.rang, r.nb_participants)
        if r.genre == "ligne":
            candidats.append(Candidat(r.id, r.cheval_id, r.hippodrome, r.date_course, contenu))
        elif r.genre == "course":
            courses.setdefault(r.id, []).append(contenu)
        else:
            jumeaux.setdefault(r.id, []).append(Jumeau(r.autre_id, contenu))
    candidats.sort(key=lambda c: c.id)
    for liste in jumeaux.values():
        liste.sort(key=lambda j: j.id)
    return classer(lignes, candidats, courses, jumeaux, _par_annee(connexion))


# -- écriture

def _lots(valeurs: Sequence, taille: int = TAILLE_LOT):
    for debut in range(0, len(valeurs), taille):
        yield valeurs[debut:debut + taille]


COLONNES_COPIEES = (
    "cheval_id", "participation_id", "date_course", "hippodrome", "discipline", "allocation", "distance",
    "nb_participants", "rang", "rang_impute", "terrain", "incident", "source",
)


def _quarantaine(connexion: Connection, doublons: List[Decalage], ecartee_le: datetime) -> None:
    """Copie chaque doublon en quarantaine puis le supprime : même
    transaction, nombre de lignes vérifié à chaque étape."""
    colonnes = ", ".join(COLONNES_COPIEES)
    inserer = text(
        f"INSERT INTO performances_historiques_quarantaine (id_origine, {colonnes}, id_conservee, motif, ecartee_le) "
        f"SELECT id, {colonnes}, :conservee, :motif, :le FROM performances_historiques "
        "WHERE id = :id AND cheval_id = :cheval AND date_course = :jour"
    ).bindparams(bindparam("le", type_=InstantUTC()), bindparam("jour", type_=Date))
    supprimer = text(
        "DELETE FROM performances_historiques WHERE id IN :ids AND id IN "
        "(SELECT id_origine FROM performances_historiques_quarantaine WHERE id_origine IN :ids)"
    ).bindparams(bindparam("ids", expanding=True))
    for lot in _lots(doublons):
        for d in lot:
            resultat = connexion.execute(inserer, {"conservee": d.jumeau_id, "motif": MOTIF_DOUBLON, "le": ecartee_le,
                                                    "id": d.id, "cheval": d.cheval_id, "jour": d.date_course})
            if resultat.rowcount != 1:
                raise CorrectionRefusee(f"Ligne {d.id} introuvable telle qu'analysée (modifiée entre-temps ?)")
        ids = [d.id for d in lot]
        supprimees = connexion.execute(supprimer, {"ids": ids}).rowcount
        if supprimees != len(ids):
            raise CorrectionRefusee(f"{supprimees} ligne(s) supprimée(s) sur {len(ids)} mises en quarantaine")


def _redater(connexion: Connection, decalees: List[Decalage]) -> None:
    requete = text("UPDATE performances_historiques SET date_course = :nouvelle "
                   "WHERE id = :id AND date_course = :ancienne").bindparams(
        bindparam("nouvelle", type_=Date), bindparam("ancienne", type_=Date))
    for d in decalees:
        resultat = connexion.execute(requete, {"nouvelle": d.date_course + timedelta(days=1), "id": d.id,
                                               "ancienne": d.date_course})
        if resultat.rowcount != 1:
            raise CorrectionRefusee(f"Ligne {d.id} introuvable telle qu'analysée (modifiée entre-temps ?)")


def _compter(connexion: Connection, table: str) -> int:
    return connexion.execute(text(f"SELECT count(*) FROM {table}")).scalar()


def appliquer(connexion: Connection, bilan: Bilan) -> None:
    """Écrit la correction de `bilan` dans la transaction en cours de
    `connexion`, puis la vérifie ; lève CorrectionRefusee (l'appelant annule)
    si l'état obtenu n'est pas celui attendu."""
    historique = _compter(connexion, "performances_historiques")
    quarantaine = _compter(connexion, "performances_historiques_quarantaine")
    _quarantaine(connexion, [d for d in bilan.decalages if d.doublon], maintenant_utc())
    _redater(connexion, [d for d in bilan.decalages if not d.doublon])
    apres_historique = _compter(connexion, "performances_historiques")
    apres_quarantaine = _compter(connexion, "performances_historiques_quarantaine")
    reste = analyser(connexion)
    # Seulement les lignes mises en quarantaine par cette correction : une
    # ancienne entrée dont la ligne gardée a disparu depuis ne bloque rien.
    sans_conservee_requete = text(
        "SELECT count(*) FROM performances_historiques_quarantaine q WHERE q.id_origine IN :ids "
        "AND NOT EXISTS (SELECT 1 FROM performances_historiques ph WHERE ph.id = q.id_conservee)"
    ).bindparams(bindparam("ids", expanding=True))
    sans_conservee = sum(connexion.execute(sans_conservee_requete, {"ids": [d.id for d in lot]}).scalar()
                         for lot in _lots([d for d in bilan.decalages if d.doublon]))
    ecarts = []
    if apres_historique + apres_quarantaine != historique + quarantaine:
        ecarts.append(f"lignes historique + quarantaine {historique + quarantaine} avant, "
                      f"{apres_historique + apres_quarantaine} après")
    if apres_quarantaine - quarantaine != bilan.doublons:
        ecarts.append(f"quarantaine +{apres_quarantaine - quarantaine}, {bilan.doublons} doublon(s) attendus")
    if reste.a_corriger:
        ecarts.append(f"{reste.a_corriger} ligne(s) encore à corriger")
    if reste.correctes != bilan.correctes + bilan.redatees:
        ecarts.append(f"{reste.correctes} correctes, {bilan.correctes + bilan.redatees} attendues")
    if reste.inverifiables != bilan.inverifiables:
        ecarts.append(f"invérifiables {bilan.inverifiables} avant, {reste.inverifiables} après")
    if len(reste.conflits) != len(bilan.conflits):
        ecarts.append(f"conflits {len(bilan.conflits)} avant, {len(reste.conflits)} après")
    if sans_conservee:
        ecarts.append(f"{sans_conservee} ligne(s) en quarantaine dont la ligne gardée manque")
    if ecarts:
        raise CorrectionRefusee("Vérification avant validation en échec : " + " ; ".join(ecarts))


# -- sauvegarde SQLite dédiée

def chemin_sauvegarde(base: Path, instant: datetime) -> Path:
    return base.with_name(f"{base.name}.avant-{ETIQUETTE_SAUVEGARDE}-{instant.strftime('%Y%m%dT%H%M%SZ')}.bak")


def sauvegarder_sqlite(url: str) -> Path:
    """Copie de la base par l'API de sauvegarde SQLite, à côté d'elle, sous
    un nom horodaté jamais réutilisé. Aucune rotation : aucun fichier n'est
    supprimé, hormis le temporaire de cette copie si elle échoue. Refus
    (CorrectionRefusee) si la place libre manque ou si le nom existe."""
    base = migration.chemin_base_sqlite(url)
    cible = chemin_sauvegarde(base, maintenant_utc())
    if cible.exists():
        raise CorrectionRefusee(f"Sauvegarde {cible} déjà présente : relancer dans une seconde")
    taille = sum(f.stat().st_size for f in (base, base.with_name(base.name + "-wal")) if f.exists())
    libre = shutil.disk_usage(base.parent).free
    if libre < MARGE_ESPACE_SAUVEGARDE * taille:
        raise CorrectionRefusee(f"Place insuffisante pour sauvegarder la base : {libre} octets libres dans "
                                f"{base.parent}, {MARGE_ESPACE_SAUVEGARDE} x {taille} exigés")
    temporaire = cible.with_name(cible.name + ".tmp")
    if temporaire.exists():
        raise CorrectionRefusee(f"Fichier {temporaire} présent (copie interrompue ?) : à examiner à la main")
    source = sqlite3.connect(str(base), timeout=30)
    try:
        destination = sqlite3.connect(str(temporaire), timeout=30)
        try:
            source.backup(destination)
        finally:
            destination.close()
        os.replace(temporaire, cible)
    except BaseException:
        temporaire.unlink(missing_ok=True)
        raise
    finally:
        source.close()
    logger.info("Base sauvegardée avant correction : %s", cible)
    return cible


# -- ensemble

def verifier_compte_ingestion(engine: Engine) -> None:
    """PostgreSQL : le compte doit porter le rôle de l'ingestion ; sinon
    CompteRefuse (code 3, comme la garde des comptes)."""
    if est_sqlite(engine):
        return
    with engine.connect() as connexion:
        membre = connexion.execute(text("SELECT pg_has_role(current_user, :r, 'USAGE')"),
                                   {"r": ROLE_INGESTION}).scalar()
    if not membre:
        raise comptes_postgresql.CompteRefuse(
            f"Compte refusé : la correction s'applique avec le compte de l'ingestion ({ROLE_INGESTION}), "
            "DATABASE_URL de l'ingestion")


def corriger(repository: Repository, appliquer_correction: bool = False) -> Bilan:
    """Analyse, et applique si demandé. Rien à corriger : rien n'est écrit,
    pas même une sauvegarde."""
    engine = repository.engine
    if not appliquer_correction:
        with engine.connect() as connexion:
            return analyser(connexion)
    if not est_sqlite(engine):
        # Même appelé directement : ni super-utilisateur ni propriétaire.
        comptes_postgresql.verifier_compte_service(engine)
        verifier_compte_ingestion(engine)
        logger.warning(AVERTISSEMENT_POSTGRESQL)
        etat: Dict[str, object] = {}
        try:
            with engine.connect().execution_options(isolation_level="SERIALIZABLE") as connexion:
                with connexion.begin():
                    bilan = analyser(connexion)
                    etat["bilan"] = bilan
                    bilan.sans_sauvegarde_postgresql = True
                    if bilan.a_corriger:
                        appliquer(connexion, bilan)
                    bilan.applique = True
            return bilan
        except BaseException as erreur:
            _annoter(erreur, etat.get("bilan"), None)
            raise
    bilan: Optional[Bilan] = None
    sauvegarde: Optional[Path] = None
    try:
        with engine.connect() as connexion:
            with connexion.begin():
                # Verrou d'écriture d'entrée (pysqlite ouvre la transaction au
                # premier ordre d'écriture ; celui-ci ne touche aucune ligne) :
                # aucun autre écrivain jusqu'à la validation, la sauvegarde et
                # l'analyse voient le même état.
                connexion.exec_driver_sql("UPDATE performances_historiques_quarantaine SET id = id WHERE 0 = 1")
                bilan = analyser(connexion)
                if not bilan.a_corriger:
                    bilan.applique = True
                    return bilan
                sauvegarde = sauvegarder_sqlite(str(engine.url))
                appliquer(connexion, bilan)
                bilan.applique = True
                bilan.sauvegarde = str(sauvegarde)
    except BaseException as erreur:
        if sauvegarde is not None:
            logger.error("Correction en échec, base inchangée (transaction annulée) ; sauvegarde conservée : %s",
                         sauvegarde)
        _annoter(erreur, bilan, sauvegarde)
        raise
    logger.info("Correction validée ; sauvegarde d'avant correction : %s", sauvegarde)
    return bilan


AVERTISSEMENT_POSTGRESQL = ("Correction sur PostgreSQL : ce chemin ne fait aucune sauvegarde ; un pg_dump de la "
                            "base doit avoir été pris avant.")


def _annoter(erreur: BaseException, bilan: Optional[Bilan], sauvegarde: Optional[Path]) -> None:
    """Attache à l'erreur l'analyse faite et la sauvegarde écrite, pour que
    `main` les rapporte (certaines exceptions refusent les attributs)."""
    try:
        erreur.bilan_correction = bilan
        erreur.sauvegarde_correction = str(sauvegarde) if sauvegarde is not None else None
    except AttributeError:
        pass


def echantillon(elements: Sequence, nombre: int = NB_EXEMPLES_PAR_CATEGORIE) -> list:
    """Au plus `nombre` éléments répartis sur les années : le premier de
    chaque année (de la plus ancienne à la plus récente), puis le deuxième,
    etc. ; ordre d'origine (id croissant) dans chaque année."""
    par_annee: Dict[Optional[int], list] = {}
    for e in elements:
        par_annee.setdefault(_annee(e.date_course), []).append(e)
    annees = sorted(par_annee, key=lambda a: (a is None, a or 0))
    choisis: list = []
    rang = 0
    while len(choisis) < nombre and any(rang < len(par_annee[a]) for a in annees):
        for a in annees:
            if rang < len(par_annee[a]) and len(choisis) < nombre:
                choisis.append(par_annee[a][rang])
        rang += 1
    return choisis


def _categories_d_exemples(bilan: Bilan) -> List[tuple]:
    """(titre, lignes d'exemple) par catégorie, au plus
    NB_EXEMPLES_PAR_CATEGORIE chacune, réparties sur les années."""
    doublons = [d for d in bilan.decalages if d.doublon]
    categories = [
        ("doublons, même rang et même nombre de partants", [d for d in doublons if not d.ecart_rang_ou_partants]),
        ("doublons, rang ou nombre de partants différents", [d for d in doublons if d.ecart_rang_ou_partants]),
        ("à redater", [d for d in bilan.decalages if not d.doublon]),
    ]
    for motif in sorted({d.motif_conflit for d in bilan.conflits}):
        categories.append((f"conflits {motif}", [d for d in bilan.conflits if d.motif_conflit == motif]))
    categories.append(("invérifiables", bilan.inverifiables_lignes))
    return [(titre, [_exemple(e) for e in echantillon(elements)]) for titre, elements in categories if elements]


def _exemple(d) -> str:
    if isinstance(d, Candidat):
        return f"  id {d.id}, cheval {d.cheval_id}, {d.hippodrome}, {d.date_course} -> laissée telle quelle"
    if d.motif_conflit is not None:
        action = f"conflit {d.motif_conflit}" + (f" (ligne du lendemain {d.jumeau_id})" if d.jumeau_id else "")
    elif d.doublon:
        action = f"quarantaine (ligne gardée {d.jumeau_id})" + (
            ", rang ou partants différents" if d.ecart_rang_ou_partants else "")
    else:
        action = f"redatée au {d.date_course + timedelta(days=1)}"
    return f"  id {d.id}, cheval {d.cheval_id}, {d.hippodrome}, {d.date_course} -> {action}"


def rapport(bilan: Bilan) -> str:
    if bilan.echec:
        mode = "correction refusée ou en échec, base inchangée"
    elif not bilan.applique:
        mode = "simulation, rien n'est écrit"
    elif bilan.a_corriger:
        mode = "correction appliquée"
    else:
        mode = "rien à corriger, rien n'est écrit"
    motifs = Counter(d.motif_conflit for d in bilan.conflits)
    lignes = [
        f"Correction des dates de l'historique ({mode})",
        f"Lignes de performances_historiques : {bilan.lignes}",
        f"  correctes (course du cheval à cet hippodrome ce jour-là) : {bilan.correctes}",
        f"  décalage prouvé à corriger (même course le lendemain) : {bilan.a_corriger}",
        f"    doublons (un jumeau le lendemain) -> quarantaine : {bilan.doublons}",
        f"      dont rang ou nombre de partants différents du jumeau (information) : {bilan.doublons_ecarts}",
        f"    à redater d'un jour (aucune ligne le lendemain) : {bilan.redatees}",
        f"  conflits, laissés tels quels : {len(bilan.conflits)}"
        + (" (" + ", ".join(f"{m} {n}" for m, n in sorted(motifs.items())) + ")" if motifs else ""),
        f"  invérifiables (aucune course ni ce jour-là ni le lendemain), laissées telles quelles : "
        f"{bilan.inverifiables}",
    ]
    if bilan.sauvegarde:
        lignes.append(f"Sauvegarde SQLite : {bilan.sauvegarde}")
    if bilan.sans_sauvegarde_postgresql:
        lignes.append(f"ATTENTION : {AVERTISSEMENT_POSTGRESQL}")
    lignes.append("Par année (lignes / correctes / doublons / à redater / conflits / invérifiables) :")
    for annee in sorted(bilan.par_annee, key=lambda a: (a is None, a or 0)):
        c = bilan.par_annee[annee]
        lignes.append(f"  {annee if annee is not None else 'sans date'} : {c['lignes']} / {c['correctes']} / "
                      f"{c['doublons']} / {c['a_redater']} / {c['conflits']} / {c['inverifiables']}")
    for titre, exemples in _categories_d_exemples(bilan):
        lignes.append(f"Exemples, {titre} (au plus {NB_EXEMPLES_PAR_CATEGORIE}, répartis sur les années) :")
        lignes.extend(exemples)
    return "\n".join(lignes)


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Correction des dates de l'historique (jour de course = Paris)")
    parser.add_argument("--appliquer", action="store_true",
                        help="Écrire la correction (sinon simulation, rien n'est écrit)")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = parse_args(argv)
    repository = Repository()
    try:
        migration.exiger_base_a_jour(repository)
        try:
            # Garde des comptes PostgreSQL dès la simulation (lecture seule,
            # mais jamais sous un super-utilisateur ni le propriétaire).
            comptes_postgresql.verifier_compte_service(repository.engine)
            bilan = corriger(repository, args.appliquer)
        except comptes_postgresql.CompteRefuse as erreur:
            logger.error("%s ; rien n'a été écrit", erreur)
            return CODE_REFUS_COMPTE
        except (CorrectionRefusee, RuntimeError, SQLAlchemyError, OSError) as erreur:
            _signaler_echec(erreur)
            return CODE_ECHEC
    finally:
        repository.engine.dispose()
    print(rapport(bilan))
    sys.stdout.flush()
    return CODE_OK


def detail_erreur(erreur: BaseException) -> str:
    """Message sûr à journaliser : celui de l'outil, ou le message principal
    du pilote pour une OperationalError (sans valeur de ligne), avec un
    conseil pour les cas connus ; sinon le type seul (le détail d'une autre
    erreur du pilote peut citer une valeur)."""
    if isinstance(erreur, CorrectionRefusee):
        return str(erreur)
    if isinstance(erreur, OperationalError):
        origine = erreur.orig
        sqlstate = getattr(origine, "sqlstate", None)
        diagnostic = getattr(origine, "diag", None)
        principal = getattr(diagnostic, "message_primary", None) or (str(origine.args[0]) if getattr(
            origine, "args", None) else type(origine).__name__)
        if sqlstate == "40001":
            return f"{principal} (échec de sérialisation, un autre écrivain : relancer)"
        if "database is locked" in principal:
            return f"{principal} (arrêter les écrivains SQLite puis relancer)"
        return principal
    return type(erreur).__name__


def _signaler_echec(erreur: BaseException) -> None:
    bilan = getattr(erreur, "bilan_correction", None)
    sauvegarde = getattr(erreur, "sauvegarde_correction", None)
    if bilan is not None:
        bilan.echec = True
        print(rapport(bilan))
        sys.stdout.flush()
    if sauvegarde:
        logger.error("Correction refusée ou en échec (%s) : base inchangée (transaction annulée) ; "
                     "sauvegarde conservée : %s", detail_erreur(erreur), sauvegarde)
    else:
        logger.error("Correction refusée ou en échec (%s) : rien n'a été écrit, base inchangée "
                     "(transaction annulée)", detail_erreur(erreur))


if __name__ == "__main__":
    sys.exit(main())
