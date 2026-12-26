import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.data import pmu_client

FIXTURES = Path(__file__).parent / "fixtures" / "pmu"


def _load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def no_network(monkeypatch):
    monkeypatch.setattr(pmu_client.time, "sleep", lambda *_: None)


def test_get_programme_filters_to_france_and_maps_discipline(monkeypatch, no_network):
    monkeypatch.setattr(pmu_client, "_get", lambda endpoint: _load("programme_15012022.json"))

    courses = pmu_client.get_programme(pmu_client.date(2022, 1, 15))

    assert len(courses) > 0
    assert all(c.pays == "FRA" for c in courses)
    premiere = next(c for c in courses if c.numero_reunion == 1 and c.numero_course == 1)
    assert premiere.hippodrome == "VINCENNES"
    assert premiere.discipline == "trot"
    assert premiere.discipline_brute == "ATTELE"


def test_get_participants_maps_inedit_and_cote(monkeypatch, no_network):
    monkeypatch.setattr(pmu_client, "_get", lambda endpoint: _load("participants_15012022_R1_C1.json"))

    partants = pmu_client.get_participants(pmu_client.date(2022, 1, 15), 1, 1)

    cheval = next(p for p in partants if p.num_pmu == 1)
    assert cheval.nom == "IDEFIX D'OLMEN"
    assert cheval.inedit is False
    assert cheval.cote_reference == 4.8
    assert cheval.ordre_arrivee == 10


def test_get_historique_matches_itshim_not_first_entry(monkeypatch, no_network):
    monkeypatch.setattr(pmu_client, "_get", lambda endpoint: _load("performances_15012022_R1_C1.json"))

    historique = pmu_client.get_historique(pmu_client.date(2022, 1, 15), 1, 1)

    performances = historique[1]
    assert len(performances) == 5
    # La première course de la fixture liste IDEFIX D'OLMEN en 6e position
    # (itsHim=True) alors que participants[0] est un autre cheval (I LOVE YOU
    # TEK) : si on lisait l'index 0 on récupérerait le résultat du mauvais cheval.
    disqualifications = [p for p in performances if p.incident == "D"]
    assert len(disqualifications) == 3
    places = [p for p in performances if p.rang is not None]
    assert [p.rang for p in places] == [2, 1]


def test_get_historique_normalise_etat_terrain_gazon_et_psf(monkeypatch, no_network):
    # Fixture réelle (ParisLongchamp R1C3 du 18/10/2026, réduite à 3 partants)
    monkeypatch.setattr(pmu_client, "_get", lambda endpoint: _load("performances_18102026_R1_C3.json"))

    historique = pmu_client.get_historique(pmu_client.date(2026, 10, 18), 1, 3)

    assert [p.terrain for p in historique[1]] == ["Souple", "Bon souple", "Bon souple", "Bon souple", "Bon"]
    assert historique[6][-1].terrain == "Standard"


@pytest.mark.parametrize("brut, attendu", [
    ("Bon", "Bon"),
    ("Très souple", "Très souple"),
    ("Très léger", "Très léger"),
    ("Très lourd", "Très lourd"),
    ("PSF Standard", "Standard"),
    ("PSF Lente", "Lent"),
    ("PSF Rapide", "Rapide"),
    ("  bon SOUPLE ", "Bon souple"),
    (None, None),
    ("", None),
])
def test_normaliser_terrain(brut, attendu):
    assert pmu_client.normaliser_terrain(brut) == attendu


def test_normaliser_terrain_libelle_inconnu_renvoie_none_et_journalise(caplog):
    with caplog.at_level("WARNING", logger=pmu_client.__name__):
        assert pmu_client.normaliser_terrain("Gelé") is None
    assert "Gelé" in caplog.text


def test_normaliser_terrain_couvre_toutes_les_cles_du_moteur():
    from app.engine.constants import TERRAIN_COEFFICIENTS_GRASS, TERRAIN_COEFFICIENTS_PSF

    for label in TERRAIN_COEFFICIENTS_GRASS:
        assert pmu_client.normaliser_terrain(label) == label
    for label in TERRAIN_COEFFICIENTS_PSF:
        assert pmu_client.normaliser_terrain(f"PSF {label}") == label


def test_get_programme_lit_le_terrain_du_jour_au_penetrometre(monkeypatch, no_network):
    # Fixture réelle du 18/10/2026 réduite : ParisLongchamp C1-C2 (gazon
    # mesuré "Bon souple") et une course de trot (pas de pénétromètre).
    monkeypatch.setattr(pmu_client, "_get", lambda endpoint: _load("programme_18102026.json"))

    courses = pmu_client.get_programme(pmu_client.date(2026, 10, 18))

    terrains = {(c.numero_reunion, c.numero_course): c.terrain for c in courses}
    assert terrains == {(1, 1): "Bon souple", (1, 2): "Bon souple", (4, 1): None}


def test_normaliser_terrain_psf_sans_etat_est_silencieux(caplog):
    # La veille, une piste en sable fibré est annoncée "PSF" sans état
    # mesuré : c'est une mesure à venir, pas un libellé inconnu.
    with caplog.at_level("WARNING", logger=pmu_client.__name__):
        assert pmu_client.normaliser_terrain("PSF") is None
    assert caplog.text == ""


