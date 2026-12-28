"""Correctif des dates civiles : jour de course = date civile à Paris.

Une ligne de la matrice I/O de la spec (_bmad-output/implementation-artifacts/
spec-fix-dates-civiles-paris.md) par test. Les aides `date_paris` et
`jour_paris` ne dépendent pas du fuseau du processus : leurs tests n'en
changent pas. La conversion des époques PMU (`_epoch_ms_to_date`) est aussi
vérifiée sous d'autres fuseaux : dans le processus par `time.tzset` (absent
sous Windows : ignoré, avec la raison), et dans un processus fils lancé avec
`TZ` (toute plateforme), où l'ancienne conversion locale échoue."""

import json
import os
import re
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.data import base_donnees, pmu_client
from app.data.base_donnees import PARIS, date_paris, jour_paris
from app.jobs import predict, scheduler

PARIS_TEST = ZoneInfo("Europe/Paris")
DOSSIER_BACKEND = Path(__file__).resolve().parents[1]

# Minuit à Paris des jours de la matrice : hiver, été, et les deux jours de
# changement d'heure de 2026.
JOURS = [date(2026, 1, 15), date(2026, 7, 15), date(2026, 3, 29), date(2026, 10, 25)]


def minuit_paris_ms(jour: date) -> int:
    return int(datetime(jour.year, jour.month, jour.day, tzinfo=PARIS_TEST).timestamp() * 1000)


def test_paris_est_europe_paris():
    assert PARIS == PARIS_TEST


def test_minuits_de_la_matrice_sont_la_veille_en_utc():
    """Garde du jeu d'essai : en UTC, chaque époque tombe la veille (c'est ce
    qui faisait dater la veille dans un conteneur en UTC)."""
    for jour in JOURS:
        instant = datetime.fromtimestamp(minuit_paris_ms(jour) / 1000, tz=timezone.utc)
        assert instant.date() == jour - timedelta(days=1)
    assert datetime.fromtimestamp(minuit_paris_ms(date(2026, 3, 29)) / 1000, tz=timezone.utc).hour == 23
    assert datetime.fromtimestamp(minuit_paris_ms(date(2026, 10, 25)) / 1000, tz=timezone.utc).hour == 22


@pytest.mark.parametrize("jour", JOURS, ids=lambda j: j.isoformat())
def test_date_paris_d_un_minuit_de_paris(jour):
    assert date_paris(minuit_paris_ms(jour)) == jour
    assert date_paris(float(minuit_paris_ms(jour))) == jour


@pytest.mark.parametrize("jour", JOURS, ids=lambda j: j.isoformat())
def test_epoch_pmu_date_de_paris(jour):
    assert pmu_client._epoch_ms_to_date(minuit_paris_ms(jour)) == jour


def test_juste_avant_minuit_a_paris_reste_la_veille():
    assert date_paris(minuit_paris_ms(date(2026, 1, 15)) - 1) == date(2026, 1, 14)


@pytest.mark.parametrize("brut", [None, True, False, "1768431600000", [1768431600000], float("nan"),
                                  float("inf"), float("-inf"), 10 ** 30, -10 ** 30, 1e300])
def test_date_paris_refuse_ce_qui_n_est_pas_un_nombre(brut):
    assert date_paris(brut) is None
    assert pmu_client._epoch_ms_to_date(brut) is None


@pytest.mark.parametrize("instant, attendu", [
    (datetime(2026, 1, 15, 23, 30, tzinfo=timezone.utc), date(2026, 1, 16)),
    (datetime(2026, 7, 15, 22, 30, tzinfo=timezone.utc), date(2026, 7, 16)),
    (datetime(2026, 1, 15, 22, 59, tzinfo=timezone.utc), date(2026, 1, 15)),
    (datetime(2026, 7, 15, 21, 59, tzinfo=timezone.utc), date(2026, 7, 15)),
    # Naïf : lu comme UTC.
    (datetime(2026, 1, 15, 23, 30), date(2026, 1, 16)),
    # Conscient hors UTC : converti.
    (datetime(2026, 1, 16, 8, 0, tzinfo=timezone(timedelta(hours=10))), date(2026, 1, 15)),
], ids=["soir_utc_hiver", "soir_utc_ete", "avant_minuit_hiver", "avant_minuit_ete", "naif", "decalage_10h"])
def test_jour_paris(instant, attendu):
    assert jour_paris(instant) == attendu


