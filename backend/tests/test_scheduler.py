"""Déclenchement de l'ingestion quotidienne (app/jobs/scheduler.py)."""

from datetime import date, datetime

import pytest

from app.jobs import scheduler

JOUR = date(2026, 11, 23)


def a(heure, minute=0):
    return datetime(2026, 11, 23, heure, minute)


@pytest.fixture(autouse=True)
def heure_ingestion(monkeypatch):
    monkeypatch.setattr(scheduler, "RUN_HOUR", 6)


def test_pas_avant_l_heure():
    assert not scheduler.ingestion_due(a(5, 59), date(2026, 11, 22), None)


def test_a_l_heure():
    assert scheduler.ingestion_due(a(6), date(2026, 11, 22), None)


def test_rattrapee_au_reveil_apres_l_heure():
    # PC en veille de 5 h à 9 h : l'ingestion part au réveil.
    assert scheduler.ingestion_due(a(9, 12), date(2026, 11, 22), a(5, 0))


def test_une_seule_fois_par_jour():
    assert not scheduler.ingestion_due(a(14), JOUR, a(6))


def test_echec_retente_apres_le_delai():
    hier = date(2026, 11, 22)
    assert not scheduler.ingestion_due(a(6, 14), hier, a(6, 0))
    assert scheduler.ingestion_due(a(6, 15), hier, a(6, 0))


# -- jour de course de Paris, heure de déclenchement UTC (correctif des dates)

def test_jamais_due_le_soir_utc_ou_paris_est_deja_le_lendemain():
    """23:30 UTC le 15 janvier : Paris est le 16, mais l'ingestion du 16 n'est
    due qu'à RUN_HOUR UTC le 16."""
    soir = utc_(2026, 1, 15, 23, 30)
    assert not scheduler.ingestion_due(soir, last_run=date(2026, 1, 15), last_attempt=None)
    assert not scheduler.ingestion_due(utc_(2026, 7, 15, 22, 30), last_run=date(2026, 7, 15), last_attempt=None)


def test_due_a_run_hour_utc_pour_le_jour_de_paris():
    assert not scheduler.ingestion_due(utc_(2026, 1, 16, 5, 59), last_run=date(2026, 1, 15), last_attempt=None)
    assert scheduler.ingestion_due(utc_(2026, 1, 16, 6, 0), last_run=date(2026, 1, 15), last_attempt=None)
    assert not scheduler.ingestion_due(utc_(2026, 1, 16, 6, 0), last_run=date(2026, 1, 16), last_attempt=None)


def test_main_passe_le_jour_de_paris_a_l_ingestion_et_aux_terrains(monkeypatch):
    instants = iter([utc_(2026, 1, 15, 23, 30), utc_(2026, 1, 16, 6, 5)])
    appels = []

    class Arret(Exception):
        pass

    monkeypatch.setattr(scheduler, "Repository", lambda: object())
    monkeypatch.setattr(scheduler, "attendre_base_a_jour", lambda *_a, **_k: None)
    monkeypatch.setattr(scheduler, "maintenant_utc", lambda: next(instants))
    monkeypatch.setattr(scheduler, "run", lambda _r, jour: appels.append(("run", jour)))
    monkeypatch.setattr(scheduler, "rafraichir_terrains_du_jour", lambda _r, jour: appels.append(("terrains", jour)))
    monkeypatch.setattr(scheduler, "predire_courses_a_venir", lambda _r, now: appels.append(("pronostics", now)))

    def dormir(_s):
        raise Arret

    monkeypatch.setattr(scheduler.time, "sleep", dormir)
    with pytest.raises(Arret):
        scheduler.main()
    # Démarrage à 23:30 UTC le 15 : jour de Paris 16 ; puis, à 06:05 UTC le
    # 16, rien à réingérer (déjà fait), terrains du 16.
    assert appels == [("run", date(2026, 1, 16)), ("terrains", date(2026, 1, 16)),
                      ("pronostics", utc_(2026, 1, 16, 6, 5))]


def test_jour_cible_heure_6():
    assert scheduler.jour_cible(utc_(2026, 1, 15, 23, 30)) == date(2026, 1, 15)
    assert scheduler.jour_cible(utc_(2026, 1, 16, 5, 59)) == date(2026, 1, 15)
    assert scheduler.jour_cible(utc_(2026, 1, 16, 6, 0)) == date(2026, 1, 16)