def test_get_historique_non_place_sans_rang_impute_au_milieu_de_la_zone_non_placee(monkeypatch, no_network):
    monkeypatch.setattr(pmu_client, "_get", lambda endpoint: _load("performances_15012022_R1_C1.json"))

    historique = pmu_client.get_historique(pmu_client.date(2022, 1, 15), 1, 1)

    # Places 1-5 affichées : zone non placée = 6..partants, milieu arrondi
    # vers le haut (le plus prudent) -> 16 partants : 11 ; 14 : 10 ; 15 : 11.
    imputes = {num: [(p.nb_participants, p.rang) for p in perfs if p.rang_impute]
               for num, perfs in historique.items()}
    assert imputes[9] == [(16, 11)]
    assert sorted(imputes[10]) == [(14, 10), (14, 10), (15, 11)]
    assert imputes[12] == [(14, 10)]
    assert all(not p.rang_impute for p in historique[1] if p.rang is not None and p.incident is None)


def _course_passee(nb_participants, places_affichees, ma_place):
    autres = [{"itsHim": False, "place": {"place": n, "statusArrivee": "PLACE"}} for n in places_affichees]
    moi = {"itsHim": True, "place": ma_place}
    return {"participants": [{"numPmu": 1, "coursesCourues": [
        {"date": 1767225600000, "hippodrome": "X", "discipline": "PLAT",
         "nbParticipants": nb_participants, "participants": autres + [moi]},
    ]}]}


@pytest.mark.parametrize("nb_participants, places_affichees, attendu", [
    (12, [], 7),          # aucune place affichée : zone 1..12
    (6, [1, 2, 3, 4, 5], 6),  # seule place restante
    (None, [1, 2, 3], None),  # partants inconnus : pas d'imputation
])
def test_get_historique_non_place_cas_limites(monkeypatch, no_network, nb_participants, places_affichees, attendu):
    data = _course_passee(nb_participants, places_affichees, {"statusArrivee": "NON_PLACE"})
    monkeypatch.setattr(pmu_client, "_get", lambda endpoint: data)

    perf = pmu_client.get_historique(pmu_client.date(2026, 1, 1), 1, 1)[1][0]

    assert perf.rang == attendu
    assert perf.rang_impute is (attendu is not None)


def test_get_historique_non_place_avec_rang_connu_n_est_pas_impute(monkeypatch, no_network):
    data = _course_passee(16, [1, 2, 3, 4, 5], {"place": 9, "statusArrivee": "NON_PLACE"})
    monkeypatch.setattr(pmu_client, "_get", lambda endpoint: data)

    perf = pmu_client.get_historique(pmu_client.date(2026, 1, 1), 1, 1)[1][0]

    assert (perf.rang, perf.rang_impute) == (9, False)


# Statuts relevés sur 6 014 arrivées réelles (courses des 18-19/10/2026).
@pytest.mark.parametrize("status, raw, incident", [
    ("DISQUALIFIE_POUR_ALLURE_IRREGULIERE", "AI", "D"),
    ("DISQUALIFIE_POTEAU_GALOP", "PG", "D"),
    ("DISTANCE", "DX", "D"),
    ("ARRETE", "AR", "A"),
    ("TOMBE", "TB", "T"),
    ("TOMBE", "TJ", "U"),
    ("DISQUALIFIE", None, "D"),
])
def test_get_historique_traduit_les_statuts_d_arrivee_en_incidents(monkeypatch, no_network, status, raw, incident):
    data = _course_passee(14, [1, 2, 3, 4, 5], {"statusArrivee": status, "rawValue": raw})
    monkeypatch.setattr(pmu_client, "_get", lambda endpoint: data)

    perf = pmu_client.get_historique(pmu_client.date(2026, 1, 1), 1, 1)[1][0]

    assert (perf.incident, perf.rang, perf.rang_impute) == (incident, None, False)


def test_get_historique_statut_sans_rang_inconnu_est_journalise(monkeypatch, no_network, caplog):
    data = _course_passee(14, [1, 2, 3, 4, 5], {"statusArrivee": "NOUVEAU_STATUT", "rawValue": "NS"})
    monkeypatch.setattr(pmu_client, "_get", lambda endpoint: data)

    with caplog.at_level("WARNING", logger=pmu_client.__name__):
        perf = pmu_client.get_historique(pmu_client.date(2026, 1, 1), 1, 1)[1][0]

    assert (perf.incident, perf.rang) == (None, None)
    assert "NOUVEAU_STATUT" in caplog.text