def test_jour_paris_sans_argument_est_maintenant(monkeypatch):
    monkeypatch.setattr(base_donnees, "maintenant_utc", lambda: datetime(2026, 1, 15, 23, 30, tzinfo=timezone.utc))
    assert jour_paris() == date(2026, 1, 16)


# -- fuseau du processus

@pytest.fixture(params=["UTC", "Pacific/Auckland"])
def fuseau_du_processus(request):
    if not hasattr(time, "tzset"):
        pytest.skip("time.tzset indisponible (Windows) : couvert par le processus fils lancé avec TZ")
    avant = os.environ.get("TZ")
    os.environ["TZ"] = request.param
    time.tzset()
    try:
        yield request.param
    finally:
        # Seul TZ est remis en état (pas les autres monkeypatch du test).
        if avant is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = avant
        time.tzset()


@pytest.mark.parametrize("jour", JOURS, ids=lambda j: j.isoformat())
def test_epoch_pmu_independant_du_fuseau_du_processus(fuseau_du_processus, jour):
    assert pmu_client._epoch_ms_to_date(minuit_paris_ms(jour)) == jour
    assert jour_paris(datetime(2026, 1, 15, 23, 30, tzinfo=timezone.utc)) == date(2026, 1, 16)


# Sous Windows, le CRT ne lit que la forme POSIX courte de TZ (noms de trois
# lettres, sans les règles de changement d'heure de la Nouvelle-Zélande).
FUSEAUX_FILS = {
    "UTC": "UTC0" if os.name == "nt" else "UTC",
    "Auckland": "NZS-12" if os.name == "nt" else "Pacific/Auckland",
}
_SCRIPT = """
import json, sys
from datetime import datetime
from app.data import pmu_client
ms = [int(x) for x in sys.argv[1:]]
print(json.dumps({
    "decalage_local_h": datetime.fromtimestamp(ms[0] / 1000).astimezone().utcoffset().total_seconds() / 3600,
    "dates": [pmu_client._epoch_ms_to_date(m).isoformat() for m in ms],
}))
"""


@pytest.mark.parametrize("fuseau", sorted(FUSEAUX_FILS))
def test_epoch_pmu_dans_un_processus_a_un_autre_fuseau(fuseau):
    """Processus fils lancé avec TZ (vrai sur toute plateforme) : la date de
    Paris, quel que soit le fuseau de la machine. L'ancienne conversion
    (fuseau local) donnait la veille sous UTC."""
    chemin = os.pathsep.join(filter(None, [str(DOSSIER_BACKEND), os.environ.get("PYTHONPATH")]))
    env = dict(os.environ, TZ=FUSEAUX_FILS[fuseau], PYTHONPATH=chemin)
    sortie = subprocess.run(
        [sys.executable, "-c", _SCRIPT, *(str(minuit_paris_ms(j)) for j in JOURS)],
        env=env, capture_output=True, text=True, check=True, cwd=DOSSIER_BACKEND,
    ).stdout
    resultat = json.loads(sortie.strip().splitlines()[-1])
    # Le fuseau s'applique bien au fils.
    assert resultat["decalage_local_h"] == (0 if fuseau == "UTC" else pytest.approx(12, abs=1))
    assert resultat["dates"] == [j.isoformat() for j in JOURS]


# -- jour de course des jobs

