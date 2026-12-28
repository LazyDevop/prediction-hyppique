"""Story 7.2-B2b : boucle de la sauvegarde quotidienne
(app/jobs/sauvegarde_quotidienne.py). Horloge et job factices : aucun
PostgreSQL, aucun sous-processus réel sauf le test de `lancer_job`."""

import sys
from datetime import date, datetime, timedelta, timezone

import pytest

from app.jobs import battement
from app.jobs import sauvegarde_quotidienne as sq

HEURE = 2
JOUR = date(2026, 12, 27)


def utc(jour: date, heure: int, minute: int = 0) -> datetime:
    return datetime(jour.year, jour.month, jour.day, heure, minute, tzinfo=timezone.utc)


DEMAIN_2H = utc(JOUR + timedelta(days=1), HEURE)


# -- prochaine_action : chaque ligne de la matrice

def test_avant_l_heure_attend_l_heure_du_jour():
    assert sq.prochaine_action(utc(JOUR, 1, 30), JOUR - timedelta(days=1), HEURE) == sq.Action(False, utc(JOUR, 2))


def test_sauvegarde_due_a_2h10_sans_passe_du_jour():
    assert sq.prochaine_action(utc(JOUR, 2, 10), JOUR - timedelta(days=1), HEURE) == sq.Action(True)


def test_a_l_heure_exacte():
    assert sq.prochaine_action(utc(JOUR, 2), None, HEURE).lancer


def test_redemarrage_tardif_rattrape_aussitot():
    assert sq.prochaine_action(utc(JOUR, 15), JOUR - timedelta(days=3), HEURE) == sq.Action(True)


def test_premier_demarrage_sans_aucune_sauvegarde_apres_l_heure():
    assert sq.prochaine_action(utc(JOUR, 15), None, HEURE).lancer


def test_deja_faite_attend_demain():
    assert sq.prochaine_action(utc(JOUR, 15), JOUR, HEURE) == sq.Action(False, DEMAIN_2H)
    # Même avant l'heure (sauvegarde du jour déjà faite, heure changée) :
    assert sq.prochaine_action(utc(JOUR, 0, 30), JOUR, HEURE) == sq.Action(False, DEMAIN_2H)


def test_echec_nouvel_essai_une_heure_apres():
    echec = utc(JOUR, 2, 15)
    assert sq.prochaine_action(utc(JOUR, 2, 20), None, HEURE, echec, 3600) == sq.Action(False, utc(JOUR, 3, 15))
    assert sq.prochaine_action(utc(JOUR, 3, 15), None, HEURE, echec, 3600) == sq.Action(True)


def test_echec_du_soir_pas_de_nouvel_essai_apres_minuit():
    echec = utc(JOUR, 23, 30)
    assert sq.prochaine_action(utc(JOUR, 23, 40), None, HEURE, echec, 3600) == sq.Action(
        False, utc(JOUR + timedelta(days=1), 0))
    # Le lendemain à 00:30 : heure normale, pas le nouvel essai de la veille.
    assert sq.prochaine_action(utc(JOUR + timedelta(days=1), 0, 30), None, HEURE, echec, 3600) == sq.Action(
        False, DEMAIN_2H)


def test_echec_de_la_veille_ignore():
    echec = utc(JOUR - timedelta(days=1), 22)
    assert sq.prochaine_action(utc(JOUR, 2, 5), None, HEURE, echec, 3600).lancer


def test_heure_naive_lue_en_utc():
    assert sq.prochaine_action(datetime(2026, 12, 27, 2, 10), None, HEURE).lancer


def test_derniere_reussite_lit_les_manifestes_locaux():
    noms = ["prediction_20261225T020001Z.json", "prediction_20261225T020001Z.dump.age",
            "prediction_20261227T020001Z.dump.age",  # dump sans manifeste : pas une réussite
            "prediction_20261226T020001Z.json.partiel", ".sauvegarde.verrou", "autre.json"]
    assert sq.derniere_reussite(noms) == date(2026, 12, 25)
    assert sq.derniere_reussite([]) is None


# -- boucle (horloge et job factices)

class Horloge:
    def __init__(self, debut: datetime):
        self.instant = debut
        self.dormi = []

    def __call__(self) -> datetime:
        return self.instant

    def dormir(self, secondes: float) -> None:
        self.dormi.append(secondes)
        self.instant += timedelta(seconds=secondes)


def test_boucle_lance_a_l_heure_puis_attend_demain(tmp_path):
    horloge = Horloge(utc(JOUR, 1, 58))
    lancements = []

    def lancer():
        lancements.append(horloge())
        horloge.instant += timedelta(minutes=3)
        return 0

    sq.boucle(tmp_path, HEURE, 3600, lancer=lancer, horloge=horloge, dormir=horloge.dormir, tours=200)
    assert lancements == [utc(JOUR, 2)]
    assert all(s <= sq.TRANCHE_S for s in horloge.dormi)
    assert battement.chemin().exists()


def test_boucle_rattrape_au_demarrage_tardif(tmp_path):
    (tmp_path / "prediction_20261226T020001Z.json").write_text("{}", encoding="utf-8")
    horloge = Horloge(utc(JOUR, 15))
    lancements = []
    sq.boucle(tmp_path, HEURE, 3600, lancer=lambda: lancements.append(horloge()) or 0, horloge=horloge,
              dormir=horloge.dormir, tours=3)
    assert lancements == [utc(JOUR, 15)]