@pytest.fixture
def fuseau_paris(monkeypatch):
    """Fuseau local forcé hors UTC quand la plateforme le permet (pas de
    tzset sous Windows) : une conversion en heure locale donnerait alors
    une autre heure que l'UTC attendu."""
    import time
    if not hasattr(time, "tzset"):
        yield
        return
    monkeypatch.setenv("TZ", "Europe/Paris")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_get_participants_horodate_les_cotes_en_utc(monkeypatch, no_network, fuseau_paris):
    monkeypatch.setattr(pmu_client, "_get", lambda endpoint: _load("participants_15012022_R1_C1.json"))

    partants = pmu_client.get_participants(pmu_client.date(2022, 1, 15), 1, 1)

    cheval = next(p for p in partants if p.num_pmu == 1)
    # dateRapport 1642249685000 / 1642251809000 (epoch ms) : instant UTC
    # conscient, indépendant du fuseau de la machine (story 7.2-C).
    assert cheval.cote_reference_le == datetime(2022, 1, 15, 12, 28, 5, tzinfo=timezone.utc)
    assert cheval.cote_direct_le == datetime(2022, 1, 15, 13, 3, 29, tzinfo=timezone.utc)
    assert cheval.cote_reference_le.utcoffset().total_seconds() == 0
    assert cheval.cote_direct_le.utcoffset().total_seconds() == 0


def test_get_programme_heure_de_depart_en_utc(monkeypatch, no_network, fuseau_paris):
    monkeypatch.setattr(pmu_client, "_get", lambda endpoint: _load("programme_15012022.json"))

    courses = pmu_client.get_programme(pmu_client.date(2022, 1, 15))

    premiere = next(c for c in courses if c.numero_reunion == 1 and c.numero_course == 1)
    # heureDepart 1642251660000 : 13 h 01 UTC (14 h 01 à Paris).
    assert premiere.heure_depart == datetime(2022, 1, 15, 13, 1, tzinfo=timezone.utc)
    assert premiere.heure_depart.utcoffset().total_seconds() == 0


# Fuseau de Paris pour un processus fils : nom IANA sous POSIX ; sous
# Windows, le CRT ne lit que la forme POSIX courte. CET-1CEST n'a pas de
# règles de changement d'heure (le CRT applique celles des États-Unis) : il
# ne vaut que pour l'instant d'hiver testé ici (15 janvier).
TZ_PARIS = "CET-1CEST" if os.name == "nt" else "Europe/Paris"
ZONEINFO_PARIS = Path("/usr/share/zoneinfo/Europe/Paris")
DOSSIER_BACKEND = Path(__file__).resolve().parents[1]
_SCRIPT_FUSEAU = """
import json, sys
from datetime import datetime
from app.data import pmu_client
ms = 1642251660000
print(json.dumps({
    "locale": datetime.fromtimestamp(ms / 1000).isoformat(),
    "instant": pmu_client._epoch_ms_to_instant(ms).isoformat(),
}))
"""


@pytest.mark.skipif(os.name != "nt" and not ZONEINFO_PARIS.exists(),
                    reason="tzdata absent (/usr/share/zoneinfo/Europe/Paris) : TZ retomberait sur UTC")
def test_epoch_pmu_sur_une_machine_a_paris_meme_instant_utc():
    """Processus lancé avec TZ=Paris (vrai sur toute plateforme, sans
    time.tzset) : le même instant UTC conscient que sur une machine en UTC."""
    # Le fils importe `app` depuis le dossier backend, quel que soit le
    # dossier courant de pytest.
    chemin = os.pathsep.join(filter(None, [str(DOSSIER_BACKEND), os.environ.get("PYTHONPATH")]))
    env = dict(os.environ, TZ=TZ_PARIS, PYTHONPATH=chemin)
    sortie = subprocess.run(
        [sys.executable, "-c", _SCRIPT_FUSEAU], env=env, capture_output=True, text=True, check=True,
        cwd=DOSSIER_BACKEND,
    ).stdout
    resultat = json.loads(sortie.strip().splitlines()[-1])
    # Le fuseau s'applique bien au processus : l'heure locale naïve est celle de Paris.
    assert resultat["locale"] == "2022-01-15T14:01:00"
    assert resultat["instant"] == "2022-01-15T13:01:00+00:00"


@pytest.mark.parametrize("brut", ["1642249685000", True, None, [1642249685000]])
def test_horodatage_non_numerique_ignore(brut):
    assert pmu_client._epoch_ms_to_instant(brut) is None


def test_heure_de_depart_non_numerique_n_interrompt_pas_le_programme(monkeypatch, no_network):
    programme = _load("programme_15012022.json")
    programme["programme"]["reunions"][0]["courses"][0]["heureDepart"] = "13:01"
    monkeypatch.setattr(pmu_client, "_get", lambda endpoint: programme)

    courses = pmu_client.get_programme(pmu_client.date(2022, 1, 15))

    premiere = next(c for c in courses if c.numero_reunion == 1 and c.numero_course == 1)
    assert premiere.heure_depart is None
    assert any(c.heure_depart is not None for c in courses)


def test_get_participants_sans_rapport_horodatage_absent(monkeypatch, no_network):
    monkeypatch.setattr(pmu_client, "_get", lambda endpoint: {"participants": [{"numPmu": 1, "nom": "X"}]})

    [cheval] = pmu_client.get_participants(pmu_client.date(2022, 1, 15), 1, 1)

    assert (cheval.cote_reference_le, cheval.cote_direct_le) == (None, None)
