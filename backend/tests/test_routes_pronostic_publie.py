"""Tests de GET /courses/{id}/pronostic-publie : dernier pronostic ML publié
d'une course, une ligne par cas de la matrice I/O du spec
spec-pronostic-publie-visible."""

import atexit
import os
import tempfile
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from conftest import repository_migre
from app.api import deps_droits, routes_courses
from app.data.models import PredictionCheval, PredictionRun
from app.data.pmu_client import CourseInfo, PartantInfo
from app.main import app

client = TestClient(app)

JOUR = date(2026, 11, 29)

CHAMPS_INTERDITS = {
    "probabilite_fondamentale", "value", "mise", "cote", "top2", "top3", "top4",
    "cote_direct", "cote_reference", "cible_minutes", "pris_le", "apercu", "horizons",
}


@pytest.fixture
def repo(monkeypatch):
    fd, path = tempfile.mkstemp(suffix=".db", prefix="test_routes_pronostic_publie_")
    os.close(fd)

    def _cleanup() -> None:
        try:
            os.remove(path)
        except OSError:
            pass

    atexit.register(_cleanup)
    repository = repository_migre(path)
    monkeypatch.setattr(routes_courses, "repository", repository)
    # Palier par défaut (expert) : la route sert l'horizon le plus récent.
    monkeypatch.setattr(deps_droits, "_palier_courant", deps_droits.PALIER_DEFAUT)
    yield repository
    repository.engine.dispose()
    _cleanup()
    atexit.unregister(_cleanup)


def partant(num_pmu, nom):
    return PartantInfo(
        num_pmu=num_pmu, nom=nom, age=5, sexe="M", statut="PARTANT", driver_jockey="J. Dupont",
        entraineur="P. Martin", musique="1a", nombre_courses=10, inedit=False, handicap_poids=None,
        cote_reference=None, cote_direct=None, ordre_arrivee=None, incident=None, raw={},
    )


def creer_course(repo):
    course = repo.upsert_course(CourseInfo(
        date=JOUR, numero_reunion=1, numero_course=4, hippodrome="Vincennes", pays="FRA",
        libelle="Prix Test", discipline="trot", discipline_brute="ATTELE", distance=2700.0,
        allocation=20000.0, corde="gauche", nb_partants_declares=3, arrivee_definitive=False,
        heure_depart=datetime(2026, 11, 29, 14, 0),
    ))
    repo.save_partants(course.id, [partant(1, "Alpha"), partant(2, "Bravo"), partant(3, "Charlie")])
    return course.id


def publier(repo, course_id, horizon, cree_le, probas, manques=(), version="v1"):
    return repo.enregistrer_pronostic_ml(
        course_id, horizon, cree_le,
        [
            {"num_pmu": num, "probabilite": p, "probabilite_fondamentale": p / 2, "cote": 4.5}
            for num, p in probas.items()
        ],
        list(manques), {}, modele_version=version, donnees_le=cree_le,
    )


def ajouter_run(repo, course_id, variante, probas, horizon=None, cree_le=datetime(2026, 11, 29, 13, 0)):
    with Session(repo.engine) as session:
        session.add(PredictionRun(
            course_id=course_id, cree_le=cree_le, variante=variante, horizon=horizon,
            chevaux=[PredictionCheval(num_pmu=n, probabilite=p) for n, p in probas.items()],
        ))
        session.commit()


def cles(objet):
    if isinstance(objet, dict):
        return set(objet) | set().union(*(cles(v) for v in objet.values()))
    if isinstance(objet, list):
        return set().union(set(), *(cles(v) for v in objet))
    return set()


def test_horizon_le_plus_recent_classe_par_probabilite(repo):
    course_id = creer_course(repo)
    publier(repo, course_id, "matin", datetime(2026, 11, 29, 7, 0), {1: 0.5, 2: 0.3, 3: 0.2})
    publier(repo, course_id, "h60", datetime(2026, 11, 29, 13, 0), {1: 0.4, 2: 0.4, 3: 0.2})
    publier(repo, course_id, "h30", datetime(2026, 11, 29, 13, 30), {1: 0.2, 2: 0.3, 3: 0.5})

    reponse = client.get(f"/courses/{course_id}/pronostic-publie")

    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps["course_id"] == course_id
    assert corps["horizon"] == "h30"
    assert corps["degrade"] is False
    assert datetime.fromisoformat(corps["publie_le"]).utcoffset().total_seconds() == 0
    assert corps["publie_le"].startswith("2026-11-29T13:30:00")
    assert [(c["rang"], c["num_pmu"], c["nom"]) for c in corps["chevaux"]] == [
        (1, 3, "CHARLIE"), (2, 2, "BRAVO"), (3, 1, "ALPHA"),
    ]
    assert corps["chevaux"][0]["probabilite"] == pytest.approx(0.5)


def test_matin_seul(repo):
    course_id = creer_course(repo)
    publier(repo, course_id, "matin", datetime(2026, 11, 29, 7, 0), {1: 0.5, 2: 0.3, 3: 0.2})

    reponse = client.get(f"/courses/{course_id}/pronostic-publie")

    assert reponse.status_code == 200
    assert reponse.json()["horizon"] == "matin"
    assert [c["rang"] for c in reponse.json()["chevaux"]] == [1, 2, 3]


def test_aucun_pronostic_publie(repo):
    course_id = creer_course(repo)

    reponse = client.get(f"/courses/{course_id}/pronostic-publie")

    assert reponse.status_code == 404
    assert reponse.json()["detail"] == "Aucun pronostic publié"


def test_course_inconnue(repo):
    reponse = client.get("/courses/9999/pronostic-publie")

    assert reponse.status_code == 404
    assert reponse.json()["detail"] == "Course introuvable"