def test_heure_23_part_a_23_h_utc(monkeypatch):
    """RUN_HOUR = 23 : un seuil « jour de Paris à 23 h UTC » ne serait jamais
    atteint (Paris est déjà au lendemain) ; la règle du jour cible part bien
    à 23:00 UTC, pour ce jour UTC."""
    monkeypatch.setattr(scheduler, "RUN_HOUR", 23)
    assert not scheduler.ingestion_due(utc_(2026, 1, 15, 22, 59), date(2026, 1, 14), None)
    assert scheduler.ingestion_due(utc_(2026, 1, 15, 23, 0), date(2026, 1, 14), None)
    assert scheduler.jour_cible(utc_(2026, 1, 15, 23, 0)) == date(2026, 1, 15)
    assert scheduler.ingestion_due(utc_(2026, 7, 15, 23, 0), date(2026, 7, 14), None)


@pytest.mark.parametrize("nuit", [date(2026, 3, 29), date(2026, 10, 25)])
def test_nuits_de_changement_d_heure(nuit):
    """Nuits de changement d'heure : pas due la veille au soir UTC (Paris
    déjà au jour J), due à 6 h UTC le jour J, pour le jour J."""
    from datetime import timedelta

    from app.data.base_donnees import jour_paris

    veille = nuit - timedelta(days=1)
    for heure, minute in ((22, 30), (23, 30)):
        soir = utc_(veille.year, veille.month, veille.day, heure, minute)
        assert not scheduler.ingestion_due(soir, veille, None)
    assert jour_paris(utc_(veille.year, veille.month, veille.day, 23, 30)) == nuit
    matin = utc_(nuit.year, nuit.month, nuit.day, 6, 0)
    assert scheduler.ingestion_due(matin, veille, None)
    assert scheduler.jour_cible(matin) == nuit == jour_paris(matin)


def test_demarrage_avant_l_heure_ne_reingere_pas_la_veille(monkeypatch):
    """Démarrage à 03:00 UTC le 16 : ingestion du jour de Paris (16) ; la
    boucle ne réingère ni le 15 (jour cible avant 6 h) ni le 16 à 6 h."""
    instants = iter([utc_(2026, 1, 16, 3, 0), utc_(2026, 1, 16, 3, 1), utc_(2026, 1, 16, 6, 5)])
    appels = []

    class Arret(Exception):
        pass

    monkeypatch.setattr(scheduler, "Repository", lambda: object())
    monkeypatch.setattr(scheduler, "attendre_base_a_jour", lambda *_a, **_k: None)
    monkeypatch.setattr(scheduler, "maintenant_utc", lambda: next(instants))
    monkeypatch.setattr(scheduler, "run", lambda _r, jour: appels.append(("run", jour)))
    monkeypatch.setattr(scheduler, "rafraichir_terrains_du_jour", lambda _r, jour: None)
    monkeypatch.setattr(scheduler, "predire_courses_a_venir", lambda _r, now: None)
    tours = iter([None])

    def dormir(_s):
        try:
            next(tours)
        except StopIteration:
            raise Arret

    monkeypatch.setattr(scheduler.time, "sleep", dormir)
    with pytest.raises(Arret):
        scheduler.main()
    assert appels == [("run", date(2026, 1, 16))]


def test_boucle_ingere_le_jour_cible(monkeypatch):
    """Démarrage en échec, puis à 06:05 UTC le 16 : la boucle ingère le 16."""
    instants = iter([utc_(2026, 1, 16, 5, 0), utc_(2026, 1, 16, 6, 5)])
    appels = []

    class Arret(Exception):
        pass

    def run(_r, jour):
        appels.append(("run", jour))
        if len(appels) == 1:
            raise RuntimeError("réseau coupé")

    monkeypatch.setattr(scheduler, "Repository", lambda: object())
    monkeypatch.setattr(scheduler, "attendre_base_a_jour", lambda *_a, **_k: None)
    monkeypatch.setattr(scheduler, "maintenant_utc", lambda: next(instants))
    monkeypatch.setattr(scheduler, "run", run)
    monkeypatch.setattr(scheduler, "rafraichir_terrains_du_jour", lambda _r, jour: None)
    monkeypatch.setattr(scheduler, "predire_courses_a_venir", lambda _r, now: None)
    monkeypatch.setattr(scheduler.time, "sleep", lambda _s: (_ for _ in ()).throw(Arret()))
    with pytest.raises(Arret):
        scheduler.main()
    assert appels == [("run", date(2026, 1, 16)), ("run", date(2026, 1, 16))]


def utc_(*args):
    from datetime import timezone
    return datetime(*args, tzinfo=timezone.utc)
