"""Story 7.2-B2b : battement de cœur des boucles et healthcheck
(app/jobs/battement.py). Le fichier est temporaire (conftest,
BATTEMENT_FICHIER)."""

from datetime import datetime, timezone

import pytest

from app.jobs import battement, cotes_instantanees, pronostics_ml, scheduler


def test_battre_ecrit_l_heure_et_le_healthcheck_la_lit():
    battement.battre(horloge=lambda: 1000.0)
    assert battement.chemin().read_text(encoding="ascii").strip() == "1000.000"
    assert battement.age(horloge=lambda: 1600.0) == pytest.approx(600.0)
    assert battement.frais(600, horloge=lambda: 1600.0)
    assert not battement.frais(600, horloge=lambda: 1600.5)
    assert not battement.chemin().with_name(battement.chemin().name + ".tmp").exists()


def test_healthcheck_code_0_si_frais(capsys):
    battement.battre()
    assert battement.main(["--age-max", "600"]) == 0
    assert "Dernier battement" in capsys.readouterr().out


def test_healthcheck_code_1_si_absent(capsys):
    assert not battement.chemin().exists()
    assert battement.main(["--age-max", "600"]) == 1
    assert "Aucun battement" in capsys.readouterr().out


def test_healthcheck_code_1_si_trop_ancien(monkeypatch):
    battement.battre(horloge=lambda: 0.0)
    assert battement.main(["--age-max", "3600"]) == 1


def test_healthcheck_code_1_si_illisible():
    battement.chemin().write_text("pas un nombre", encoding="ascii")
    assert battement.main(["--age-max", "3600"]) == 1


def test_echec_d_ecriture_n_arrete_pas_la_boucle(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv(battement.VARIABLE_FICHIER, str(tmp_path / "absent" / "battement"))
    battement.battre()  # dossier absent : journalisé, aucune exception
    assert "Battement non écrit" in caplog.text


def test_chemin_par_defaut(monkeypatch):
    monkeypatch.delenv(battement.VARIABLE_FICHIER, raising=False)
    assert battement.chemin().as_posix().endswith("/tmp/battement")


# -- les boucles battent une fois par passe, jamais en attendant `head`

def test_cotes_bat_seulement_quand_la_base_est_a_jour(monkeypatch):
    etats = iter([False, True])
    monkeypatch.setattr(cotes_instantanees, "base_a_jour_sinon_signaler", lambda _r: next(etats))
    monkeypatch.setattr(cotes_instantanees, "prendre_instantanes", lambda *_a, **_k: None)
    vus = []

    def attendre(_s):
        vus.append(battement.chemin().exists())

    cotes_instantanees.boucle(object(), passages=2, attendre=attendre,
                              horloge=lambda: datetime(2026, 12, 27, 12, tzinfo=timezone.utc))
    assert vus == [False, True]


def test_pronostics_bat_seulement_quand_la_base_est_a_jour(monkeypatch):
    etats = iter([False, True])
    monkeypatch.setattr(pronostics_ml, "base_a_jour_sinon_signaler", lambda _r: next(etats))
    vus = []

    def construire(_repo, _jour):
        raise RuntimeError("état indisponible")

    pronostics_ml.boucle(object(), modele=None, passages=2, attendre=lambda _s: vus.append(battement.chemin().exists()),
                         horloge=lambda: datetime(2026, 12, 27, 12, tzinfo=timezone.utc), construire=construire)
    assert vus == [False, True]


def test_ingestion_bat_a_chaque_passe_apres_l_attente_de_head(monkeypatch):
    """Démarrage puis trois passes de la boucle : un battement après chaque
    attente de head (démarrage compris), jamais avant."""
    class Arret(Exception):
        pass

    journal = []
    monkeypatch.setattr(scheduler, "Repository", lambda: object())
    monkeypatch.setattr(scheduler, "attendre_base_a_jour", lambda *_a, **_k: journal.append("head"))
    monkeypatch.setattr(scheduler, "battre", lambda: journal.append("battre"))
    monkeypatch.setattr(scheduler, "maintenant_utc", lambda: datetime(2026, 12, 27, 12, tzinfo=timezone.utc))
    monkeypatch.setattr(scheduler, "run", lambda _r, _j: None)
    monkeypatch.setattr(scheduler, "rafraichir_terrains_du_jour", lambda *_a: None)
    monkeypatch.setattr(scheduler, "predire_courses_a_venir", lambda *_a: None)
    passes = iter(range(3))

    def dormir(_s):
        try:
            next(passes)
        except StopIteration:
            raise Arret from None

    monkeypatch.setattr(scheduler.time, "sleep", dormir)
    with pytest.raises(Arret):
        scheduler.main()
    # Démarrage + 4 passes (la 4e s'arrête au sommeil).
    assert journal == ["head", "battre"] * 5


def test_ingestion_reecrit_le_fichier_a_chaque_passe(monkeypatch):
    """Vrai fichier, horloge injectée : chaque passe réécrit l'heure."""
    class Arret(Exception):
        pass

    instants = iter([100.0, 200.0, 300.0])
    ecrits = []
    vrai_battre = battement.battre

    def battre():
        vrai_battre(horloge=lambda: next(instants))
        ecrits.append(float(battement.chemin().read_text(encoding="ascii")))

    monkeypatch.setattr(scheduler, "Repository", lambda: object())
    monkeypatch.setattr(scheduler, "attendre_base_a_jour", lambda *_a, **_k: None)
    monkeypatch.setattr(scheduler, "battre", battre)
    monkeypatch.setattr(scheduler, "maintenant_utc", lambda: datetime(2026, 12, 27, 12, tzinfo=timezone.utc))
    monkeypatch.setattr(scheduler, "run", lambda _r, _j: None)
    monkeypatch.setattr(scheduler, "rafraichir_terrains_du_jour", lambda *_a: None)
    monkeypatch.setattr(scheduler, "predire_courses_a_venir", lambda *_a: None)
    sommeils = iter(range(1))

    def dormir(_s):
        try:
            next(sommeils)
        except StopIteration:
            raise Arret from None

    monkeypatch.setattr(scheduler.time, "sleep", dormir)
    with pytest.raises(Arret):
        scheduler.main()
    assert ecrits == [100.0, 200.0, 300.0]


@pytest.mark.parametrize("contenu", ["inf", "-inf", "nan"])
def test_battement_non_fini_refuse(contenu):
    battement.chemin().write_text(contenu, encoding="ascii")
    assert battement.age() is None
    assert battement.main(["--age-max", "3600"]) == 1


def test_battement_dans_le_futur_refuse():
    battement.battre(horloge=lambda: 1000.0)
    assert battement.age(horloge=lambda: 1000.0 - 61) is None
    # Dérive tolérée jusqu'à 60 s :
    assert battement.age(horloge=lambda: 1000.0 - 30) == pytest.approx(-30.0)
    assert battement.frais(600, horloge=lambda: 1000.0 - 30)
