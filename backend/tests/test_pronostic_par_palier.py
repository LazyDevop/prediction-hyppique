"""Story 11.2 : pronostic publié servi avec la course, par palier. Une ligne
par cas de la matrice I/O du spec spec-11-2-pronostic-publie-par-palier,
toujours sur le JSON brut."""

import atexit
import json
import os
import subprocess
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from conftest import repository_migre
from app.api import deps_droits, routes_courses
from app.data.pmu_client import CourseInfo, PartantInfo
from app.main import app

client = TestClient(app)

JOUR = date(2026, 11, 29)

CHAMPS_PRONOSTIC = {"horizon", "modele_version", "donnees_le", "en_evaluation", "publie_le", "degrade", "chevaux"}
CHAMPS_CHEVAL = {"num_pmu", "probabilite", "rang"}
CHAMPS_APERCU = {"chevaux_changes", "horizon", "palier_requis"}
# Champs jamais servis, nulle part dans le schéma OpenAPI : H-2, instantanés
# de cotes, probabilité fondamentale.
CHAMPS_INTERNES = {"probabilite_fondamentale", "cible_minutes", "pris_le", "h2", "statut_cote", "instantanes"}

# Probabilités du H-10, choisies pour être repérables dans le JSON brut.
PROBAS_H10 = {1: 0.1717, 2: 0.3131, 3: 0.5152}


@pytest.fixture
def repo(monkeypatch):
    fd, path = tempfile.mkstemp(suffix=".db", prefix="test_pronostic_par_palier_")
    os.close(fd)

    def _cleanup() -> None:
        try:
            os.remove(path)
        except OSError:
            pass

    atexit.register(_cleanup)
    repository = repository_migre(path)
    monkeypatch.setattr(routes_courses, "repository", repository)
    monkeypatch.delenv(deps_droits.NOM_VARIABLE, raising=False)
    monkeypatch.setattr(deps_droits, "_palier_courant", deps_droits.PALIER_DEFAUT)
    yield repository
    repository.engine.dispose()
    _cleanup()
    atexit.unregister(_cleanup)


def palier(monkeypatch, valeur):
    """Palier lu au démarrage : variable posée puis validation de démarrage
    rejouée, comme le fait `app.main` (la fixture restaure le cache)."""
    monkeypatch.setenv(deps_droits.NOM_VARIABLE, valeur)
    deps_droits.valider_au_demarrage()


def partant(num_pmu, nom):
    return PartantInfo(
        num_pmu=num_pmu, nom=nom, age=5, sexe="M", statut="PARTANT", driver_jockey="J. Dupont",
        entraineur="P. Martin", musique="1a", nombre_courses=10, inedit=False, handicap_poids=None,
        cote_reference=None, cote_direct=None, ordre_arrivee=None, incident=None, raw={},
    )


def creer_course(repo, numero_course=4):
    course = repo.upsert_course(CourseInfo(
        date=JOUR, numero_reunion=1, numero_course=numero_course, hippodrome="Vincennes", pays="FRA",
        libelle="Prix Test", discipline="trot", discipline_brute="ATTELE", distance=2700.0,
        allocation=20000.0, corde="gauche", nb_partants_declares=3, arrivee_definitive=False,
        heure_depart=datetime(2026, 11, 29, 14, 0),
    ))
    repo.save_partants(course.id, [partant(1, "Alpha"), partant(2, "Bravo"), partant(3, "Charlie")])
    return course.id


_PAR_DEFAUT = object()


def publier(repo, course_id, horizon, cree_le, probas, version="v1", manques=(), donnees_le=_PAR_DEFAUT):
    return repo.enregistrer_pronostic_ml(
        course_id, horizon, cree_le,
        [
            {"num_pmu": num, "probabilite": p, "probabilite_fondamentale": p / 2, "cote": 4.5}
            for num, p in probas.items()
        ],
        list(manques), {}, modele_version=version,
        donnees_le=cree_le if donnees_le is _PAR_DEFAUT else donnees_le,
    )


