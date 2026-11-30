from datetime import date, datetime, timezone
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, computed_field, field_validator


def _en_utc(v: Optional[datetime]) -> Optional[datetime]:
    """Horodatage stocké naïf en UTC : le marquer UTC, avec son décalage."""
    if v is None:
        return None
    if v.tzinfo is None:
        return v.replace(tzinfo=timezone.utc)
    return v.astimezone(timezone.utc)


class ChevalPronosticCourseOut(BaseModel):
    num_pmu: int
    probabilite: float
    # 1 = plus forte probabilité, calculé côté serveur.
    rang: int


class PronosticPublieCourseOut(BaseModel):
    """Pronostic publié servi avec la course (story 11.2, AD-14) : un seul
    horizon, le plus récent que le palier de l'appelant autorise. Jamais la
    liste des horizons, ni value, mise, cote, H-2 ou probabilité
    fondamentale. Pas de nom : `/partants` porte les noms."""

    horizon: str
    modele_version: str
    donnees_le: Optional[datetime]
    en_evaluation: bool
    publie_le: datetime
    degrade: bool
    chevaux: List[ChevalPronosticCourseOut]

    @field_validator("donnees_le", "publie_le")
    @classmethod
    def _marquer_utc(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _en_utc(v)


class ApercuOut(BaseModel):
    """Aperçu du plus récent pronostic publié que le palier ne voit pas :
    jamais de nom, de dossard ni de probabilité."""

    chevaux_changes: int
    horizon: str
    palier_requis: str


class CourseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    date: date
    heure_depart: Optional[datetime]
    hippodrome: str
    discipline: str
    distance: Optional[float]
    allocation: Optional[float]
    nb_partants: Optional[int]
    corde: Optional[str]
    terrain: Optional[str]
    niveau_estime: Optional[str]
    finalisee: bool
    source: str
    # Référence PMU (AD-12) : ajout additif, null pour une course sans
    # numéros (saisie manuelle, import photo).
    numero_reunion: Optional[int] = None
    numero_course: Optional[int] = None
    # Story 11.2 : pronostic publié autorisé par le palier, et aperçu du
    # plus récent qu'il ne voit pas ; null si aucun.
    pronostic_publie: Optional[PronosticPublieCourseOut] = None
    apercu: Optional[ApercuOut] = None

    @computed_field
    @property
    def cle_course(self) -> Optional[str]:
        """Clé PMU `AAAAMMJJ-Rn-Cn` (AD-12), seul nom d'une course entre
        systèmes ; null si un des deux numéros manque ou est < 1."""
        if not self.numero_reunion or not self.numero_course or self.numero_reunion < 1 or self.numero_course < 1:
            return None
        return f"{self.date:%Y%m%d}-R{self.numero_reunion}-C{self.numero_course}"

    @field_validator("heure_depart")
    @classmethod
    def _marquer_utc(cls, v: Optional[datetime]) -> Optional[datetime]:
        # Stocké naïf en base mais toujours en UTC (le conteneur backend
        # tourne en UTC) : le marquer explicitement pour que le client
        # convertisse correctement vers son fuseau local.
        if v is not None and v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v


class PerformanceHistoriqueOut(BaseModel):
    date_course: Optional[date]
    hippodrome: Optional[str]
    discipline: Optional[str]
    allocation: Optional[float]
    distance: Optional[float]
    nb_participants: Optional[int]
    rang: Optional[int]
    rang_impute: bool = False
    terrain: Optional[str]
    incident: Optional[str]


class ParticipationOut(BaseModel):
    id: int
    course_id: int
    cheval_id: int
    nom: str
    num_pmu: Optional[int]
    age_a_la_course: Optional[int]
    poids: Optional[float]
    cote_reference: Optional[float]
    cote_direct: Optional[float]
    rang_arrivee: Optional[int]
    incident: Optional[str]
    inedit: bool
    driver: Optional[str]
    entraineur: Optional[str]
    performances: List[PerformanceHistoriqueOut]


class PartantsOut(BaseModel):
    """`GET /courses/{id}/partants` (story 11.2) : les partants, avec le
    pronostic publié autorisé par le palier et son aperçu."""

    partants: List[ParticipationOut]
    pronostic_publie: Optional[PronosticPublieCourseOut] = None
    apercu: Optional[ApercuOut] = None


class ChevalPronosticOut(BaseModel):
    num_pmu: int
    nom: Optional[str]
    probabilite: float
    # 1 = plus forte probabilité, calculé côté serveur pour que l'app et le
    # dashboard affichent le même classement.
    rang: int


class PronosticPublieOut(BaseModel):
    """Dernier pronostic publié (variante "ml") d'une course : un seul
    horizon, jamais la liste de tous les horizons, ni value, mise, cote ou
    probabilité fondamentale."""

    course_id: int
    horizon: str
    publie_le: datetime
    degrade: bool
    chevaux: List[ChevalPronosticOut]

    @field_validator("publie_le")
    @classmethod
    def _marquer_utc(cls, v: datetime) -> datetime:
        # `cree_le` est stocké naïf en UTC.
        if v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v.astimezone(timezone.utc)