@pytest.mark.parametrize("instant, attendu", [
    # 2026-03-29 : CET (UTC+1) jusqu'à 01:00 UTC, puis CEST (UTC+2).
    (datetime(2026, 3, 28, 22, 59, tzinfo=timezone.utc), date(2026, 3, 28)),
    (datetime(2026, 3, 28, 23, 0, tzinfo=timezone.utc), date(2026, 3, 29)),
    (datetime(2026, 3, 29, 1, 30, tzinfo=timezone.utc), date(2026, 3, 29)),
    (datetime(2026, 3, 29, 21, 59, tzinfo=timezone.utc), date(2026, 3, 29)),
    (datetime(2026, 3, 29, 22, 0, tzinfo=timezone.utc), date(2026, 3, 30)),
    # 2026-10-25 : CEST jusqu'à 01:00 UTC, puis CET.
    (datetime(2026, 10, 24, 21, 59, tzinfo=timezone.utc), date(2026, 10, 24)),
    (datetime(2026, 10, 24, 22, 0, tzinfo=timezone.utc), date(2026, 10, 25)),
    (datetime(2026, 10, 25, 1, 30, tzinfo=timezone.utc), date(2026, 10, 25)),
    (datetime(2026, 10, 25, 22, 59, tzinfo=timezone.utc), date(2026, 10, 25)),
    (datetime(2026, 10, 25, 23, 0, tzinfo=timezone.utc), date(2026, 10, 26)),
])
def test_jour_paris_nuits_de_changement_d_heure(instant, attendu):
    assert jour_paris(instant) == attendu


def test_scheduler_ingere_le_jour_de_paris_a_l_heure_utc(monkeypatch):
    """Jour ingéré par la boucle : date UTC de `now - RUN_HOUR`, soit le jour
    de Paris à partir de RUN_HOUR UTC ; jamais dû le soir UTC où Paris est
    déjà le lendemain (voir aussi test_scheduler.py)."""
    monkeypatch.setattr(scheduler, "RUN_HOUR", 6)
    soir = datetime(2026, 1, 15, 23, 30, tzinfo=timezone.utc)
    assert not scheduler.ingestion_due(soir, last_run=date(2026, 1, 15), last_attempt=None)
    matin = datetime(2026, 1, 16, 6, 0, tzinfo=timezone.utc)
    assert scheduler.ingestion_due(matin, last_run=date(2026, 1, 15), last_attempt=None)
    assert scheduler.jour_cible(matin) == jour_paris(matin) == date(2026, 1, 16)
    assert not scheduler.ingestion_due(matin, last_run=date(2026, 1, 16), last_attempt=None)
    # Avant RUN_HOUR, le jour cible est encore la veille.
    assert scheduler.jour_cible(datetime(2026, 1, 16, 5, 59, tzinfo=timezone.utc)) == date(2026, 1, 15)


def test_predire_courses_a_venir_lit_le_programme_du_jour_de_paris():
    class Depot:
        jours = []

        def list_courses_for_date(self, jour):
            self.jours.append(jour)
            return []

    depot = Depot()
    predict.predire_courses_a_venir(depot, datetime(2026, 7, 15, 22, 30, tzinfo=timezone.utc))
    assert depot.jours == [date(2026, 7, 16)]


# -- garde de l'arbre : aucun jour de course pris au jour de la machine ou UTC

# Jour courant pris au fuseau de la machine (`date.today()`) ou au jour UTC
# d'un instant (`….date()` sur maintenant, now, maintenant_utc()…). Un jour de
# course passe par `jour_paris`. Exceptions sciemment acceptées, par fichier.
MOTIF_JOUR_MACHINE = re.compile(
    r"date\.today\(|datetime\.now\([^)]*\)\.date\(\)|datetime\.utcnow\(\)\.date\(\)"
    r"|maintenant_utc\(\)\.date\(\)|\b(?:now|maintenant|instant|last_attempt|horloge\(\))\.date\(\)"
)
JOURS_MACHINE_ACCEPTES = {
    # Compteur de quota quotidien de l'API vision (jour UTC), pas un jour de course.
    "app/data/vision_client.py": 1,
    # Rétention des sauvegardes PostgreSQL (story 7.2-B2a) : jour UTC de
    # l'horodatage du fichier, pas un jour de course.
    "app/jobs/sauvegarder_postgresql.py": 2,
    # Planification de la sauvegarde quotidienne (story 7.2-B2b) : jour UTC
    # du job et des marqueurs (correctif P13), pas un jour de course.
    "app/jobs/sauvegarde_quotidienne.py": 15,
}