def publier_matin_h30_h10(repo, course_id):
    publier(repo, course_id, "matin", datetime(2026, 11, 29, 7, 0), {1: 0.5, 2: 0.3, 3: 0.2})
    publier(repo, course_id, "h30", datetime(2026, 11, 29, 13, 30), {1: 0.45, 2: 0.35, 3: 0.2})
    publier(repo, course_id, "h10", datetime(2026, 11, 29, 13, 50), PROBAS_H10)


def partants(course_id):
    reponse = client.get(f"/courses/{course_id}/partants")
    assert reponse.status_code == 200
    return reponse.json(), reponse.text


def cles(objet):
    if isinstance(objet, dict):
        return set(objet) | set().union(*(cles(v) for v in objet.values()))
    if isinstance(objet, list):
        return set().union(set(), *(cles(v) for v in objet))
    return set()


def verifier_forme(pronostic):
    assert set(pronostic) == CHAMPS_PRONOSTIC
    for cheval in pronostic["chevaux"]:
        assert set(cheval) == CHAMPS_CHEVAL


# --- Matrice I/O ---------------------------------------------------------


def test_expert_sert_h10_sans_apercu(repo, monkeypatch):
    palier(monkeypatch, "expert")
    course_id = creer_course(repo)
    publier_matin_h30_h10(repo, course_id)

    corps, _ = partants(course_id)

    pronostic = corps["pronostic_publie"]
    verifier_forme(pronostic)
    assert pronostic["horizon"] == "h10"
    assert pronostic["modele_version"] == "v1"
    assert pronostic["en_evaluation"] is True
    assert pronostic["degrade"] is False
    assert pronostic["publie_le"].startswith("2026-11-29T13:50:00")
    assert datetime.fromisoformat(pronostic["publie_le"]).utcoffset().total_seconds() == 0
    assert datetime.fromisoformat(pronostic["donnees_le"]).utcoffset().total_seconds() == 0
    assert [(c["rang"], c["num_pmu"]) for c in pronostic["chevaux"]] == [(1, 3), (2, 2), (3, 1)]
    assert corps["apercu"] is None
    assert [p["num_pmu"] for p in corps["partants"]] == [1, 2, 3]


def test_turfiste_sert_h30_et_apercu_h10_sans_aucun_champ_h10(repo, monkeypatch):
    palier(monkeypatch, "turfiste")
    course_id = creer_course(repo)
    publier_matin_h30_h10(repo, course_id)

    corps, texte = partants(course_id)

    assert corps["pronostic_publie"]["horizon"] == "h30"
    assert [c["num_pmu"] for c in corps["pronostic_publie"]["chevaux"]] == [1, 2, 3]
    # H-30 : 1, 2, 3 ; H-10 : 3, 2, 1 -> les chevaux 1 et 3 changent de rang.
    assert corps["apercu"] == {"chevaux_changes": 2, "horizon": "h10", "palier_requis": "expert"}
    assert set(corps["apercu"]) == CHAMPS_APERCU
    assert not cles(corps) & CHAMPS_INTERNES
    # Rien du H-10 dans le JSON brut, hors l'horizon nommé par l'aperçu.
    for p in PROBAS_H10.values():
        assert str(p) not in texte
    sans_apercu = json.dumps({k: v for k, v in corps.items() if k != "apercu"})
    assert "h10" not in sans_apercu
    assert "13:50" not in texte


def test_gratuit_sert_matin_et_apercu_h10(repo, monkeypatch):
    palier(monkeypatch, "gratuit")
    course_id = creer_course(repo)
    publier_matin_h30_h10(repo, course_id)

    corps, texte = partants(course_id)

    assert corps["pronostic_publie"]["horizon"] == "matin"
    assert corps["apercu"] == {"chevaux_changes": 2, "horizon": "h10", "palier_requis": "expert"}
    assert "0.45" not in texte and "0.35" not in texte  # rien du H-30 non plus


def test_instantane_manque_sert_le_dernier_autorise_avec_son_heure(repo, monkeypatch):
    palier(monkeypatch, "turfiste")
    course_id = creer_course(repo)
    publier(repo, course_id, "matin", datetime(2026, 11, 29, 7, 0), {1: 0.5, 2: 0.3, 3: 0.2})
    publier(repo, course_id, "h60", datetime(2026, 11, 29, 13, 0), {1: 0.4, 2: 0.4, 3: 0.2})

    corps, _ = partants(course_id)

    assert corps["pronostic_publie"]["horizon"] == "h60"
    assert corps["pronostic_publie"]["publie_le"].startswith("2026-11-29T13:00:00")
    assert corps["apercu"] is None


