import logging
import os
import time
from datetime import date, datetime, timedelta
from typing import Optional

from app.data.base_donnees import en_utc, jour_paris, maintenant_utc
from app.data.migration import attendre_base_a_jour
from app.data.repository import Repository
from app.jobs.battement import battre
from app.jobs.ingest_daily import rafraichir_terrains_du_jour, run
from app.jobs.predict import predire_courses_a_venir

logger = logging.getLogger(__name__)

# Heure UTC (horloge maintenant_utc, comme le conteneur), pas l'heure de Paris.
RUN_HOUR = int(os.environ.get("INGEST_HOUR", "6"))
CHECK_INTERVAL_SECONDS = 60
TERRAIN_REFRESH_INTERVAL = timedelta(hours=1)
# Délai entre deux tentatives d'ingestion après un échec (réseau coupé...).
INGEST_RETRY_INTERVAL = timedelta(minutes=15)


def ingestion_due(
    now: datetime, last_run: Optional[date], last_attempt: Optional[datetime]
) -> bool:
    """Ingestion de `jour_cible(now)` due tant qu'elle n'a pas réussi.

    Le déclenchement reste une heure UTC (RUN_HOUR) : le jour ingéré par la
    boucle est la date civile UTC de `now - RUN_HOUR heures`. Pour RUN_HOUR
    < 22, c'est le jour de Paris à partir de RUN_HOUR UTC, et rien n'est dû
    entre 22 h ou 23 h UTC et minuit (Paris déjà au lendemain) ; pour
    RUN_HOUR >= 22, l'ingestion part bien à RUN_HOUR UTC (un seuil « jour
    de Paris à RUN_HOUR UTC » ne serait jamais atteint).

    Pas due non plus si le dernier jour ingéré est égal ou postérieur au jour
    cible (l'ingestion du démarrage peut avoir pris le jour de Paris, en
    avance d'un jour sur le jour cible avant RUN_HOUR).

    Un PC en veille pendant toute l'heure RUN_HOUR ne fait plus sauter la
    journée : l'ingestion part au réveil. Après un échec, nouvel essai au plus
    tôt INGEST_RETRY_INTERVAL plus tard.
    """
    if last_run is not None and last_run >= jour_cible(now):
        return False
    return last_attempt is None or now - last_attempt >= INGEST_RETRY_INTERVAL


def jour_cible(now: datetime, heure: Optional[int] = None) -> date:
    """Jour à traiter à l'instant `now` pour un déclenchement quotidien à
    `heure` UTC (RUN_HOUR par défaut) : date civile UTC de `now - heure`."""
    heure = RUN_HOUR if heure is None else heure
    return (en_utc(now) - timedelta(hours=heure)).date()


def main(attendre=time.sleep) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    repository = Repository()
    # Rien n'est écrit tant que la base n'est pas à la révision du code
    # (migrée par le démarrage de l'api) : attente puis nouvel essai.
    attendre_base_a_jour(repository, attendre)
    # Battement (healthcheck) une fois par passe, jamais pendant l'attente de head.
    battre()
    last_run: Optional[date] = None
    last_attempt: Optional[datetime] = None
    last_terrain_refresh: Optional[datetime] = None

    logger.info("Scheduler démarré, ingestion quotidienne à %dh UTC", RUN_HOUR)

    # Ingestion immédiate au démarrage : la fenêtre horaire quotidienne peut
    # être manquée si la machine est éteinte/en veille à ce moment précis
    # (cas courant pour un usage personnel) — ne pas en dépendre uniquement.
    # Le démarrage ingère le jour de Paris en cours, à toute heure ; la
    # boucle suit ensuite la règle de `ingestion_due` (jour cible).
    try:
        last_attempt = maintenant_utc()
        today = jour_paris(last_attempt)
        run(repository, today)
        last_run = today
    except Exception:
        logger.exception("Echec de l'ingestion au démarrage")

    while True:
        attendre_base_a_jour(repository, attendre)
        battre()
        now = maintenant_utc()
        jour = jour_paris(now)
        if ingestion_due(now, last_run, last_attempt):
            cible = jour_cible(now)
            last_attempt = now
            try:
                run(repository, cible)
                last_run = cible
            except Exception:
                logger.exception("Echec de l'ingestion quotidienne du %s", cible)
        # Le pénétromètre est mesuré le matin, après l'ingestion de 6h, et
        # peut être remesuré dans la journée.
        if last_terrain_refresh is None or now - last_terrain_refresh >= TERRAIN_REFRESH_INTERVAL:
            try:
                rafraichir_terrains_du_jour(repository, jour)
            except Exception:
                logger.exception("Echec du rafraîchissement des terrains du %s", jour)
            # Après le terrain : le dernier pronostic avant le départ doit
            # intégrer la mesure du matin. Un pronostic par heure et par course
            # à venir, jamais réécrit (tableau de bord).
            try:
                predire_courses_a_venir(repository, now)
            except Exception:
                logger.exception("Echec des pronostics du %s", jour)
            last_terrain_refresh = now
        time.sleep(CHECK_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
