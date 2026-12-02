import json
import logging
import math
import os
from datetime import date, datetime
from typing import Dict, List, Optional, Set, Tuple

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.data import migration
from app.data.models import (
    Base, CoteInstantanee, Course, Cheval, Participation, PerformanceHistorique, PredictionCheval, PredictionRun,
)
from app.data.pmu_client import (
    STATUS_TO_INCIDENT, CourseInfo, PartantInfo, PerformancePassee, _normalize_name,
)
from app.engine.constants import terrain_coefficient
from app.engine.evaluation import ChevalPredit, CoursePredite, evaluer_paris
from app.engine.scoring import HorseAnalysis, Performance

logger = logging.getLogger(__name__)

# Horizons de publication ML, du plus ancien au plus récent.
ORDRE_HORIZONS = ("matin", "h60", "h30", "h15", "h10")

# Statuts d'un pronostic ML, et codes de raison déclarés d'un pronostic
# indisponible (jamais de valeur inventée : la course est marquée telle).
STATUT_PUBLIE = "publie"
STATUT_INDISPONIBLE = "indisponible"
RAISON_PARTANTS_MANQUANTS = "partants_manquants"
# Aucune ligne de features jusqu'au départ (participations ou historique absents).
RAISON_DONNEES_MANQUANTES = "donnees_manquantes"
RAISONS_INDISPONIBLE = frozenset({RAISON_PARTANTS_MANQUANTS, RAISON_DONNEES_MANQUANTES})
VERSION_INCONNUE = "inconnue"


def version_modele(parametres) -> Optional[str]:
    """Version d'un modèle ML publié, déterministe d'après ses artefacts :
    8 premiers caractères du sha256 du modèle, de ses paramètres et du
    rapport de combinaison. None si `parametres` (dict des paramètres d'un
    run) n'en porte pas les trois."""
    if not isinstance(parametres, dict):
        return None
    shas = [parametres.get(cle) for cle in ("modele_sha256", "params_sha256", "rapport_sha256")]
    if not all(isinstance(sha, str) and sha for sha in shas):
        return None
    return "-".join(sha[:8] for sha in shas)

DEFAULT_DATABASE_URL = "sqlite:///./hippique.db"


def _pragmas_sqlite(dbapi_connection, _connection_record) -> None:
    """WAL : les lectures du tableau de bord ne bloquent plus les écritures
    des instantanés de cotes (et inversement) ; busy_timeout fait attendre
    un verrou au lieu d'échouer aussitôt."""
    cursor = dbapi_connection.cursor()
    try:
        # busy_timeout d'abord : le passage en WAL lui-même attend un verrou.
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA journal_mode=WAL")
        mode = cursor.fetchone()
        if not mode or str(mode[0]).lower() != "wal":
            logger.warning("SQLite : mode WAL indisponible (journal_mode=%s)", mode[0] if mode else None)
    finally:
        cursor.close()


