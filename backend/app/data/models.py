from datetime import date, datetime
from typing import Optional

from sqlalchemy import (
    text, Boolean, CheckConstraint, Date, Float, ForeignKey, Index, Integer, MetaData, String, Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.data.base_donnees import InstantUTC


# Toutes les tables de courses vivent dans le schéma PostgreSQL `courses`
# (story 7.2-A) ; sur SQLite, la carte de traduction de
# app/data/base_donnees.py les ramène dans l'espace de noms unique.
SCHEMA = "courses"

# Code d'incident PMU : jusqu'à 35 caractères (DISQUALIFIE_POUR_ALLURE_IRREGULIERE).
# 64 sur PostgreSQL (révision 0006) ; SQLite ne fait pas respecter la longueur
# et garde sa déclaration d'origine, sans reconstruction de table.
INCIDENT = String(16).with_variant(String(64), "postgresql")


class Base(DeclarativeBase):
    # Index implicites (`index=True`) nommés sans le schéma, comme avant :
    # la convention par défaut (`ix_%(column_0_label)s`) y mettrait
    # « courses_ » (ix_courses_prediction_runs_course_id).
    metadata = MetaData(naming_convention={"ix": "ix_%(table_name)s_%(column_0_name)s"})


class Course(Base):
    __tablename__ = "courses"
    __table_args__ = (
        UniqueConstraint("date", "numero_reunion", "numero_course", name="uq_course_pmu_ref"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    heure_depart: Mapped[Optional[datetime]] = mapped_column(InstantUTC)
    numero_reunion: Mapped[Optional[int]] = mapped_column(Integer)
    numero_course: Mapped[Optional[int]] = mapped_column(Integer)
    libelle: Mapped[Optional[str]] = mapped_column(String(256))
    hippodrome: Mapped[str] = mapped_column(String(128), nullable=False)
    discipline: Mapped[str] = mapped_column(String(32), nullable=False)
    distance: Mapped[Optional[float]] = mapped_column(Float)
    allocation: Mapped[Optional[float]] = mapped_column(Float)
    nb_partants: Mapped[Optional[int]] = mapped_column(Integer)
    corde: Mapped[Optional[str]] = mapped_column(String(32))
    terrain: Mapped[Optional[str]] = mapped_column(String(64))
    niveau_estime: Mapped[Optional[str]] = mapped_column(String(64))
    finalisee: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[str] = mapped_column(String(16), default="pmu")
    participations: Mapped[list["Participation"]] = relationship(back_populates="course")


class Cheval(Base):
    __tablename__ = "chevaux"
    __table_args__ = {"schema": SCHEMA}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    nom_normalise: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    sexe: Mapped[Optional[str]] = mapped_column(String(16))
    date_naissance_ou_age_connu: Mapped[Optional[str]] = mapped_column(String(32))
    robe: Mapped[Optional[str]] = mapped_column(String(64))
    participations: Mapped[list["Participation"]] = relationship(back_populates="cheval")
    performances_historiques: Mapped[list["PerformanceHistorique"]] = relationship(
        back_populates="cheval", cascade="all, delete-orphan"
    )


class Participation(Base):
    __tablename__ = "participations"
    __table_args__ = (
        UniqueConstraint("course_id", "cheval_id", name="uq_participation_course_cheval"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    course_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.courses.id"), nullable=False)
    cheval_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.chevaux.id"), nullable=False)
    num_pmu: Mapped[Optional[int]] = mapped_column(Integer)
    age_a_la_course: Mapped[Optional[int]] = mapped_column(Integer)
    poids: Mapped[Optional[float]] = mapped_column(Float)
    cote_reference: Mapped[Optional[float]] = mapped_column(Float)
    cote_direct: Mapped[Optional[float]] = mapped_column(Float)
    # Instants des cotes (dateRapport PMU), en UTC (InstantUTC).
    cote_reference_le: Mapped[Optional[datetime]] = mapped_column(InstantUTC)
    cote_direct_le: Mapped[Optional[datetime]] = mapped_column(InstantUTC)
    rang_arrivee: Mapped[Optional[int]] = mapped_column(Integer)
    incident: Mapped[Optional[str]] = mapped_column(INCIDENT)
    inedit: Mapped[bool] = mapped_column(Boolean, default=False)
    driver: Mapped[Optional[str]] = mapped_column(String(128))
    entraineur: Mapped[Optional[str]] = mapped_column(String(128))
    donnees_brutes: Mapped[Optional[str]] = mapped_column(Text)
    cheval: Mapped[Cheval] = relationship(back_populates="participations")
    course: Mapped[Course] = relationship(back_populates="participations")


class PerformanceHistorique(Base):
    # Rattachée au CHEVAL (pas à une participation précise) : son historique
    # lui appartient, indépendamment de la course pour laquelle on l'a
    # consultée. participation_id reste renseigné par le flux d'ingestion
    # (traçabilité) ; il est nullable car d'anciennes lignes n'en ont pas.
    #
    # Contrainte d'unicité (cheval_id, date_course, hippodrome) : une seule
    # ligne par course passée d'un cheval. Seules des lignes source="pmu"
    # (turfinfo performances-detaillees, via repository.save_historique,
    # upsert) sont écrites désormais. Les anciennes lignes "open_pmu_api"
    # (backfill retiré : Quinté+ et premiers arrivés seulement, historique
    # biaisé) sont supprimées par jobs/purge_open_pmu.py.
    __tablename__ = "performances_historiques"
    __table_args__ = (
        UniqueConstraint("cheval_id", "date_course", "hippodrome", name="uq_perf_hist_cheval_date_hippo"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cheval_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.chevaux.id"), nullable=False)
    participation_id: Mapped[Optional[int]] = mapped_column(ForeignKey(f"{SCHEMA}.participations.id"))
    date_course: Mapped[Optional[date]] = mapped_column(Date)
    hippodrome: Mapped[Optional[str]] = mapped_column(String(128))
    discipline: Mapped[Optional[str]] = mapped_column(String(32))
    allocation: Mapped[Optional[float]] = mapped_column(Float)
    distance: Mapped[Optional[float]] = mapped_column(Float)
    nb_participants: Mapped[Optional[int]] = mapped_column(Integer)
    rang: Mapped[Optional[int]] = mapped_column(Integer)
    # Vrai quand `rang` est une estimation (NON_PLACE sans position connue),
    # pas une place officielle.
    rang_impute: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, server_default="0")
    terrain: Mapped[Optional[str]] = mapped_column(String(64))
    incident: Mapped[Optional[str]] = mapped_column(INCIDENT)
    source: Mapped[str] = mapped_column(String(16), default="pmu")
    cheval: Mapped[Cheval] = relationship(back_populates="performances_historiques")


class PerformanceHistoriqueQuarantaine(Base):
    # Lignes de `performances_historiques` écartées par
    # jobs/corriger_dates_historique.py (révision 0007) : copie, valeur par
    # valeur, de la ligne d'origine, sans clé étrangère, avant sa suppression
    # dans la même transaction. Aucune ligne n'est perdue. Jamais modifiée ni
    # supprimée par le code (PostgreSQL : ni UPDATE ni DELETE accordés, pas
    # même au propriétaire ; mais role_proprietaire peut se les réaccorder :
    # garde-fou contre l'erreur, pas une garantie).
    __tablename__ = "performances_historiques_quarantaine"
    __table_args__ = {"schema": SCHEMA}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # `id` de la ligne d'origine dans performances_historiques.
    id_origine: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    cheval_id: Mapped[int] = mapped_column(Integer, nullable=False)
    participation_id: Mapped[Optional[int]] = mapped_column(Integer)
    date_course: Mapped[Optional[date]] = mapped_column(Date)
    hippodrome: Mapped[Optional[str]] = mapped_column(String(128))
    discipline: Mapped[Optional[str]] = mapped_column(String(32))
    allocation: Mapped[Optional[float]] = mapped_column(Float)
    distance: Mapped[Optional[float]] = mapped_column(Float)
    nb_participants: Mapped[Optional[int]] = mapped_column(Integer)
    rang: Mapped[Optional[int]] = mapped_column(Integer)
    rang_impute: Mapped[bool] = mapped_column(Boolean, nullable=False)
    terrain: Mapped[Optional[str]] = mapped_column(String(64))
    incident: Mapped[Optional[str]] = mapped_column(INCIDENT)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    # Ligne gardée à sa place (le jumeau du lendemain), s'il y en a une.
    id_conservee: Mapped[Optional[int]] = mapped_column(Integer)
    # Raison de l'écart, par exemple "doublon_decale".
    motif: Mapped[str] = mapped_column(String(32), nullable=False)
    ecartee_le: Mapped[datetime] = mapped_column(InstantUTC, nullable=False)


class PredictionRun(Base):
    # Un pronostic n'est jamais réécrit : chaque calcul ajoute une ligne, et
    # l'évaluation retient le dernier calculé avant le départ. La variante
    # sépare les pronostics réellement enregistrés avant la course ("live")
    # des recalculs a posteriori ("rejeu"), qui ne prouvent rien.
    __tablename__ = "prediction_runs"
    __table_args__ = (
        # Un seul pronostic ML par course, horizon et version du modèle (index
        # partiel : les autres variantes ajoutent une ligne à chaque calcul).
        # Un recalcul corrigé est une nouvelle version : les deux coexistent.
        Index("uq_prediction_runs_ml_version", "course_id", "horizon", "modele_version", unique=True,
              sqlite_where=text("variante = 'ml'"), postgresql_where=text("variante = 'ml'")),
        CheckConstraint("statut IN ('publie', 'indisponible')", name="ck_prediction_runs_statut"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    course_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.courses.id"), nullable=False, index=True)
    cree_le: Mapped[datetime] = mapped_column(InstantUTC, nullable=False)
    variante: Mapped[str] = mapped_column(String(16), nullable=False)
    degradee: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    manques: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    # Variante "app" uniquement : pronostic d'un utilisateur, identifié par
    # son installation (pas encore de comptes), et ce qu'il a changé.
    installation_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    donnees_modifiees: Mapped[Optional[bool]] = mapped_column(Boolean)
    reglages_par_defaut: Mapped[Optional[bool]] = mapped_column(Boolean)
    terrain_modifie: Mapped[Optional[bool]] = mapped_column(Boolean)
    parametres: Mapped[Optional[str]] = mapped_column(Text)
    # Combinaisons proposées par type de pari, en dossards (JSON) : elles
    # dépendent des outsiders virtuels et d'une simulation, on ne peut pas
    # les recalculer à l'identique après coup.
    combinaisons: Mapped[Optional[str]] = mapped_column(Text)
    # Variante "ml" uniquement (jobs/pronostics_ml.py) : moment du pronostic,
    # "matin" (fondamental seul) ou "h60", "h30", "h15", "h10" (combiné aux
    # cotes de l'instantané de cette cible).
    horizon: Mapped[Optional[str]] = mapped_column(String(8))
    # Variante "ml" : version du modèle publié (hash des artefacts, voir
    # repository.version_modele), "inconnue" pour les lignes antérieures
    # sans trace des artefacts.
    modele_version: Mapped[str] = mapped_column(
        String(64), nullable=False, default="inconnue", server_default="inconnue",
    )
    # Variante "ml" : données connues jusqu'à cet instant (UTC) :
    # instantané de cotes utilisé, ou 0 h UTC du lendemain du dernier jour
    # d'historique pour le matin.
    donnees_le: Mapped[Optional[datetime]] = mapped_column(InstantUTC)
    en_evaluation: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, server_default="1")
    # "publie", ou "indisponible" : la course n'a pas pu être calculée, avec
    # un code de raison déclaré et aucune ligne de prediction_chevaux.
    statut: Mapped[str] = mapped_column(String(16), nullable=False, default="publie", server_default="publie")
    raison_indisponible: Mapped[Optional[str]] = mapped_column(Text)
    chevaux: Mapped[list["PredictionCheval"]] = relationship(back_populates="run", cascade="all, delete-orphan")


class PredictionCheval(Base):
    __tablename__ = "prediction_chevaux"
    __table_args__ = {"schema": SCHEMA}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.prediction_runs.id"), nullable=False, index=True)
    num_pmu: Mapped[int] = mapped_column(Integer, nullable=False)
    probabilite: Mapped[float] = mapped_column(Float, nullable=False)
    # Cote connue au moment du pronostic, pour comparer au favori du marché
    # tel qu'il était alors, pas à la cote finale.
    cote: Mapped[Optional[float]] = mapped_column(Float)
    top2: Mapped[Optional[float]] = mapped_column(Float)
    top3: Mapped[Optional[float]] = mapped_column(Float)
    top4: Mapped[Optional[float]] = mapped_column(Float)
    value: Mapped[Optional[float]] = mapped_column(Float)
    mise: Mapped[Optional[float]] = mapped_column(Float)
    # Variante "ml" : probabilité du modèle fondamental seul ; `probabilite`
    # est la valeur publiée (combinée aux cotes à un horizon).
    probabilite_fondamentale: Mapped[Optional[float]] = mapped_column(Float)
    run: Mapped[PredictionRun] = relationship(back_populates="chevaux")


class CoteInstantanee(Base):
    # Cote en direct d'un partant relevée par jobs/cotes_instantanees.py à
    # une cible avant le départ (60, 30, 10 ou 2 min). Une ligne par
    # participation et par cible, jamais réécrite ; les colonnes de cotes de
    # `participations` n'en sont jamais mises à jour.
    __tablename__ = "cotes_instantanees"
    __table_args__ = (
        Index("uq_cotes_inst_participation_cible", "participation_id", "cible_minutes", unique=True),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    course_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.courses.id"), nullable=False, index=True)
    participation_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.participations.id"), nullable=False)
    num_pmu: Mapped[Optional[int]] = mapped_column(Integer)
    cible_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    # Instant du relevé, en UTC.
    pris_le: Mapped[datetime] = mapped_column(InstantUTC, nullable=False)
    cote_direct: Mapped[Optional[float]] = mapped_column(Float)
    # dateRapport PMU, en UTC (comme dans Participation).
    cote_direct_le: Mapped[Optional[datetime]] = mapped_column(InstantUTC)
    cote_reference: Mapped[Optional[float]] = mapped_column(Float)
    cote_reference_le: Mapped[Optional[datetime]] = mapped_column(InstantUTC)
    statut: Mapped[Optional[str]] = mapped_column(String(32))
    # JSON des objets bruts dernierRapportDirect et dernierRapportReference
    # (favoris, grossePrise, nombreIndicateurTendance...).
    brut: Mapped[Optional[str]] = mapped_column(Text)