def test_variantes_non_ml_ignorees(repo):
    course_id = creer_course(repo)
    for variante in ("live", "app", "rejeu"):
        ajouter_run(repo, course_id, variante, {1: 0.6, 2: 0.4})

    reponse = client.get(f"/courses/{course_id}/pronostic-publie")

    assert reponse.status_code == 404
    assert reponse.json()["detail"] == "Aucun pronostic publié"


def test_run_degrade(repo):
    course_id = creer_course(repo)
    publier(repo, course_id, "h15", datetime(2026, 11, 29, 13, 45), {1: 0.5, 2: 0.5}, manques=["cotes"])

    reponse = client.get(f"/courses/{course_id}/pronostic-publie")

    assert reponse.status_code == 200
    assert reponse.json()["degrade"] is True


def test_aucun_champ_interdit_dans_le_json_brut(repo):
    course_id = creer_course(repo)
    publier(repo, course_id, "matin", datetime(2026, 11, 29, 7, 0), {1: 0.5, 2: 0.3, 3: 0.2})
    publier(repo, course_id, "h10", datetime(2026, 11, 29, 13, 50), {1: 0.4, 2: 0.35, 3: 0.25})

    corps = client.get(f"/courses/{course_id}/pronostic-publie").json()

    assert cles(corps) == {"course_id", "horizon", "publie_le", "degrade", "chevaux",
                           "num_pmu", "nom", "probabilite", "rang"}
    assert not cles(corps) & CHAMPS_INTERDITS
    assert "pronostic-publie" in str(client.get("/openapi.json").json()["paths"])


def test_ordre_des_horizons_prime_sur_l_ordre_de_creation(repo):
    course_id = creer_course(repo)
    publier(repo, course_id, "h30", datetime(2026, 11, 29, 13, 30), {1: 0.2, 2: 0.3, 3: 0.5})
    publier(repo, course_id, "matin", datetime(2026, 11, 29, 13, 40), {1: 0.5, 2: 0.3, 3: 0.2})

    corps = client.get(f"/courses/{course_id}/pronostic-publie").json()

    assert corps["horizon"] == "h30"
    assert corps["chevaux"][0]["num_pmu"] == 3


def test_run_le_plus_recent_sans_chevaux_ignore(repo):
    course_id = creer_course(repo)
    publier(repo, course_id, "h60", datetime(2026, 11, 29, 13, 0), {1: 0.6, 2: 0.4})
    ajouter_run(repo, course_id, "ml", {}, horizon="h30", cree_le=datetime(2026, 11, 29, 13, 30))

    reponse = client.get(f"/courses/{course_id}/pronostic-publie")

    assert reponse.status_code == 200
    assert reponse.json()["horizon"] == "h60"


def test_probabilites_non_finies_seulement_404(repo):
    course_id = creer_course(repo)
    ajouter_run(repo, course_id, "ml", {1: float("inf"), 2: float("-inf")}, horizon="matin")

    reponse = client.get(f"/courses/{course_id}/pronostic-publie")

    assert reponse.status_code == 404
    assert reponse.json()["detail"] == "Aucun pronostic publié"


def test_cheval_a_probabilite_non_finie_retire(repo):
    course_id = creer_course(repo)
    ajouter_run(repo, course_id, "ml", {1: 0.6, 2: float("inf")}, horizon="matin")

    corps = client.get(f"/courses/{course_id}/pronostic-publie").json()

    assert [c["num_pmu"] for c in corps["chevaux"]] == [1]


def test_horizon_inconnu_journalise_et_ignore(repo, caplog):
    course_id = creer_course(repo)
    ajouter_run(repo, course_id, "ml", {1: 0.6, 2: 0.4}, horizon="h99")

    with caplog.at_level("WARNING"):
        reponse = client.get(f"/courses/{course_id}/pronostic-publie")

    assert reponse.status_code == 404
    assert "horizon inconnu" in caplog.text


def test_plus_recent_indisponible_sert_le_dernier_publie(repo):
    course_id = creer_course(repo)
    publier(repo, course_id, "h60", datetime(2026, 11, 29, 13, 0), {1: 0.6, 2: 0.3, 3: 0.1})
    repo.enregistrer_pronostic_indisponible(
        course_id, "h30", datetime(2026, 11, 29, 13, 30), "v1", "partants_manquants")

    reponse = client.get(f"/courses/{course_id}/pronostic-publie")

    assert reponse.status_code == 200
    assert reponse.json()["horizon"] == "h60"
    assert [c["num_pmu"] for c in reponse.json()["chevaux"]] == [1, 2, 3]


def test_seulement_indisponible_404(repo):
    course_id = creer_course(repo)
    repo.enregistrer_pronostic_indisponible(
        course_id, "matin", datetime(2026, 11, 29, 7, 0), "v1", "partants_manquants")

    reponse = client.get(f"/courses/{course_id}/pronostic-publie")

    assert reponse.status_code == 404
    assert reponse.json()["detail"] == "Aucun pronostic publié"


def test_nouvelle_version_du_meme_horizon_servie(repo):
    course_id = creer_course(repo)
    publier(repo, course_id, "h30", datetime(2026, 11, 29, 13, 30), {1: 0.6, 2: 0.3, 3: 0.1}, version="v1")
    publier(repo, course_id, "h30", datetime(2026, 11, 29, 13, 35), {1: 0.1, 2: 0.3, 3: 0.6}, version="v2")

    corps = client.get(f"/courses/{course_id}/pronostic-publie").json()

    assert corps["horizon"] == "h30"
    assert corps["chevaux"][0]["num_pmu"] == 3