def test_aucun_jour_de_course_pris_au_jour_de_la_machine_ou_utc():
    trouves = {}
    for fichier in sorted((DOSSIER_BACKEND / "app").rglob("*.py")):
        n = len(MOTIF_JOUR_MACHINE.findall(fichier.read_text(encoding="utf-8")))
        if n:
            trouves[fichier.relative_to(DOSSIER_BACKEND).as_posix()] = n
    assert trouves == JOURS_MACHINE_ACCEPTES


def test_le_motif_de_la_garde_reconnait_les_formes_interdites():
    for ligne in ("date.today()", "datetime.now().date()", "datetime.now(timezone.utc).date()",
                  "maintenant_utc().date()", "now.date()", "maintenant.date()"):
        assert MOTIF_JOUR_MACHINE.search(ligne), ligne
    for ligne in ("jour_paris(now)", "paris.date()", "datetime.fromisoformat(s).date"):
        assert not MOTIF_JOUR_MACHINE.search(ligne), ligne


# -- valeurs par défaut des commandes, à un instant tardif en UTC
# 23:30 UTC le 15 janvier : à Paris, c'est déjà le 16.

SOIR_UTC = datetime(2026, 1, 15, 23, 30, tzinfo=timezone.utc)


@pytest.fixture
def soir_utc(monkeypatch):
    monkeypatch.setattr(base_donnees, "maintenant_utc", lambda: SOIR_UTC)


def test_ingest_daily_date_par_defaut_jour_de_paris(soir_utc, monkeypatch):
    from app.jobs import ingest_daily

    appels = []
    monkeypatch.setattr(sys, "argv", ["ingest_daily"])
    monkeypatch.setattr(ingest_daily, "Repository", lambda: object())
    monkeypatch.setattr(ingest_daily, "exiger_base_a_jour", lambda _r: None)
    monkeypatch.setattr(ingest_daily, "run", lambda _r, jour, jours: appels.append((jour, jours)))
    ingest_daily.main()
    assert appels == [(date(2026, 1, 16), 1)]


def test_rebuild_historique_veille_du_jour_de_paris(soir_utc):
    from app.jobs import rebuild_historique

    # Veille de Paris : le 15 ; le 14 est accepté, le 15 refusé.
    args = rebuild_historique.parse_args(["--date-debut", "2026-01-10", "--date-fin", "2026-01-14"])
    assert args.date_fin == date(2026, 1, 14)
    with pytest.raises(SystemExit):
        rebuild_historique.parse_args(["--date-debut", "2026-01-10", "--date-fin", "2026-01-15"])


def test_bilan_pronostics_fin_par_defaut_veille_du_jour_de_paris(soir_utc, monkeypatch):
    from app.jobs import bilan_pronostics

    class Periode(Exception):
        pass

    def calculer(_r, debut, fin):
        raise Periode((debut, fin))

    monkeypatch.setattr(bilan_pronostics, "Repository", lambda: object())
    monkeypatch.setattr(bilan_pronostics, "exiger_base_a_jour", lambda _r: None)
    monkeypatch.setattr(bilan_pronostics, "calculer", calculer)
    with pytest.raises(Periode) as periode:
        bilan_pronostics.main(["--jours", "1"])
    assert periode.value.args[0] == (date(2026, 1, 15), date(2026, 1, 15))
