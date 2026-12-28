"""Boucle de la sauvegarde quotidienne PostgreSQL (story 7.2-B2b).

Service `sauvegarde` du compose PostgreSQL (`docker-compose.postgresql.yml`,
image `backend/Dockerfile.sauvegarde`) :

    python -m app.jobs.sauvegarde_quotidienne

Lance le job de la story 7.2-B2a (`python -m app.jobs.sauvegarder_postgresql`)
en sous-processus, une fois par jour UTC, à `SAUVEGARDE_HEURE` (heure UTC,
défaut 2 : après les courses du soir, avant l'ingestion de 6 h UTC).

- **Rattrapage** : au démarrage, la dernière réussite est la date UTC du plus
  récent manifeste local (`prediction_<UTC>.json` de `SAUVEGARDE_DOSSIER`).
  Un conteneur qui démarre après l'heure sans manifeste du jour lance la
  sauvegarde aussitôt.
- **Nouvel essai** : après un échec (code ≠ 0), nouvel essai toutes les
  `SAUVEGARDE_REESSAI_S` secondes (défaut 3600, de 60 à 86400), jusqu'à minuit UTC ; le
  lendemain, l'heure normale reprend.
- **Battement** : `battre()` à chaque tour (au plus toutes les 60 s, pendant
  l'attente comme pendant le job) ; healthcheck `--age-max 7200`.
- **Arrêt** : SIGTERM (relayé par `init: true`) arrête la boucle ; un job en
  cours reçoit SIGINT, libère son verrou et arrête `pg_dump | age` (ses
  `.partiel` sont nettoyés à la passe suivante).

Toutes les décisions viennent de `prochaine_action` (fonction pure, testée).
Le job lui-même garde son verrou, sa garde d'espace, sa copie distante
vérifiée, son rattrapage des copies distantes manquées et sa rétention.
"""

import logging
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, time as heure_du_jour, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Sequence

from app.jobs.battement import battre
from app.jobs.sauvegarder_postgresql import (
    DOSSIER_DEFAUT, SUFFIXE_MANIFESTE, VARIABLE_DOSSIER, instant_du_nom,
)

logger = logging.getLogger(__name__)

VARIABLE_HEURE = "SAUVEGARDE_HEURE"
HEURE_DEFAUT = 2
VARIABLE_REESSAI = "SAUVEGARDE_REESSAI_S"
REESSAI_DEFAUT_S = 3600
REESSAI_MIN_S = 60
REESSAI_MAX_S = 86400
# Pas maximal d'une attente : battement au moins aussi souvent.
TRANCHE_S = 60.0
# Après SIGINT, délai laissé au job pour libérer son verrou avant kill.
DELAI_ARRET_JOB_S = 15.0
COMMANDE_JOB: Sequence[str] = (sys.executable, "-m", "app.jobs.sauvegarder_postgresql")


@dataclass(frozen=True)
class Action:
    """`lancer` : lancer le job maintenant ; sinon attendre `jusqu_a` (UTC)."""
    lancer: bool
    jusqu_a: Optional[datetime] = None


def _utc(instant: datetime) -> datetime:
    if instant.tzinfo is None:
        return instant.replace(tzinfo=timezone.utc)
    return instant.astimezone(timezone.utc)


def _a_heure(jour: date, heure: int) -> datetime:
    return datetime.combine(jour, heure_du_jour(heure), tzinfo=timezone.utc)


def prochaine_action(maintenant: datetime, reussie_le: Optional[date], heure: int,
                     echec_le: Optional[datetime] = None, reessai_s: float = REESSAI_DEFAUT_S) -> Action:
    """Que faire à l'instant `maintenant` (UTC) ?

    - sauvegarde du jour déjà réussie (`reussie_le` ≥ aujourd'hui) : attendre
      demain à `heure` ;
    - avant `heure` : attendre aujourd'hui à `heure` ;
    - échec aujourd'hui (`echec_le`) il y a moins de `reessai_s` : attendre le
      nouvel essai, au plus tard minuit (le lendemain suit l'heure normale) ;
    - sinon (à l'heure, en retard ou nouvel essai dû) : lancer."""
    maintenant = _utc(maintenant)
    jour = maintenant.date()
    if reussie_le is not None and reussie_le >= jour:
        return Action(False, _a_heure(jour + timedelta(days=1), heure))
    a_l_heure = _a_heure(jour, heure)
    if maintenant < a_l_heure:
        return Action(False, a_l_heure)
    if echec_le is not None and _utc(echec_le).date() == jour:
        reessai = _utc(echec_le) + timedelta(seconds=reessai_s)
        if maintenant < reessai:
            return Action(False, min(reessai, _a_heure(jour + timedelta(days=1), 0)))
    return Action(True)