def test_aucun_pronostic(repo):
    course_id = creer_course(repo)

    corps, _ = partants(course_id)

    assert corps["pronostic_publie"] is None
    assert corps["apercu"] is None


def test_seulement_indisponible_aucun_pronostic(repo):
    course_id = creer_course(repo)
    repo.enregistrer_pronostic_indisponible(
        course_id, "matin", datetime(2026, 11, 29, 7, 0), "v1", "partants_manquants")

    corps, _ = partants(course_id)

    assert corps["pronostic_publie"] is None
    assert corps["apercu"] is None


def test_gratuit_sans_matin_ni_pronostic_ni_apercu(repo, monkeypatch):
    palier(monkeypatch, "gratuit")
    course_id = creer_course(repo)
    publier(repo, course_id, "h60", datetime(2026, 11, 29, 13, 0), {1: 0.4, 2: 0.4, 3: 0.2})

    corps, texte = partants(course_id)

    assert corps["pronostic_publie"] is None
    assert corps["apercu"] is None
    assert "h60" not in texte


def test_visiteur_course_non_finalisee_rien(repo, monkeypatch):
    palier(monkeypatch, "visiteur")
    course_id = creer_course(repo)
    publier_matin_h30_h10(repo, course_id)

    corps, _ = partants(course_id)

    assert corps["pronostic_publie"] is None
    assert corps["apercu"] is None


def test_visiteur_course_finalisee_matin(repo, monkeypatch):
    palier(monkeypatch, "visiteur")
    course_id = creer_course(repo)
    publier_matin_h30_h10(repo, course_id)
    repo.marquer_finalisee(course_id)

    corps, _ = partants(course_id)

    assert corps["pronostic_publie"]["horizon"] == "matin"
    # Décision du porteur de projet (2026-12-01) : jamais d'aperçu visiteur.
    assert corps["apercu"] is None


def test_valeur_d_environnement_inconnue_refus_de_demarrer():
    backend = Path(__file__).resolve().parents[1]
    env = {**os.environ, deps_droits.NOM_VARIABLE: "valeur-bidon"}
    resultat = subprocess.run(
        [sys.executable, "-c", "import app.main"], cwd=backend, env=env,
        capture_output=True, text=True, timeout=120,
    )
    assert resultat.returncode != 0
    assert "PALIER_PAR_DEFAUT" in resultat.stderr
    assert "valeur-bidon" not in resultat.stderr


def test_lire_palier_par_defaut():
    assert deps_droits.lire_palier_par_defaut(None) == "expert"
    assert deps_droits.lire_palier_par_defaut("  ") == "expert"
    assert deps_droits.lire_palier_par_defaut(" Turfiste \r") == "turfiste"
    with pytest.raises(RuntimeError, match="PALIER_PAR_DEFAUT") as erreur:
        deps_droits.lire_palier_par_defaut("foo")
    assert "foo" not in str(erreur.value)


def test_route_intermediaire_turfiste_sert_h30(repo, monkeypatch):
    palier(monkeypatch, "turfiste")
    course_id = creer_course(repo)
    publier_matin_h30_h10(repo, course_id)

    reponse = client.get(f"/courses/{course_id}/pronostic-publie")

    assert reponse.status_code == 200
    assert reponse.json()["horizon"] == "h30"
    assert "13:50" not in reponse.text


def test_route_intermediaire_rien_d_autorise_404(repo, monkeypatch):
    palier(monkeypatch, "gratuit")
    course_id = creer_course(repo)
    publier(repo, course_id, "h60", datetime(2026, 11, 29, 13, 0), {1: 0.4, 2: 0.4, 3: 0.2})

    reponse = client.get(f"/courses/{course_id}/pronostic-publie")

    assert reponse.status_code == 404
    assert reponse.json()["detail"] == "Aucun pronostic publié"


