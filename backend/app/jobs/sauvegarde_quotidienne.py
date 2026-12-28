"""Boucle de la sauvegarde quotidienne PostgreSQL (story 7.2-B2b).

Service `sauvegarde` du compose PostgreSQL (`docker-compose.postgresql.yml`,
image `backend/Dockerfile.sauvegarde`) :

    python -m app.jobs.sauvegarde_quotidienne

Lance le job de la story 7.2-B2a (`python -m app.jobs.sauvegarder_postgresql`)
en sous-processus, une fois par jour UTC, à `SAUVEGARDE_HEURE` (heure UTC,
défaut 2 : après les courses du soir, avant l'ingestion de 6 h UTC).

- **Faite** (correctif P13) : la dernière réussite est la date UTC de
  `instant` du marqueur `.derniere-copie-distante.json` de
  `SAUVEGARDE_DOSSIER`, que le job écrit seulement une fois la paire de sa
  passe vérifiée hors de l'hôte (jamais le manifeste local, écrit avant la
  copie distante). Marqueur absent, illisible, invalide ou daté après
  aujourd'hui : aucune réussite. Un conteneur qui démarre après l'heure
  sans marqueur du jour lance la sauvegarde aussitôt.
- **Relecture** : le marqueur est relu à chaque tour (une passe manuelle
  compte aussitôt) et après chaque job, quel que soit son code. Si ce job
  l'a écrit (`instant` ≥ son lancement, minuit passé ou non), la sauvegarde
  du jour de `instant` est faite (un code ≠ 0 dû au rattrapage ou à la
  rétention ne refait pas de dump) ; sinon c'est un échec (même un code 0).
- **Nouvel essai** : après un échec, nouvel essai toutes les
  `SAUVEGARDE_REESSAI_S` secondes (défaut 3600, de 60 à 86400), jusqu'à minuit UTC ; le
  lendemain, l'heure normale reprend. L'instant de l'échec est gardé dans
  `.dernier-echec` (écriture atomique), relu au démarrage : un redémarrage
  ne raccourcit pas l'attente ; retiré dès que le marqueur est du jour.
  Un échec daté de plus de 60 s dans le futur est ignoré (avertissement) ;
  un échec d'un jour UTC précédent est ignoré et retiré.
- **Battement** : `battre()` à chaque tour (au plus toutes les 60 s, pendant
  l'attente comme pendant le job) ; healthcheck `--age-max 7200`.
- **Arrêt** : SIGTERM (relayé par `init: true`) arrête la boucle ; un job en
  cours reçoit SIGINT, libère son verrou et arrête `pg_dump | age` (ses
  `.partiel` sont nettoyés à la passe suivante).

Toutes les décisions viennent de `prochaine_action` (fonction pure, testée).
Le job lui-même garde son verrou, sa garde d'espace, sa copie distante
vérifiée, son rattrapage des copies distantes manquées et sa rétention.
"""

import json
import logging
import os
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, time as heure_du_jour, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, Optional, Sequence