def derniere_reussite(noms: Iterable[str]) -> Optional[date]:
    """Date UTC du plus récent manifeste local (`prediction_<UTC>.json`)."""
    dates = [instant.date() for nom in noms if nom.endswith(SUFFIXE_MANIFESTE)
             for instant in [instant_du_nom(nom)] if instant is not None]
    return max(dates) if dates else None


def lister_dossier(dossier: Path) -> List[str]:
    try:
        return [p.name for p in dossier.iterdir()]
    except OSError as erreur:
        logger.error("Dossier des sauvegardes illisible (%s) : %s", dossier, erreur)
        return []


def lancer_job(commande: Sequence[str] = COMMANDE_JOB, tranche_s: float = TRANCHE_S) -> int:
    """Lance le job B2a et attend sa fin en battant toutes les `tranche_s`
    secondes. Si l'attente est interrompue (arrêt du conteneur), le job
    reçoit SIGINT (verrou libéré, `pg_dump | age` arrêtés), puis kill."""
    processus = subprocess.Popen(list(commande))
    try:
        while True:
            try:
                return processus.wait(timeout=tranche_s)
            except subprocess.TimeoutExpired:
                battre()
    finally:
        if processus.poll() is None:
            logger.warning("Arrêt demandé : job de sauvegarde interrompu (SIGINT)")
            processus.send_signal(signal.SIGINT)
            try:
                processus.wait(timeout=DELAI_ARRET_JOB_S)
            except subprocess.TimeoutExpired:
                processus.kill()
                processus.wait()


def maintenant_utc() -> datetime:
    return datetime.now(timezone.utc)


def boucle(dossier: Path, heure: int, reessai_s: float, lancer: Callable[[], int] = lancer_job,
           horloge: Callable[[], datetime] = maintenant_utc, dormir: Callable[[float], None] = time.sleep,
           tours: Optional[int] = None) -> None:
    """Tours successifs ; `tours` borne la boucle (tests)."""
    reussie_le = derniere_reussite(lister_dossier(dossier))
    aujourd_hui = _utc(horloge()).date()
    if reussie_le is not None and reussie_le > aujourd_hui:
        # Horloge décalée ou fichier restauré : un manifeste « de demain »
        # ferait sauter des jours. Ignoré, la sauvegarde du jour part à l'heure.
        logger.warning("Manifeste local daté du %s, après aujourd'hui (%s) : ignoré pour la planification",
                       reussie_le.isoformat(), aujourd_hui.isoformat())
        reussie_le = None
    echec_le: Optional[datetime] = None
    logger.info("Sauvegarde quotidienne à %02d h UTC ; dernière réussite locale : %s", heure,
                reussie_le.isoformat() if reussie_le else "aucune")
    n = 0
    while tours is None or n < tours:
        n += 1
        battre()
        maintenant = _utc(horloge())
        action = prochaine_action(maintenant, reussie_le, heure, echec_le, reessai_s)
        if action.lancer:
            logger.info("Sauvegarde du %s lancée", maintenant.date().isoformat())
            try:
                code = lancer()
            except Exception:  # noqa: BLE001 — la boucle ne s'arrête jamais sur un échec
                logger.exception("Job de sauvegarde impossible à lancer")
                code = -1
            if code == 0:
                reussie_le, echec_le = maintenant.date(), None
                logger.info("Sauvegarde du %s réussie ; prochaine demain à %02d h UTC",
                            maintenant.date().isoformat(), heure)
            else:
                echec_le = _utc(horloge())
                logger.error("Sauvegarde en échec (code %s) ; nouvel essai dans %.0f s, jusqu'à minuit UTC",
                             code, reessai_s)
            continue
        attente = (action.jusqu_a - maintenant).total_seconds()
        dormir(min(max(attente, 0.0), TRANCHE_S))


def _entier(variable: str, defaut: int, minimum: int, maximum: Optional[int] = None) -> int:
    brut = (os.environ.get(variable) or "").strip()
    if not brut:
        return defaut
    try:
        valeur = int(brut)
    except ValueError:
        raise ValueError(f"{variable}={brut} n'est pas un entier") from None
    if valeur < minimum or (maximum is not None and valeur > maximum):
        raise ValueError(f"{variable}={brut} hors de [{minimum}, {maximum if maximum is not None else '∞'}]")
    return valeur


def _arreter_sur_sigterm(_signum, _frame) -> None:
    raise SystemExit(128 + signal.SIGTERM)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        heure = _entier(VARIABLE_HEURE, HEURE_DEFAUT, 0, 23)
        reessai_s = _entier(VARIABLE_REESSAI, REESSAI_DEFAUT_S, REESSAI_MIN_S, REESSAI_MAX_S)
    except ValueError as erreur:
        logger.error("Configuration refusée : %s", erreur)
        return 1
    signal.signal(signal.SIGTERM, _arreter_sur_sigterm)
    dossier = Path(os.environ.get(VARIABLE_DOSSIER) or DOSSIER_DEFAUT)
    boucle(dossier, heure, reessai_s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
