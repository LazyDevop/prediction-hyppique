"""Droits par palier (story 11.2, AD-14) : seul endroit de la règle « quel
horizon de pronostic publié un palier voit-il ».

Tant que les comptes n'existent pas (stories 8.1/9.2), le palier de
l'appelant est lu dans `PALIER_PAR_DEFAUT` (défaut `expert`, donc la
production actuelle est inchangée) ; ces stories ne remplacent que le corps
de `palier_appelant()`, et la matrice ira dans `fixtures/acces_paliers.json`
avec la story 9.2.

Matrice :
- visiteur : `matin` seulement, et seulement pour une course finalisée ;
- gratuit : `matin` ;
- turfiste : `matin`, `h60`, `h30`, `h15` ;
- expert : tout.

Le pronostic servi est le run `publie` le plus récent autorisé (ordre des
horizons, puis `cree_le`), jamais une liste d'horizons. L'aperçu porte
seulement le nombre de chevaux dont le rang a changé, l'horizon et le palier
qui le débloque, pour le run `publie` le plus récent que le palier ne voit
pas, et seulement si un pronostic est servi ; jamais pour un visiteur.
"""

import logging
import os
from typing import Dict, Iterable, List, Optional, Tuple

from app.data.repository import ORDRE_HORIZONS, Repository
from app.schemas.course import ApercuOut, ChevalPronosticCourseOut, PronosticPublieCourseOut

logger = logging.getLogger(__name__)

NOM_VARIABLE = "PALIER_PAR_DEFAUT"

VISITEUR = "visiteur"
GRATUIT = "gratuit"
TURFISTE = "turfiste"
EXPERT = "expert"
# Du plus bas au plus haut.
PALIERS = (VISITEUR, GRATUIT, TURFISTE, EXPERT)
PALIER_DEFAUT = EXPERT

HORIZONS_PAR_PALIER: Dict[str, Tuple[str, ...]] = {
    VISITEUR: ("matin",),
    GRATUIT: ("matin",),
    TURFISTE: ("matin", "h60", "h30", "h15"),
    EXPERT: ORDRE_HORIZONS,
}

# Paliers qu'un aperçu peut nommer : un visiteur ne « débloque » rien.
_PALIERS_PAYANTS_OU_COMPTE = (GRATUIT, TURFISTE, EXPERT)


def palier_requis(horizon: str) -> str:
    """Palier le plus bas (avec compte) qui voit `horizon`."""
    for palier in _PALIERS_PAYANTS_OU_COMPTE:
        if horizon in HORIZONS_PAR_PALIER[palier]:
            return palier
    raise ValueError(f"horizon ML inconnu : {horizon!r}")


def lire_palier_par_defaut(valeur: Optional[str]) -> str:
    """Palier de `PALIER_PAR_DEFAUT` : vide ou absent = expert ; une valeur
    inconnue lève RuntimeError, dont le message nomme la variable, jamais
    la valeur."""
    palier = (valeur or "").strip().lower()
    if not palier:
        return PALIER_DEFAUT
    if palier not in PALIERS:
        raise RuntimeError(
            f"{NOM_VARIABLE} doit valoir l'un de {', '.join(PALIERS)} : "
            "l'API refuse de démarrer."
        )
    return palier


# Palier lu et validé une seule fois, au démarrage : une valeur changée
# ensuite dans l'environnement n'a aucun effet (jamais de 500 en cours de
# route).
_palier_courant = PALIER_DEFAUT


def valider_au_demarrage() -> None:
    """Appelée par `app.main` : lit et valide `PALIER_PAR_DEFAUT` une fois ;
    refus de démarrer sur une valeur inconnue."""
    global _palier_courant
    _palier_courant = lire_palier_par_defaut(os.environ.get(NOM_VARIABLE))
    # Le défaut est le palier le plus ouvert : le dire à chaque démarrage.
    logger.info("Palier en vigueur pour tous les appelants : %s (%s)", _palier_courant, NOM_VARIABLE)


def palier_appelant() -> str:
    """Dépendance FastAPI : palier de l'appelant. Corps provisoire (palier
    lu au démarrage), remplacé par les stories 8.1/9.2 (compte, session,
    droits)."""
    return _palier_courant


def horizons_autorises(palier: str, course) -> Tuple[str, ...]:
    """Horizons que `palier` voit pour `course` (visiteur : course
    finalisée seulement)."""
    if palier == VISITEUR and not course.finalisee:
        return ()
    return HORIZONS_PAR_PALIER[palier]


def _rangs(chevaux: Iterable[dict]) -> Dict[int, int]:
    return {c["num_pmu"]: rang for rang, c in enumerate(chevaux, start=1)}


def construire_depuis_runs(
    course, palier: str, runs: List[dict],
) -> Tuple[Optional[PronosticPublieCourseOut], Optional[ApercuOut]]:
    """(pronostic servi, aperçu) d'une course à partir de ses runs publiés
    (`Repository.pronostics_publies_par_course`)."""
    autorises = horizons_autorises(palier, course)
    visibles = [r for r in runs if r["horizon"] in autorises]
    if not visibles:
        return None, None
    servi = max(visibles, key=Repository.cle_recence)
    pronostic = PronosticPublieCourseOut(
        horizon=servi["horizon"],
        modele_version=servi["modele_version"],
        donnees_le=servi["donnees_le"],
        en_evaluation=servi["en_evaluation"],
        publie_le=servi["cree_le"],
        degrade=servi["degradee"],
        chevaux=[
            ChevalPronosticCourseOut(num_pmu=c["num_pmu"], probabilite=c["probabilite"], rang=rang)
            for rang, c in enumerate(servi["chevaux"], start=1)
        ],
    )
    # Pas d'aperçu pour un visiteur : il ne voit que des courses terminées,
    # où annoncer un horizon plus récent n'a pas d'intérêt (porteur de
    # projet, 2026-12-01).
    if palier == VISITEUR:
        return pronostic, None
    caches = [r for r in runs if r["horizon"] not in autorises]
    if not caches:
        return pronostic, None
    cache = max(caches, key=Repository.cle_recence)
    # Symétrique : un cheval présent dans un seul des deux runs a changé.
    rangs_servis = _rangs(servi["chevaux"])
    rangs_caches = _rangs(cache["chevaux"])
    changes = sum(
        1 for num in rangs_servis.keys() | rangs_caches.keys()
        if rangs_servis.get(num) != rangs_caches.get(num)
    )
    # Rien n'a changé : annoncer un pronostic plus récent n'apporte rien.
    if changes == 0:
        return pronostic, None
    apercu = ApercuOut(
        chevaux_changes=changes,
        horizon=cache["horizon"],
        palier_requis=palier_requis(cache["horizon"]),
    )
    return pronostic, apercu


def construire_pronostic(
    course, palier: str, repo: Repository,
) -> Tuple[Optional[PronosticPublieCourseOut], Optional[ApercuOut]]:
    """(pronostic servi, aperçu) d'une course pour `palier`. Lecture seule."""
    runs = repo.pronostics_publies_par_course([course.id]).get(course.id, [])
    return construire_depuis_runs(course, palier, runs)