def test_route_intermediaire_visiteur_course_non_finalisee_404(repo, monkeypatch):
    palier(monkeypatch, "visiteur")
    course_id = creer_course(repo)
    publier(repo, course_id, "matin", datetime(2026, 11, 29, 7, 0), {1: 0.5, 2: 0.3, 3: 0.2})

    assert client.get(f"/courses/{course_id}/pronostic-publie").status_code == 404


# --- Règles complémentaires ----------------------------------------------


def test_cheval_absent_du_pronostic_servi_compte_comme_change(repo, monkeypatch):
    palier(monkeypatch, "gratuit")
    course_id = creer_course(repo)
    publier(repo, course_id, "matin", datetime(2026, 11, 29, 7, 0), {1: 0.5, 2: 0.3})
    publier(repo, course_id, "h15", datetime(2026, 11, 29, 13, 45), {1: 0.5, 2: 0.3, 3: 0.2})

    corps, _ = partants(course_id)

    assert corps["apercu"] == {"chevaux_changes": 1, "horizon": "h15", "palier_requis": "turfiste"}


def test_cheval_absent_du_pronostic_cache_compte_comme_change(repo, monkeypatch):
    palier(monkeypatch, "gratuit")
    course_id = creer_course(repo)
    publier(repo, course_id, "matin", datetime(2026, 11, 29, 7, 0), {1: 0.5, 2: 0.3, 3: 0.2})
    publier(repo, course_id, "h15", datetime(2026, 11, 29, 13, 45), {1: 0.5, 2: 0.3})

    corps, _ = partants(course_id)

    assert corps["apercu"] == {"chevaux_changes": 1, "horizon": "h15", "palier_requis": "turfiste"}


def test_aucun_cheval_change_pas_d_apercu(repo, monkeypatch):
    palier(monkeypatch, "gratuit")
    course_id = creer_course(repo)
    publier(repo, course_id, "matin", datetime(2026, 11, 29, 7, 0), {1: 0.5, 2: 0.3, 3: 0.2})
    publier(repo, course_id, "h15", datetime(2026, 11, 29, 13, 45), {1: 0.6, 2: 0.25, 3: 0.15})

    corps, _ = partants(course_id)

    assert corps["pronostic_publie"]["horizon"] == "matin"
    assert corps["apercu"] is None


def test_palier_en_vigueur_journalise_au_demarrage(monkeypatch, caplog):
    monkeypatch.delenv(deps_droits.NOM_VARIABLE, raising=False)
    with caplog.at_level("INFO"):
        deps_droits.valider_au_demarrage()
    assert any("expert" in r.getMessage() and deps_droits.NOM_VARIABLE in r.getMessage() for r in caplog.records)


def test_palier_en_vigueur_visible_dans_un_processus_neuf(tmp_path):
    # uvicorn est lancé par os.execv : processus neuf, sans la config de
    # journalisation du script de démarrage.
    env = {k: v for k, v in os.environ.items() if k not in (deps_droits.NOM_VARIABLE, "APP_ENV", "ACCES_RESTREINT_SECRET")}
    env["DATABASE_URL"] = f"sqlite:///{tmp_path / 'b.db'}"
    sortie = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, text=True, timeout=120,
    )
    assert sortie.returncode == 0, sortie.stderr
    assert "Palier en vigueur pour tous les appelants : expert" in sortie.stderr


def test_palier_lu_au_demarrage_seulement(repo, monkeypatch):
    palier(monkeypatch, "gratuit")
    course_id = creer_course(repo)
    publier_matin_h30_h10(repo, course_id)
    # Valeur invalide posée après le démarrage : ignorée, jamais de 500.
    monkeypatch.setenv(deps_droits.NOM_VARIABLE, "valeur-bidon")

    corps, _ = partants(course_id)

    assert corps["pronostic_publie"]["horizon"] == "matin"


def test_run_degrade_servi(repo):
    course_id = creer_course(repo)
    publier(repo, course_id, "h15", datetime(2026, 11, 29, 13, 45), {1: 0.5, 2: 0.5}, manques=["cotes"])

    corps, _ = partants(course_id)

    assert corps["pronostic_publie"]["degrade"] is True