def test_boucle_deja_faite_attend_demain(tmp_path):
    (tmp_path / "prediction_20261227T020001Z.json").write_text("{}", encoding="utf-8")
    horloge = Horloge(utc(JOUR, 15))
    lancements = []
    sq.boucle(tmp_path, HEURE, 3600, lancer=lambda: lancements.append(horloge()) or 0, horloge=horloge,
              dormir=horloge.dormir, tours=11 * 60 + 5)  # jusqu'au lendemain 02:0x
    assert lancements == [DEMAIN_2H]


def test_boucle_echec_reessaie_toutes_les_heures_jusqu_a_minuit(tmp_path):
    horloge = Horloge(utc(JOUR, 21, 0))
    lancements = []

    def lancer():
        lancements.append(horloge())
        return 1

    # 21:00 → lendemain 02:00 (5 h) en tranches de 60 s, plus les lancements.
    sq.boucle(tmp_path, HEURE, 3600, lancer=lancer, horloge=horloge, dormir=horloge.dormir, tours=5 * 60 + 10)
    assert lancements == [utc(JOUR, 21), utc(JOUR, 22), utc(JOUR, 23), DEMAIN_2H]


def test_boucle_job_impossible_a_lancer_compte_comme_un_echec(tmp_path):
    horloge = Horloge(utc(JOUR, 3))
    appels = []

    def lancer():
        appels.append(horloge())
        raise OSError("exécutable absent")

    sq.boucle(tmp_path, HEURE, 3600, lancer=lancer, horloge=horloge, dormir=horloge.dormir, tours=5)
    assert appels == [utc(JOUR, 3)]


def test_lancer_job_rend_le_code_et_bat_pendant_le_job(tmp_path):
    code = sq.lancer_job([sys.executable, "-c", "import time, sys; time.sleep(0.5); sys.exit(3)"], tranche_s=0.1)
    assert code == 3
    assert battement.chemin().exists()


@pytest.mark.parametrize("valeur, attendu", [("", 2), ("5", 5), (" 0 ", 0)])
def test_heure_lue_de_l_environnement(monkeypatch, valeur, attendu):
    monkeypatch.setenv(sq.VARIABLE_HEURE, valeur)
    assert sq._entier(sq.VARIABLE_HEURE, sq.HEURE_DEFAUT, 0, 23) == attendu


@pytest.mark.parametrize("variable, valeur", [
    (sq.VARIABLE_HEURE, "24"), (sq.VARIABLE_HEURE, "-1"), (sq.VARIABLE_HEURE, "deux"),
    (sq.VARIABLE_REESSAI, "abc"), (sq.VARIABLE_REESSAI, "30"), (sq.VARIABLE_REESSAI, "90000"),
])
def test_configuration_invalide_refusee(monkeypatch, variable, valeur, caplog):
    monkeypatch.setenv(variable, valeur)
    assert sq.main() == 1
    assert "Configuration refusée" in caplog.text and variable in caplog.text


@pytest.mark.parametrize("valeur, attendu", [("60", 60), ("86400", 86400)])
def test_reessai_bornes_acceptees(monkeypatch, valeur, attendu):
    monkeypatch.setenv(sq.VARIABLE_REESSAI, valeur)
    assert sq._entier(sq.VARIABLE_REESSAI, sq.REESSAI_DEFAUT_S, sq.REESSAI_MIN_S, sq.REESSAI_MAX_S) == attendu


def test_manifeste_date_dans_le_futur_ignore(tmp_path, caplog):
    (tmp_path / "prediction_20261229T020001Z.json").write_text("{}", encoding="utf-8")
    horloge = Horloge(utc(JOUR, 15))
    lancements = []
    sq.boucle(tmp_path, HEURE, 3600, lancer=lambda: lancements.append(horloge()) or 0, horloge=horloge,
              dormir=horloge.dormir, tours=3)
    assert lancements == [utc(JOUR, 15)]
    assert "après aujourd'hui" in caplog.text


# -- arrêt de lancer_job, sans vrai signal (Windows compris)

class FauxProcessus:
    def __init__(self, attentes):
        self.attentes = list(attentes)  # par appel de wait : exception à lever, ou code
        self.signaux = []
        self.tue = False
        self.code = None

    def wait(self, timeout=None):
        effet = self.attentes.pop(0)
        if isinstance(effet, BaseException):
            raise effet
        self.code = effet
        return effet

    def poll(self):
        return self.code

    def send_signal(self, signum):
        self.signaux.append(signum)

    def kill(self):
        self.tue = True


def test_arret_pendant_le_job_envoie_sigint_puis_attend(monkeypatch):
    faux = FauxProcessus([SystemExit(143), -2])
    monkeypatch.setattr(sq.subprocess, "Popen", lambda _c: faux)
    with pytest.raises(SystemExit):
        sq.lancer_job(["job"])
    assert faux.signaux == [sq.signal.SIGINT]
    assert not faux.tue


def test_arret_pendant_le_job_kill_si_sigint_ignore(monkeypatch):
    import subprocess
    faux = FauxProcessus([SystemExit(143), subprocess.TimeoutExpired("job", sq.DELAI_ARRET_JOB_S), -9])
    monkeypatch.setattr(sq.subprocess, "Popen", lambda _c: faux)
    with pytest.raises(SystemExit):
        sq.lancer_job(["job"])
    assert faux.signaux == [sq.signal.SIGINT]
    assert faux.tue


def test_job_termine_aucun_signal(monkeypatch):
    faux = FauxProcessus([0])
    monkeypatch.setattr(sq.subprocess, "Popen", lambda _c: faux)
    assert sq.lancer_job(["job"]) == 0
    assert faux.signaux == [] and not faux.tue


def test_sigterm_leve_systemexit_143():
    with pytest.raises(SystemExit) as erreur:
        sq._arreter_sur_sigterm(sq.signal.SIGTERM, None)
    assert erreur.value.code == 143