from app.jobs.battement import battre
from app.jobs.sauvegarder_postgresql import (
    DOSSIER_DEFAUT, FORMAT_INSTANT, MARQUEUR_COPIE_DISTANTE, MARQUEUR_ECHEC, VARIABLE_DOSSIER,
    ecrire_atomique_0600, nom_dump,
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


_SHA256 = re.compile(r"[0-9a-f]{64}")
# Avance tolérée d'un échec persisté sur l'horloge (au-delà : horloge
# reculée ou fichier restauré).
AVANCE_ECHEC_TOLEREE_S = 60
# Diagnostics déjà journalisés, par dossier : le marqueur est relu à chaque
# tour (au plus toutes les 60 s), un même avertissement n'est écrit qu'une
# fois tant que l'état ne change pas.
_signales: Dict[str, str] = {}


def _signaler(dossier: Path, niveau: int, message: str, *args) -> None:
    cle, texte = str(dossier), message % args
    if _signales.get(cle) != texte:
        _signales[cle] = texte
        logger.log(niveau, texte)


def _oublier(dossier: Path) -> None:
    _signales.pop(str(dossier), None)


def _instant(texte: object) -> Optional[datetime]:
    if not isinstance(texte, str):
        return None
    try:
        return datetime.strptime(texte.strip(), FORMAT_INSTANT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _diagnostiquer_dossier(dossier: Path) -> bool:
    """ERREUR qui nomme le dossier s'il est absent ou illisible ; True si
    c'est le cas."""
    if not dossier.is_dir():
        _signaler(dossier, logging.ERROR, "Dossier des sauvegardes absent (%s, %s) : aucune réussite comptée",
                  dossier, VARIABLE_DOSSIER)
        return True
    if not os.access(dossier, os.R_OK | os.X_OK):
        _signaler(dossier, logging.ERROR, "Dossier des sauvegardes illisible (%s, %s) : aucune réussite comptée",
                  dossier, VARIABLE_DOSSIER)
        return True
    return False


def lire_marqueur(dossier: Path) -> Optional[datetime]:
    """`instant` du marqueur de copie distante vérifiée ; None s'il est
    absent, illisible ou invalide (avertissement sauf s'il est absent ;
    ERREUR si c'est le dossier lui-même qui manque ou est illisible)."""
    dossier = Path(dossier)
    chemin = dossier / MARQUEUR_COPIE_DISTANTE
    try:
        contenu = json.loads(chemin.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if not _diagnostiquer_dossier(dossier):
            _oublier(dossier)
        return None
    except (OSError, ValueError) as erreur:
        if not _diagnostiquer_dossier(dossier):
            _signaler(dossier, logging.WARNING, "Marqueur %s illisible (%s) : ignoré, aucune réussite comptée",
                      chemin.name, type(erreur).__name__)
        return None
    instant = _instant(contenu.get("instant")) if isinstance(contenu, dict) else None
    if (instant is None or contenu.get("fichier") != nom_dump(instant)
            or not isinstance(contenu.get("sha256"), str) or not _SHA256.fullmatch(contenu["sha256"])):
        _signaler(dossier, logging.WARNING, "Marqueur %s invalide (instant, fichier = prediction_<instant>.dump.age, "
                  "sha256 attendus) : ignoré, aucune réussite comptée", chemin.name)
        return None
    return instant


def reussie_le_selon_marqueur(dossier: Path, aujourd_hui: date) -> Optional[date]:
    """Date UTC de la dernière copie distante vérifiée ; None si le marqueur
    manque, est invalide ou est daté après `aujourd_hui` (horloge décalée,
    fichier restauré : il ferait sauter des jours)."""
    instant = lire_marqueur(dossier)
    if instant is None:
        return None
    if instant.date() > aujourd_hui:
        _signaler(dossier, logging.WARNING,
                  "Marqueur %s daté du %s, après aujourd'hui (%s) : ignoré pour la planification",
                  MARQUEUR_COPIE_DISTANTE, instant.date().isoformat(), aujourd_hui.isoformat())
        return None
    _oublier(dossier)
    return instant.date()


def lire_echec(dossier: Path, maintenant: datetime) -> Optional[datetime]:
    """Instant UTC du dernier échec persisté, s'il est d'aujourd'hui ; None
    s'il manque, est illisible, est daté de plus de 60 s dans le futur
    (horloge reculée, fichier restauré : avertissement) ou d'un jour UTC
    précédent (fichier retiré : le nouvel essai ne vaut que jusqu'à minuit)."""
    maintenant = _utc(maintenant)
    chemin = Path(dossier) / MARQUEUR_ECHEC
    try:
        texte = chemin.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as erreur:
        logger.warning("Marqueur %s illisible (%s) : ignoré", chemin.name, type(erreur).__name__)
        return None
    instant = _instant(texte)
    if instant is None:
        logger.warning("Marqueur %s invalide : ignoré", chemin.name)
        return None
    if instant > maintenant + timedelta(seconds=AVANCE_ECHEC_TOLEREE_S):
        logger.warning("Marqueur %s daté de %s, après maintenant (%s) : ignoré", chemin.name,
                       instant.strftime(FORMAT_INSTANT), maintenant.strftime(FORMAT_INSTANT))
        return None
    if instant.date() < maintenant.date():
        logger.info("Marqueur %s d'un jour précédent (%s) : retiré", chemin.name, instant.date().isoformat())
        retirer_echec(dossier)
        return None
    return instant


def ecrire_echec(dossier: Path, instant: datetime) -> None:
    """Persiste l'échec (atomique) ; une erreur est journalisée, jamais levée."""
    try:
        ecrire_atomique_0600(Path(dossier) / MARQUEUR_ECHEC,
                             (_utc(instant).strftime(FORMAT_INSTANT) + "\n").encode("ascii"))
    except OSError as erreur:
        logger.error("Marqueur %s non écrit (%s) : le nouvel essai reste prévu ; après un redémarrage, la boucle "
                     "s'appuierait sur un échec plus ancien encore présent, ou relancerait aussitôt",
                     MARQUEUR_ECHEC, type(erreur).__name__)


def retirer_echec(dossier: Path) -> None:
    try:
        (Path(dossier) / MARQUEUR_ECHEC).unlink(missing_ok=True)
    except OSError as erreur:
        logger.error("Marqueur %s non retiré (%s) : sans effet tant que le marqueur de copie distante est du "
                     "jour, ignoré puis retiré au premier démarrage d'un jour suivant", MARQUEUR_ECHEC,
                     type(erreur).__name__)


def marqueur_de_ce_job(dossier: Path, lance_a: datetime, fin: datetime) -> Optional[datetime]:
    """`instant` du marqueur s'il a été écrit par le job lancé à `lance_a`
    (le job prend son instant après son lancement ; tronqué à la seconde
    comme lui), et pas daté après `fin` + 60 s ; sinon None."""
    instant = lire_marqueur(dossier)
    if instant is None or instant < _utc(lance_a).replace(microsecond=0):
        return None
    if instant > _utc(fin) + timedelta(seconds=AVANCE_ECHEC_TOLEREE_S):
        return None
    return instant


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
    """Tours successifs ; `tours` borne la boucle (tests). Réussite et échec
    sont relus des marqueurs du dossier (redémarrage sans perte d'état)."""
    debut = _utc(horloge())
    reussie_le = reussie_le_selon_marqueur(dossier, debut.date())
    echec_le: Optional[datetime] = None
    if reussie_le == debut.date():
        retirer_echec(dossier)
    else:
        echec_le = lire_echec(dossier, debut)
    logger.info("Sauvegarde quotidienne à %02d h UTC ; dernière copie distante vérifiée : %s ; dernier échec : %s",
                heure, reussie_le.isoformat() if reussie_le else "aucune",
                echec_le.strftime(FORMAT_INSTANT) if echec_le else "aucun")
    n = 0
    while tours is None or n < tours:
        n += 1
        battre()
        maintenant = _utc(horloge())
        # Relu à chaque tour (lecture locale) : une passe manuelle faite
        # pendant l'attente d'un nouvel essai compte aussitôt.
        reussie_le = reussie_le_selon_marqueur(dossier, maintenant.date())
        if reussie_le == maintenant.date() and echec_le is not None:
            logger.info("Copie distante du %s vérifiée (marqueur %s) : nouvel essai annulé, prochaine sauvegarde "
                        "demain à %02d h UTC", reussie_le.isoformat(), MARQUEUR_COPIE_DISTANTE, heure)
            echec_le = None
            retirer_echec(dossier)
        action = prochaine_action(maintenant, reussie_le, heure, echec_le, reessai_s)
        if action.lancer:
            logger.info("Sauvegarde du %s lancée", maintenant.date().isoformat())
            try:
                code = lancer()
            except Exception:  # noqa: BLE001 — la boucle ne s'arrête jamais sur un échec
                logger.exception("Job de sauvegarde impossible à lancer")
                code = -1
            # Le marqueur écrit par CE job décide, quel que soit le code
            # (correctif P13) ; minuit peut être passé pendant le job.
            fin = _utc(horloge())
            instant = marqueur_de_ce_job(dossier, maintenant, fin)
            if instant is not None:
                reussie_le, echec_le = instant.date(), None
                retirer_echec(dossier)
                if code == 0:
                    logger.info("Sauvegarde du %s réussie (copie distante vérifiée) ; prochaine le %s à %02d h UTC",
                                instant.date().isoformat(), (instant.date() + timedelta(days=1)).isoformat(), heure)
                else:
                    logger.error("Job en échec (code %s) après la copie distante vérifiée de sa sauvegarde du %s "
                                 "(rattrapage ou rétention) : pas de nouveau dump, prochaine le %s à %02d h UTC",
                                 code, instant.date().isoformat(), (instant.date() + timedelta(days=1)).isoformat(),
                                 heure)
            else:
                echec_le = fin
                ecrire_echec(dossier, fin)
                if code == 0:
                    logger.error("Job terminé (code 0) sans marqueur %s écrit par lui : compté comme un échec",
                                 MARQUEUR_COPIE_DISTANTE)
                logger.error("Sauvegarde en échec (code %s), aucune copie distante vérifiée par ce job ; nouvel "
                             "essai dans %.0f s, jusqu'à minuit UTC", code, reessai_s)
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