def test_donnees_le_nul_servi(repo):
    course_id = creer_course(repo)
    publier(repo, course_id, "matin", datetime(2026, 11, 29, 7, 0), {1: 0.5, 2: 0.3, 3: 0.2}, donnees_le=None)

    corps, _ = partants(course_id)
    assert corps["pronostic_publie"]["donnees_le"] is None

    reponse = client.get("/courses", params={"date": JOUR.isoformat()})
    assert reponse.status_code == 200
    (course,) = reponse.json()
    assert course["pronostic_publie"]["donnees_le"] is None


def test_sans_variable_le_comportement_est_expert(repo, monkeypatch):
    monkeypatch.delenv(deps_droits.NOM_VARIABLE, raising=False)
    deps_droits.valider_au_demarrage()
    course_id = creer_course(repo)
    publier_matin_h30_h10(repo, course_id)

    corps, _ = partants(course_id)

    assert corps["pronostic_publie"]["horizon"] == "h10"
    assert corps["apercu"] is None


def test_palier_requis():
    assert deps_droits.palier_requis("matin") == "gratuit"
    assert deps_droits.palier_requis("h60") == "turfiste"
    assert deps_droits.palier_requis("h15") == "turfiste"
    assert deps_droits.palier_requis("h10") == "expert"


def test_courses_portent_le_pronostic_par_palier(repo, monkeypatch):
    palier(monkeypatch, "turfiste")
    avec = creer_course(repo, numero_course=4)
    sans = creer_course(repo, numero_course=5)
    publier_matin_h30_h10(repo, avec)

    reponse = client.get("/courses", params={"date": JOUR.isoformat()})

    assert reponse.status_code == 200
    par_id = {c["id"]: c for c in reponse.json()}
    verifier_forme(par_id[avec]["pronostic_publie"])
    assert par_id[avec]["pronostic_publie"]["horizon"] == "h30"
    assert par_id[avec]["apercu"]["horizon"] == "h10"
    assert par_id[sans]["pronostic_publie"] is None
    assert par_id[sans]["apercu"] is None
    for p in PROBAS_H10.values():
        assert str(p) not in reponse.text


def _requetes_pour_courses(repo):
    compteur = []

    def compter(*_args, **_kwargs):
        compteur.append(1)

    event.listen(repo.engine, "before_cursor_execute", compter)
    try:
        reponse = client.get("/courses", params={"date": JOUR.isoformat()})
    finally:
        event.remove(repo.engine, "before_cursor_execute", compter)
    assert reponse.status_code == 200
    return len(compteur), reponse.json()


def test_courses_lecture_groupee_nombre_de_requetes_constant(repo):
    for numero in range(1, 3):
        course_id = creer_course(repo, numero_course=numero)
        publier(repo, course_id, "matin", datetime(2026, 11, 29, 7, 0), {1: 0.5, 2: 0.3, 3: 0.2})
    deux, _ = _requetes_pour_courses(repo)

    for numero in range(3, 51):
        course_id = creer_course(repo, numero_course=numero)
        publier(repo, course_id, "matin", datetime(2026, 11, 29, 7, 0), {1: 0.5, 2: 0.3, 3: 0.2})
    cinquante, courses = _requetes_pour_courses(repo)

    assert cinquante == deux
    assert len(courses) == 50
    assert all(c["pronostic_publie"] is not None for c in courses)


def test_openapi_aucun_champ_interne():
    schema = client.get("/openapi.json").json()
    proprietes = set()

    def parcourir(objet):
        if isinstance(objet, dict):
            if isinstance(objet.get("properties"), dict):
                proprietes.update(objet["properties"])
            for valeur in objet.values():
                parcourir(valeur)
        elif isinstance(objet, list):
            for valeur in objet:
                parcourir(valeur)

    parcourir(schema)
    assert not proprietes & CHAMPS_INTERNES
    composants = schema["components"]["schemas"]
    assert set(composants["PronosticPublieCourseOut"]["properties"]) == CHAMPS_PRONOSTIC
    assert set(composants["ChevalPronosticCourseOut"]["properties"]) == CHAMPS_CHEVAL
    assert set(composants["ApercuOut"]["properties"]) == CHAMPS_APERCU
    assert set(composants["PartantsOut"]["properties"]) == {"partants", "pronostic_publie", "apercu"}