class Repository:
    def __init__(self, database_url: Optional[str] = None, creer_schema: bool = False):
        """Ne crée ni ne modifie jamais le schéma d'une vraie base : c'est
        Alembic, appliqué par le seul démarrage de l'api
        (scripts/demarrer_api.py, story 7.1). `creer_schema=True` est
        réservé aux tests (create_all puis _migrate, comme avant Alembic)."""
        if database_url is None:
            database_url = os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)
        self.engine = create_engine(database_url, connect_args={"check_same_thread": False})
        if self.engine.dialect.name == "sqlite":
            event.listen(self.engine, "connect", _pragmas_sqlite)
        if creer_schema:
            Base.metadata.create_all(self.engine)
            self._migrate()

    def revision_a_jour(self) -> bool:
        """Vrai si la base est à la révision Alembic `head` du code."""
        return migration.revision_a_jour(self.engine)

    def _migrate(self) -> None:
        """Mise au format d'une base créée avant Alembic : ajout défensif des
        colonnes, index et tables manquants (idempotent). Appelée une dernière
        fois par scripts/demarrer_api.py sur une base non estampillée, avant
        de l'estampiller à la révision baseline ; toute évolution suivante du
        schéma passe par une révision Alembic, jamais par ici."""
        inspector = inspect(self.engine)

        courses_columns = {col["name"] for col in inspector.get_columns("courses")}
        if "heure_depart" not in courses_columns:
            with self.engine.begin() as conn:
                conn.execute(text("ALTER TABLE courses ADD COLUMN heure_depart DATETIME"))

        perf_columns = {col["name"] for col in inspector.get_columns("performances_historiques")}
        if "cheval_id" not in perf_columns:
            # SQLite ne permet pas de rendre participation_id nullable ni
            # d'ajouter une colonne NOT NULL sans défaut sur une table déjà
            # peuplée : on recrée la table cible et on migre les lignes
            # existantes (rattachées au cheval de leur participation).
            with self.engine.begin() as conn:
                conn.execute(text("""
                    CREATE TABLE performances_historiques_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        cheval_id INTEGER NOT NULL REFERENCES chevaux(id),
                        participation_id INTEGER REFERENCES participations(id),
                        date_course DATE,
                        hippodrome VARCHAR(128),
                        discipline VARCHAR(32),
                        allocation FLOAT,
                        distance FLOAT,
                        nb_participants INTEGER,
                        rang INTEGER,
                        terrain VARCHAR(64),
                        incident VARCHAR(16),
                        source VARCHAR(16) DEFAULT 'pmu'
                    )
                """))
                conn.execute(text("""
                    INSERT INTO performances_historiques_new
                        (id, cheval_id, participation_id, date_course, hippodrome, discipline,
                         allocation, distance, nb_participants, rang, terrain, incident, source)
                    SELECT ph.id, p.cheval_id, ph.participation_id, ph.date_course, ph.hippodrome,
                           ph.discipline, ph.allocation, ph.distance, ph.nb_participants, ph.rang,
                           ph.terrain, ph.incident, 'pmu'
                    FROM performances_historiques ph
                    JOIN participations p ON p.id = ph.participation_id
                """))
                conn.execute(text("DROP TABLE performances_historiques"))
                conn.execute(text("ALTER TABLE performances_historiques_new RENAME TO performances_historiques"))

        index_names = {idx["name"] for idx in inspector.get_indexes("performances_historiques")}
        if "uq_perf_hist_cheval_date_hippo" not in index_names:
            with self.engine.begin() as conn:
                # Dédoublonnage préalable (sinon la création de l'index
                # unique échoue) : conserve la ligne au plus petit id par
                # groupe. Exclut explicitement date_course IS NULL : un
                # index unique SQLite traite les NULL comme tous distincts
                # les uns des autres, GROUP BY non - ne pas fusionner à tort
                # des lignes à date inconnue qui n'ont rien à voir entre elles.
                conn.execute(text("""
                    DELETE FROM performances_historiques
                    WHERE date_course IS NOT NULL
                    AND id NOT IN (
                        SELECT MIN(id) FROM performances_historiques
                        WHERE date_course IS NOT NULL
                        GROUP BY cheval_id, date_course, hippodrome
                    )
                """))
                conn.execute(text("""
                    CREATE UNIQUE INDEX uq_perf_hist_cheval_date_hippo
                    ON performances_historiques (cheval_id, date_course, hippodrome)
                """))

        run_columns = {col["name"] for col in inspect(self.engine).get_columns("prediction_runs")}
        colonnes_app = {
            "installation_id": "VARCHAR(64)",
            "donnees_modifiees": "BOOLEAN",
            "reglages_par_defaut": "BOOLEAN",
            "terrain_modifie": "BOOLEAN",
            "parametres": "TEXT",
            "combinaisons": "TEXT",
            "horizon": "VARCHAR(8)",
        }
        for nom, type_sql in colonnes_app.items():
            if nom not in run_columns:
                with self.engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE prediction_runs ADD COLUMN {nom} {type_sql}"))

        # Pronostics publiés (story 11.1) : version du modèle, date des
        # données, statut. La version des lignes existantes est tirée de leurs
        # `parametres` (sha256 des artefacts), sinon "inconnue" ; ajout et
        # rattrapage dans une même transaction, donc faits une seule fois.
        run_columns = {col["name"] for col in inspect(self.engine).get_columns("prediction_runs")}
        if "modele_version" not in run_columns:
            with self.engine.begin() as conn:
                conn.execute(text(
                    f"ALTER TABLE prediction_runs ADD COLUMN modele_version VARCHAR(64) NOT NULL "
                    f"DEFAULT '{VERSION_INCONNUE}'"
                ))
                versions = []
                for run_id, brut in conn.execute(text(
                    "SELECT id, parametres FROM prediction_runs WHERE variante = 'ml' AND parametres IS NOT NULL"
                )):
                    try:
                        version = version_modele(json.loads(brut))
                    except ValueError:
                        version = None
                    if version is not None:
                        versions.append({"id": run_id, "version": version})
                if versions:
                    conn.execute(text("UPDATE prediction_runs SET modele_version = :version WHERE id = :id"), versions)
                inconnues = conn.execute(text(
                    "SELECT COUNT(*) FROM prediction_runs WHERE variante = 'ml' AND modele_version = :v"
                ), {"v": VERSION_INCONNUE}).scalar() or 0
                if inconnues:
                    logger.warning("Migration : %d pronostic(s) ML sans trace des artefacts, version %r",
                                   inconnues, VERSION_INCONNUE)
                logger.info("Migration : modele_version rattrapée pour %d pronostic(s) ML, %d en %r",
                            len(versions), inconnues, VERSION_INCONNUE)
        colonnes_publication = {
            "donnees_le": "DATETIME",
            "en_evaluation": "BOOLEAN NOT NULL DEFAULT 1",
            "statut": (
                f"VARCHAR(16) NOT NULL DEFAULT '{STATUT_PUBLIE}' "
                f"CHECK (statut IN ('{STATUT_PUBLIE}', '{STATUT_INDISPONIBLE}'))"
            ),
            "raison_indisponible": "TEXT",
        }
        for nom, type_sql in colonnes_publication.items():
            if nom not in run_columns:
                with self.engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE prediction_runs ADD COLUMN {nom} {type_sql}"))

        # L'index unique par (course, horizon) devient (course, horizon,
        # version) : un recalcul corrigé coexiste avec le premier.
        index_runs = {idx["name"] for idx in inspect(self.engine).get_indexes("prediction_runs")}
        if "uq_prediction_runs_ml_horizon" in index_runs or "uq_prediction_runs_ml_version" not in index_runs:
            # Une seule transaction : jamais de base sans index unique.
            with self.engine.begin() as conn:
                conn.execute(text("DROP INDEX IF EXISTS uq_prediction_runs_ml_horizon"))
                conn.execute(text("""
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_prediction_runs_ml_version
                    ON prediction_runs (course_id, horizon, modele_version) WHERE variante = 'ml'
                """))

        # Colonne ajoutée par ALTER sur les anciennes bases : create_all n'y
        # a jamais créé l'index que models.py déclare (index=True).
        with self.engine.begin() as conn:
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_prediction_runs_installation_id ON prediction_runs (installation_id)"
            ))

        cheval_columns = {col["name"] for col in inspect(self.engine).get_columns("prediction_chevaux")}
        for nom in ("top2", "top3", "top4", "value", "mise", "probabilite_fondamentale"):
            if nom not in cheval_columns:
                with self.engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE prediction_chevaux ADD COLUMN {nom} FLOAT"))

        perf_columns = {col["name"] for col in inspect(self.engine).get_columns("performances_historiques")}
        if "rang_impute" not in perf_columns:
            with self.engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE performances_historiques ADD COLUMN rang_impute BOOLEAN NOT NULL DEFAULT 0"
                ))

        participation_columns = {col["name"] for col in inspect(self.engine).get_columns("participations")}
        for nom in ("cote_reference_le", "cote_direct_le"):
            if nom not in participation_columns:
                with self.engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE participations ADD COLUMN {nom} DATETIME"))

        inspector = inspect(self.engine)
        if not inspector.has_table("cotes_instantanees"):
            CoteInstantanee.__table__.create(self.engine, checkfirst=True)
            inspector = inspect(self.engine)
        index_cotes = {idx["name"] for idx in inspector.get_indexes("cotes_instantanees")}
        if "uq_cotes_inst_participation_cible" not in index_cotes:
            with self.engine.begin() as conn:
                conn.execute(text("""
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_cotes_inst_participation_cible
                    ON cotes_instantanees (participation_id, cible_minutes)
                """))

    def instantanes_pris(self, course_id: int) -> Set[Tuple[int, int]]:
        """Paires (participation_id, cible_minutes) déjà relevées pour cette course."""
        with Session(self.engine) as session:
            return set(session.query(CoteInstantanee.participation_id, CoteInstantanee.cible_minutes).filter(
                CoteInstantanee.course_id == course_id,
            ).all())

    def enregistrer_instantanes(
        self, course_id: int, cible_minutes: int, pris_le: datetime, partants: List[PartantInfo],
    ) -> Tuple[int, int]:
        """Un relevé de cotes d'une course à une cible, en une transaction :
        une ligne par partant connu. Un partant dont le num_pmu n'a pas de
        participation est ignoré, jamais créé ; une paire déjà relevée n'est
        jamais réécrite. Retourne (lignes écrites, partants ignorés)."""
        with Session(self.engine) as session:
            participations = {
                num: pid for pid, num in session.query(Participation.id, Participation.num_pmu).filter(
                    Participation.course_id == course_id,
                    Participation.num_pmu.isnot(None),
                )
            }
            ecrites = ignores = 0
            for partant in partants:
                participation_id = participations.get(partant.num_pmu)
                if participation_id is None:
                    ignores += 1
                    logger.warning(
                        "Instantané H-%d : num_pmu %r sans participation (course %s), ignoré",
                        cible_minutes, partant.num_pmu, course_id,
                    )
                    continue
                stmt = sqlite_insert(CoteInstantanee).values(
                    course_id=course_id,
                    participation_id=participation_id,
                    num_pmu=partant.num_pmu,
                    cible_minutes=cible_minutes,
                    pris_le=pris_le,
                    cote_direct=partant.cote_direct,
                    cote_direct_le=partant.cote_direct_le,
                    cote_reference=partant.cote_reference,
                    cote_reference_le=partant.cote_reference_le,
                    statut=partant.statut,
                    brut=json.dumps(partant.rapports_bruts, ensure_ascii=False) if partant.rapports_bruts else None,
                ).on_conflict_do_nothing(index_elements=["participation_id", "cible_minutes"])
                ecrites += session.execute(stmt).rowcount
            session.commit()
            return ecrites, ignores

    def instantanes_course(
        self, course_id: int,
    ) -> Dict[int, Dict[int, Tuple[Optional[str], Optional[float], datetime]]]:
        """Instantanés de cotes d'une course :
        {cible_minutes: {num_pmu: (statut, cote_direct, pris_le)}}."""
        with Session(self.engine) as session:
            resultat: Dict[int, Dict[int, Tuple[Optional[str], Optional[float], datetime]]] = {}
            for cible, num, statut, cote, pris_le in session.query(
                CoteInstantanee.cible_minutes, CoteInstantanee.num_pmu, CoteInstantanee.statut,
                CoteInstantanee.cote_direct, CoteInstantanee.pris_le,
            ).filter(CoteInstantanee.course_id == course_id, CoteInstantanee.num_pmu.isnot(None)):
                resultat.setdefault(cible, {})[num] = (statut, cote, pris_le)
            return resultat

    def horizons_publies(self, course_id: int, modele_version: str) -> Set[str]:
        """Horizons déjà écrits par le service ML (variante "ml") pour cette
        course et cette version du modèle, quel que soit leur statut (un
        pronostic indisponible n'est pas retenté pour la même version)."""
        with Session(self.engine) as session:
            return {h for (h,) in session.query(PredictionRun.horizon).filter(
                PredictionRun.course_id == course_id,
                PredictionRun.variante == "ml",
                PredictionRun.modele_version == modele_version,
                PredictionRun.horizon.isnot(None),
            )}

    def pronostics_publies_par_course(self, course_ids: List[int]) -> Dict[int, List[dict]]:
        """Pronostics ML publiés (statut "publie") de plusieurs courses, en un
        nombre constant de requêtes quel que soit le nombre de courses.
        Lecture seule. Un run d'horizon inconnu est journalisé et ignoré, de
        même qu'un run sans cheval exploitable (aucune ligne, ou probabilités
        non finies). Retourne {course_id: [run]}, chaque run =
        {id, horizon, cree_le, degradee, modele_version, donnees_le,
        en_evaluation, chevaux: [{num_pmu, probabilite}]}, chevaux triés par
        probabilité décroissante puis dossard. Jamais de probabilité
        fondamentale ni de cote."""
        resultat: Dict[int, List[dict]] = {}
        ids = sorted(set(course_ids))
        if not ids:
            return resultat
        with Session(self.engine) as session:
            runs = session.query(PredictionRun).options(selectinload(PredictionRun.chevaux)).filter(
                PredictionRun.course_id.in_(ids),
                PredictionRun.variante == "ml",
                PredictionRun.statut == STATUT_PUBLIE,
            ).all()
            for run in runs:
                if run.horizon not in ORDRE_HORIZONS:
                    logger.warning(
                        "Pronostic ML %s (course %s) : horizon inconnu %r, ignoré",
                        run.id, run.course_id, run.horizon,
                    )
                    continue
                chevaux = sorted(
                    (
                        {"num_pmu": c.num_pmu, "probabilite": c.probabilite}
                        for c in run.chevaux
                        if c.probabilite is not None and math.isfinite(c.probabilite)
                    ),
                    key=lambda c: (-c["probabilite"], c["num_pmu"]),
                )
                if not chevaux:
                    continue
                resultat.setdefault(run.course_id, []).append({
                    "id": run.id,
                    "horizon": run.horizon,
                    "cree_le": run.cree_le,
                    "degradee": bool(run.degradee),
                    "modele_version": run.modele_version,
                    "donnees_le": run.donnees_le,
                    "en_evaluation": bool(run.en_evaluation),
                    "chevaux": chevaux,
                })
        return resultat

    @staticmethod
    def cle_recence(run: dict) -> tuple:
        """Ordre de récence d'un run publié : horizon d'abord (matin < h60 <
        h30 < h15 < h10), puis `cree_le`, puis id."""
        return (ORDRE_HORIZONS.index(run["horizon"]), run["cree_le"], run["id"])

    def dernier_pronostic_publie(
        self, course_id: int, horizons: Optional[Tuple[str, ...]] = None,
    ) -> Optional[dict]:
        """Pronostic ML publié à l'horizon le plus récent (matin < h60 < h30 <
        h15 < h10) pour cette course, parmi `horizons` s'il est donné, ou
        None. Lecture seule. Un pronostic indisponible est ignoré (le dernier
        publié est servi à sa place), de même qu'un run sans cheval
        exploitable ; un horizon inconnu est journalisé et ignoré. Retourne
        {horizon, cree_le, degradee, modele_version, donnees_le,
        en_evaluation, chevaux: [{num_pmu, nom, probabilite}]}, chevaux triés
        par probabilité décroissante."""
        runs = self.pronostics_publies_par_course([course_id]).get(course_id, [])
        if horizons is not None:
            runs = [r for r in runs if r["horizon"] in horizons]
        if not runs:
            return None
        run = max(runs, key=self.cle_recence)
        with Session(self.engine) as session:
            noms = dict(session.query(Participation.num_pmu, Cheval.nom_normalise).join(
                Cheval, Participation.cheval_id == Cheval.id,
            ).filter(Participation.course_id == course_id, Participation.num_pmu.isnot(None)).all())
        return {
            "horizon": run["horizon"],
            "cree_le": run["cree_le"],
            "degradee": run["degradee"],
            "modele_version": run["modele_version"],
            "donnees_le": run["donnees_le"],
            "en_evaluation": run["en_evaluation"],
            "chevaux": [{**c, "nom": noms.get(c["num_pmu"])} for c in run["chevaux"]],
        }

    def enregistrer_pronostic_ml(
        self,
        course_id: int,
        horizon: str,
        cree_le: datetime,
        chevaux: List[dict],
        manques: List[str],
        parametres: dict,
        modele_version: str,
        donnees_le: Optional[datetime],
        en_evaluation: bool = True,
    ) -> Optional[int]:
        """Un pronostic ML publié (variante "ml", statut "publie"), jamais
        réécrit. `chevaux` : dicts num_pmu, probabilite (publiée),
        probabilite_fondamentale, cote (cote utilisée, None au matin). None
        si cet horizon est déjà écrit pour la course et cette version du
        modèle (index unique partiel) : la ligne existante reste intacte."""
        if not chevaux:
            raise ValueError("un pronostic publié a au moins un cheval")
        return self._inserer_run_ml(PredictionRun(
            course_id=course_id,
            cree_le=cree_le,
            variante="ml",
            horizon=self._horizon_exige(horizon),
            modele_version=self._version_exigee(modele_version),
            donnees_le=donnees_le,
            en_evaluation=bool(en_evaluation),
            statut=STATUT_PUBLIE,
            degradee=bool(manques),
            manques=json.dumps(manques),
            parametres=json.dumps(parametres),
            chevaux=[
                PredictionCheval(
                    num_pmu=c["num_pmu"], probabilite=c["probabilite"],
                    probabilite_fondamentale=c["probabilite_fondamentale"], cote=c.get("cote"),
                )
                for c in chevaux
            ],
        ))

    def enregistrer_pronostic_indisponible(
        self,
        course_id: int,
        horizon: str,
        cree_le: datetime,
        modele_version: str,
        raison: str,
        donnees_le: Optional[datetime] = None,
        parametres: Optional[dict] = None,
        en_evaluation: bool = True,
    ) -> Optional[int]:
        """Trace d'un pronostic ML impossible à calculer (statut
        "indisponible") : un code de raison déclaré, aucun cheval, aucune
        probabilité. Jamais réécrit ; None si cet horizon est déjà écrit pour
        la course et cette version du modèle."""
        if raison not in RAISONS_INDISPONIBLE:
            raise ValueError(f"raison d'indisponibilité non déclarée : {raison!r}")
        return self._inserer_run_ml(PredictionRun(
            course_id=course_id,
            cree_le=cree_le,
            variante="ml",
            horizon=self._horizon_exige(horizon),
            modele_version=self._version_exigee(modele_version),
            donnees_le=donnees_le,
            en_evaluation=bool(en_evaluation),
            statut=STATUT_INDISPONIBLE,
            raison_indisponible=raison,
            degradee=True,
            manques=json.dumps([raison]),
            parametres=json.dumps(parametres) if parametres is not None else None,
            chevaux=[],
        ))

    @staticmethod
    def _horizon_exige(horizon: str) -> str:
        if horizon not in ORDRE_HORIZONS:
            raise ValueError(f"horizon ML inconnu : {horizon!r}")
        return horizon

    @staticmethod
    def _version_exigee(modele_version: str) -> str:
        if not isinstance(modele_version, str) or not modele_version.strip():
            raise ValueError("un pronostic ML porte toujours une version du modèle")
        return modele_version

    def _inserer_run_ml(self, run: PredictionRun) -> Optional[int]:
        with Session(self.engine) as session:
            session.add(run)
            try:
                session.commit()
            except IntegrityError as erreur:
                session.rollback()
                # Seul le conflit d'unicité veut dire « déjà écrit » ; une
                # autre contrainte violée est une vraie erreur d'écriture.
                message = str(erreur.orig).lower()
                if "unique" not in message and "duplicate key" not in message:
                    raise
                return None
            return run.id

    def list_courses_for_date(self, target_date: date) -> List[Course]:
        with Session(self.engine) as session:
            return session.query(Course).filter(Course.date == target_date).all()

    def get_course_by_id(self, course_id: int) -> Optional[Course]:
        with Session(self.engine) as session:
            return session.query(Course).options(
                selectinload(Course.participations)
                .selectinload(Participation.cheval)
                .selectinload(Cheval.performances_historiques),
            ).filter(Course.id == course_id).one_or_none()

    def get_horses_for_course(self, course: Course, avant: Optional[date] = None) -> List[HorseAnalysis]:
        """`avant` : ne retenir que les performances strictement antérieures
        à cette date (rejeu d'une course passée, sans fuite de son arrivée)."""
        with Session(self.engine) as session:
            course = session.get(Course, course.id)
            horses = []
            for participation in course.participations:
                cheval = participation.cheval
                # Les plus récentes d'abord (C1..) : le moteur (section 7.3)
                # suppose cet ordre et tronque au 6 éléments les plus récents
                # (compute_forme) — nécessaire depuis que le backfill peut
                # produire un historique plus profond que 6 performances.
                perfs_triees = sorted(
                    (p for p in cheval.performances_historiques
                     if avant is None or (p.date_course is not None and p.date_course < avant)),
                    key=lambda p: p.date_course or date.min,
                    reverse=True,
                )
                performances = [
                    Performance(
                        partants=perf.nb_participants or 0,
                        rang=perf.rang,
                        distance=perf.distance,
                        terrain=terrain_coefficient(perf.terrain),
                        niveau=None,
                        incident=perf.incident,
                    )
                    for perf in perfs_triees
                ]
                horses.append(HorseAnalysis(
                    nom=cheval.nom_normalise,
                    num_pmu=participation.num_pmu,
                    age=participation.age_a_la_course,
                    poids=participation.poids,
                    cote=participation.cote_reference or participation.cote_direct,
                    inedit=participation.inedit,
                    performances=performances,
                ))
            return horses

    def upsert_course(self, info: CourseInfo) -> Course:
        with Session(self.engine) as session:
            course = session.query(Course).filter(
                Course.date == info.date,
                Course.numero_reunion == info.numero_reunion,
                Course.numero_course == info.numero_course,
            ).one_or_none()
            if course is None:
                course = Course(date=info.date, numero_reunion=info.numero_reunion, numero_course=info.numero_course)
                session.add(course)

            course.libelle = info.libelle
            course.hippodrome = info.hippodrome
            course.discipline = info.discipline
            course.distance = info.distance
            course.allocation = info.allocation
            course.corde = info.corde
            course.nb_partants = info.nb_partants_declares
            course.heure_depart = info.heure_depart
            # Le pénétromètre n'est mesuré que le matin de la course : une
            # ingestion antérieure (ou une réponse partielle) ne doit pas
            # effacer une mesure déjà obtenue.
            if info.terrain is not None:
                course.terrain = info.terrain
            course.source = "pmu"
            session.commit()
            session.refresh(course)
            return course

    def upsert_cheval(self, session: Session, nom: str) -> Cheval:
        nom_normalise = _normalize_name(nom)
        cheval = session.query(Cheval).filter(Cheval.nom_normalise == nom_normalise).one_or_none()
        if cheval is None:
            cheval = Cheval(nom_normalise=nom_normalise)
            session.add(cheval)
            session.flush()
        return cheval

    def get_cheval_by_id(self, cheval_id: int) -> Optional[Cheval]:
        with Session(self.engine) as session:
            return session.query(Cheval).options(
                selectinload(Cheval.performances_historiques)
            ).filter(Cheval.id == cheval_id).one_or_none()

    def derniere_participation(self, cheval_id: int) -> Optional[Course]:
        """Course la plus récente (par date) à laquelle ce cheval a participé,
        ou None s'il n'est connu que par son historique. Sert de point d'entrée
        au rafraîchissement de son historique (POST /chevaux/{id}/backfill) :
        performances-detaillees de cette course donne ses dernières courses."""
        with Session(self.engine) as session:
            # Sans numéro de réunion/course, l'URL turfinfo est impossible à
            # construire : une telle course n'est jamais retenue.
            return session.query(Course).join(Participation).filter(
                Participation.cheval_id == cheval_id,
                Course.numero_reunion.isnot(None),
                Course.numero_course.isnot(None),
            ).order_by(Course.date.desc(), Course.heure_depart.desc(), Course.id.desc()).first()

    def save_partants(self, course_id: int, partants: List[PartantInfo]) -> None:
        with Session(self.engine) as session:
            course = session.get(Course, course_id)
            for partant in partants:
                cheval = self.upsert_cheval(session, partant.nom)
                participation = session.query(Participation).filter(
                    Participation.course_id == course.id,
                    Participation.cheval_id == cheval.id,
                ).one_or_none()
                if participation is None:
                    participation = Participation(course_id=course.id, cheval_id=cheval.id)
                    session.add(participation)

                participation.num_pmu = partant.num_pmu
                participation.age_a_la_course = partant.age
                participation.poids = partant.handicap_poids
                participation.cote_reference = partant.cote_reference
                participation.cote_direct = partant.cote_direct
                participation.cote_reference_le = partant.cote_reference_le
                participation.cote_direct_le = partant.cote_direct_le
                participation.rang_arrivee = partant.ordre_arrivee
                participation.incident = partant.incident
                participation.inedit = partant.inedit
                participation.driver = partant.driver_jockey
                participation.entraineur = partant.entraineur
                participation.donnees_brutes = json.dumps(partant.raw, ensure_ascii=False)
            session.commit()

    def save_historique(self, course_id: int, historique: dict) -> None:
        """historique: dict[num_pmu, list[PerformancePassee]] issu de pmu_client.get_historique.
        Upsert par (cheval_id, date_course, hippodrome) : source='pmu'
        (turfinfo, la plus proche du PMU officiel) écrase toujours une ligne
        en conflit sur cette clé, y compris une ancienne ligne open-pmu-api
        - voir la contrainte d'unicité dans models.py.

        Une seule ligne par cheval et par jour : performances-detaillees
        nomme les hippodromes autrement que le programme (CAGNES-SUR-MER vs
        CAGNES/MER), donc une ligne du même jour sous un autre nom (dérivée
        par deriver_historique_course) est remplacée, pas doublée."""
        with Session(self.engine) as session:
            course = session.get(Course, course_id)
            participations = {p.num_pmu: p for p in course.participations}
            ecrits = set()
            for num_pmu, performances in historique.items():
                participation = participations.get(num_pmu)
                if participation is None:
                    continue
                for perf in performances:
                    valeurs = {
                        "cheval_id": participation.cheval_id,
                        "participation_id": participation.id,
                        "date_course": perf.date,
                        "hippodrome": perf.hippodrome,
                        "discipline": perf.discipline,
                        "allocation": perf.allocation,
                        "distance": perf.distance,
                        "nb_participants": perf.nb_participants,
                        "rang": perf.rang,
                        "rang_impute": perf.rang_impute,
                        "terrain": perf.terrain,
                        "incident": perf.incident,
                        "source": "pmu",
                    }
                    # Le même jour sous un autre nom d'hippodrome (le programme et
                    # performances-detaillees ne l'écrivent pas pareil) : une
                    # seule ligne par cheval et par jour. Sans hippodrome, ou si
                    # cet appel a déjà écrit ce jour pour ce cheval, on ne
                    # supprime rien.
                    jour_cheval = (participation.cheval_id, perf.date)
                    if perf.date is not None and perf.hippodrome is not None and jour_cheval not in ecrits:
                        session.query(PerformanceHistorique).filter(
                            PerformanceHistorique.cheval_id == participation.cheval_id,
                            PerformanceHistorique.date_course == perf.date,
                            PerformanceHistorique.hippodrome.is_distinct_from(perf.hippodrome),
                        ).delete(synchronize_session=False)
                    stmt = sqlite_insert(PerformanceHistorique).values(**valeurs)
                    stmt = stmt.on_conflict_do_update(
                        index_elements=["cheval_id", "date_course", "hippodrome"],
                        set_={k: v for k, v in valeurs.items() if k not in ("cheval_id", "date_course", "hippodrome")},
                    )
                    session.execute(stmt)
                    ecrits.add(jour_cheval)
            session.commit()

    def course_complete(self, target_date: date, numero_reunion: int, numero_course: int) -> bool:
        """Course déjà stockée, finalisée et avec ses participations : la
        reconstruction de l'historique n'a pas à la redemander."""
        with Session(self.engine) as session:
            return session.query(Participation.id).join(Course).filter(
                Course.date == target_date,
                Course.numero_reunion == numero_reunion,
                Course.numero_course == numero_course,
                Course.finalisee.is_(True),
            ).first() is not None

    def marquer_finalisee(self, course_id: int) -> None:
        with Session(self.engine) as session:
            course = session.get(Course, course_id)
            course.finalisee = True
            session.commit()

    def deriver_historique_course(self, course_id: int, partants: List[PartantInfo]) -> int:
        """Une ligne d'historique par partant effectif (statut PARTANT) d'une
        course à l'arrivée définitive, tirée de la course elle-même et de
        son arrivée. Jamais écrite si le cheval a déjà une ligne ce jour-là
        (souvent la même course sous un autre nom d'hippodrome, venue de
        performances-detaillees). Retourne le nombre de lignes écrites."""
        partants_effectifs = [p for p in partants if p.statut == "PARTANT"]
        nb_participants = len(partants_effectifs)
        ecrites = 0
        with Session(self.engine) as session:
            course = session.get(Course, course_id)
            participations = {p.num_pmu: p for p in course.participations}
            for partant in partants_effectifs:
                participation = participations.get(partant.num_pmu)
                if participation is None:
                    continue
                deja_la = session.query(PerformanceHistorique.id).filter(
                    PerformanceHistorique.cheval_id == participation.cheval_id,
                    PerformanceHistorique.date_course == course.date,
                ).first()
                if deja_la is not None:
                    continue
                incident = None
                if partant.incident:
                    incident = STATUS_TO_INCIDENT.get(partant.incident)
                    if incident is None:
                        # Jamais deviné : un incident inconnu reste absent.
                        logger.warning(
                            "incident non traduit : %r (course %s, num %s)",
                            partant.incident, course_id, partant.num_pmu,
                        )
                session.add(PerformanceHistorique(
                    cheval_id=participation.cheval_id,
                    participation_id=participation.id,
                    date_course=course.date,
                    hippodrome=course.hippodrome,
                    discipline=course.discipline,
                    allocation=course.allocation,
                    distance=course.distance,
                    nb_participants=nb_participants,
                    rang=partant.ordre_arrivee,
                    rang_impute=False,
                    terrain=course.terrain,
                    incident=incident,
                    source="pmu",
                ))
                ecrites += 1
            session.commit()
        return ecrites

    def update_resultats(self, course_id: int, partants: List[PartantInfo], arrivee_definitive: bool) -> None:
        with Session(self.engine) as session:
            course = session.get(Course, course_id)
            by_num_pmu = {p.num_pmu: p for p in partants}
            for participation in course.participations:
                partant = by_num_pmu.get(participation.num_pmu)
                if partant is None:
                    continue
                participation.rang_arrivee = partant.ordre_arrivee
                participation.incident = partant.incident
            course.finalisee = arrivee_definitive
            session.commit()

    def get_unfinalized_courses_before(self, target_date: date) -> List[Course]:
        with Session(self.engine) as session:
            return session.query(Course).filter(
                Course.date < target_date,
                Course.finalisee.is_(False),
            ).all()

    def save_prediction_run(
        self,
        course_id: int,
        analyses: List[HorseAnalysis],
        variante: str,
        cree_le: datetime,
        manques: List[str],
        installation_id: Optional[str] = None,
        donnees_modifiees: Optional[bool] = None,
        reglages_par_defaut: Optional[bool] = None,
        terrain_modifie: Optional[bool] = None,
        parametres: Optional[dict] = None,
        combinaisons: Optional[dict] = None,
    ) -> int:
        with Session(self.engine) as session:
            run = PredictionRun(
                course_id=course_id,
                cree_le=cree_le,
                variante=variante,
                degradee=bool(manques),
                manques=json.dumps(manques),
                installation_id=installation_id,
                donnees_modifiees=donnees_modifiees,
                reglages_par_defaut=reglages_par_defaut,
                terrain_modifie=terrain_modifie,
                parametres=json.dumps(parametres) if parametres is not None else None,
                combinaisons=json.dumps(combinaisons) if combinaisons is not None else None,
                chevaux=[
                    PredictionCheval(
                        num_pmu=a.num_pmu, probabilite=a.probabilite, cote=a.cote,
                        top2=a.top2, top3=a.top3, top4=a.top4, value=a.value, mise=a.mise,
                    )
                    # Les outsiders virtuels (num_pmu None) ne servent qu'au
                    # calcul des probabilités : ils n'ont pas d'arrivée.
                    for a in analyses if a.num_pmu is not None
                ],
            )
            session.add(run)
            session.commit()
            return run.id

    def courses_evaluables(self, variante: str) -> List[CoursePredite]:
        with Session(self.engine) as session:
            requete = session.query(PredictionRun, Course).join(Course, Course.id == PredictionRun.course_id).filter(
                PredictionRun.variante == variante,
            )
            # Seul un pronostic fait avant le départ compte, qu'il vienne du
            # moteur automatique ou d'un utilisateur de l'app.
            if variante in ("live", "app"):
                requete = requete.filter(
                    Course.heure_depart.is_not(None),
                    PredictionRun.cree_le <= Course.heure_depart,
                )
            # Le dernier avant le départ, par course et par utilisateur
            # (installation_id vaut None pour le moteur automatique).
            dernier_par_course = {}
            for run, course in requete.order_by(PredictionRun.cree_le):
                dernier_par_course[(course.id, run.installation_id)] = (run, course)

            resultat = []
            for run, course in dernier_par_course.values():
                rangs = {p.num_pmu: p.rang_arrivee for p in course.participations}
                arrivee = [n for n, r in sorted(((n, r) for n, r in rangs.items() if r), key=lambda x: x[1])]
                resultat.append(CoursePredite(
                    discipline=course.discipline,
                    degradee=run.degradee,
                    course_id=course.id,
                    installation_id=run.installation_id,
                    donnees_modifiees=bool(run.donnees_modifiees),
                    combinaisons=json.loads(run.combinaisons) if run.combinaisons else None,
                    arrivee=arrivee,
                    nb_partants=course.nb_partants or len(course.participations),
                    chevaux=[
                        ChevalPredit(
                            num_pmu=c.num_pmu, probabilite=c.probabilite, cote=c.cote,
                            rang_arrivee=rangs.get(c.num_pmu),
                        )
                        for c in sorted(run.chevaux, key=lambda c: c.num_pmu)
                    ],
                ))
            return resultat

    def pronostics_du_jour(self, jour: date, variante: str) -> List[dict]:
        """Le pronostic retenu pour chaque course du jour (par utilisateur pour
        l'app) : son top 3 et, une fois l'arrivée connue, s'il a vu juste."""
        with Session(self.engine) as session:
            requete = session.query(PredictionRun, Course).join(Course, Course.id == PredictionRun.course_id).filter(
                Course.date == jour,
                PredictionRun.variante == variante,
            )
            if variante in ("live", "app"):
                requete = requete.filter(
                    Course.heure_depart.is_not(None),
                    PredictionRun.cree_le <= Course.heure_depart,
                )
            retenus = {}
            for run, course in requete.order_by(PredictionRun.cree_le):
                retenus[(course.id, run.installation_id)] = (run, course)

            lignes = []
            for run, course in retenus.values():
                noms = {p.num_pmu: p.cheval.nom_normalise for p in course.participations}
                gagnant = next((p.num_pmu for p in course.participations if p.rang_arrivee == 1), None)
                arrivee = [p.num_pmu for p in sorted(
                    (p for p in course.participations if p.rang_arrivee), key=lambda p: p.rang_arrivee)]
                classement = [c.num_pmu for c in sorted(run.chevaux, key=lambda c: c.probabilite, reverse=True)]
                probas = {c.num_pmu: c.probabilite for c in run.chevaux}
                if gagnant is None:
                    statut = "en_attente"
                elif classement[:1] == [gagnant]:
                    statut = "trouve"
                elif gagnant in classement[:3]:
                    statut = "top3"
                else:
                    statut = "rate"
                lignes.append({
                    "course_id": course.id,
                    "reunion": course.numero_reunion,
                    "course": course.numero_course,
                    "hippodrome": course.hippodrome,
                    "discipline": course.discipline,
                    "heure_depart": course.heure_depart.isoformat() if course.heure_depart else None,
                    "installation_id": run.installation_id,
                    "cree_le": run.cree_le.isoformat(),
                    "donnees_modifiees": bool(run.donnees_modifiees),
                    "degradee": run.degradee,
                    "top3": [
                        {"num_pmu": n, "nom": noms.get(n), "probabilite": probas[n]} for n in classement[:3]
                    ],
                    "gagnant": {"num_pmu": gagnant, "nom": noms.get(gagnant)} if gagnant is not None else None,
                    "statut": statut,
                    "paris": evaluer_paris(
                        json.loads(run.combinaisons) if run.combinaisons else None, arrivee,
                        course.nb_partants or len(course.participations), classement[0] if classement else None,
                    ) if gagnant is not None else {},
                })
            return sorted(lignes, key=lambda l: (l["heure_depart"] or "", l["reunion"] or 0, l["course"] or 0,
                                                 l["installation_id"] or ""))

    def suivi_du_jour(self, jour: date) -> dict:
        """Avancement des pronostics « avant course » d'une journée."""
        with Session(self.engine) as session:
            courses = session.query(Course).filter(Course.date == jour).all()
            pronostiquees = evaluees = degradees = 0
            for course in courses:
                if course.heure_depart is None:
                    continue
                dernier = session.query(PredictionRun).filter(
                    PredictionRun.course_id == course.id,
                    PredictionRun.variante == "live",
                    PredictionRun.cree_le <= course.heure_depart,
                ).order_by(PredictionRun.cree_le.desc()).first()
                if dernier is None:
                    continue
                pronostiquees += 1
                degradees += dernier.degradee
                evaluees += any(p.rang_arrivee == 1 for p in course.participations)
            pronostics_app = session.query(PredictionRun).join(Course, Course.id == PredictionRun.course_id).filter(
                Course.date == jour,
                PredictionRun.variante == "app",
            ).with_entities(PredictionRun.installation_id).all()
            return {
                "jour": jour.isoformat(),
                "courses": len(courses),
                "pronostiquees": pronostiquees,
                "evaluees": evaluees,
                "en_attente": pronostiquees - evaluees,
                "degradees": degradees,
                "pronostics_app": len(pronostics_app),
                "utilisateurs": len({i for (i,) in pronostics_app}),
            }

    def import_course(self, course_id: int) -> None:
        pass
