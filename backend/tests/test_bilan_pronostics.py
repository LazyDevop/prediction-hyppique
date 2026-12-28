"""Bilan des pronostics ML face au marché (app/jobs/bilan_pronostics.py)."""

import math
import os
from datetime import date, datetime

import pytest
from sqlalchemy.orm import Session

from conftest import repository_migre
from app.data.models import Cheval, CoteInstantanee, Course, Participation
from app.jobs import bilan_pronostics as bp

JOUR = date(2026, 11, 15)


@pytest.fixture
def repo(tmp_path):
    repository = repository_migre(tmp_path / 'bilan.db')
    yield repository
    repository.engine.dispose()


def course(repo, jour=JOUR, reunion=1, numero=1, rangs=None):
    """Trois partants n°1 à 3 ; rangs : {num_pmu: rang}."""
    rangs = rangs or {}
    with Session(repo.engine) as session:
        c = Course(date=jour, numero_reunion=reunion, numero_course=numero, hippodrome="PAU",
                   discipline="plat", source="pmu", heure_depart=datetime.combine(jour, datetime.min.time()))
        session.add(c)
        session.flush()
        for num in (1, 2, 3):
            cheval = Cheval(nom_normalise=f"C{c.id}-{num}")
            session.add(cheval)
            session.flush()
            session.add(Participation(course_id=c.id, cheval_id=cheval.id, num_pmu=num, rang_arrivee=rangs.get(num)))
        session.commit()
        return c.id


def instantane(repo, course_id, cible, cotes):
    with Session(repo.engine) as session:
        for pid, num in session.query(Participation.id, Participation.num_pmu).filter_by(course_id=course_id):
            session.add(CoteInstantanee(course_id=course_id, participation_id=pid, num_pmu=num, cible_minutes=cible,
                                        pris_le=datetime(2026, 11, 15, 12), cote_direct=cotes.get(num), statut="PARTANT"))
        session.commit()


def pronostic(repo, course_id, horizon, probas, fondamentales=None, version="v1", cree_le=datetime(2026, 11, 15, 11)):
    fondamentales = fondamentales or probas
    return repo.enregistrer_pronostic_ml(
        course_id, horizon, cree_le, [
            {"num_pmu": n, "probabilite": p, "probabilite_fondamentale": fondamentales[n]} for n, p in probas.items()
        ], [], {}, modele_version=version, donnees_le=None,
    )


PROBAS = {1: 0.5, 2: 0.3, 3: 0.2}
COTES = {1: 4.0, 2: 2.0, 3: 4.0}  # marché normalisé : 0.25, 0.5, 0.25


def test_score_modele_fondamental_marche(repo):
    cid = course(repo, rangs={1: 1, 2: 2, 3: 3})
    instantane(repo, cid, 10, COTES)
    pronostic(repo, cid, "h10", PROBAS, {1: 0.4, 2: 0.4, 3: 0.2})
    [ligne] = bp.calculer(repo, JOUR, JOUR).lignes["h10"]
    assert ligne.ll_modele == pytest.approx(-math.log(0.5))
    assert ligne.ll_fondamental == pytest.approx(-math.log(0.4))
    assert ligne.ll_marche == pytest.approx(-math.log(0.25))
    assert (ligne.numero_modele, ligne.numero_marche, ligne.gagnant) == (1, 2, 1)
    assert ligne.modele_juste and not ligne.marche_juste


def test_matin_compare_au_marche_h60(repo):
    cid = course(repo, rangs={2: 1})
    instantane(repo, cid, 60, COTES)
    pronostic(repo, cid, "matin", PROBAS)
    [ligne] = bp.calculer(repo, JOUR, JOUR).lignes["matin"]
    assert ligne.ll_marche == pytest.approx(-math.log(0.5))


def test_course_sans_arrivee_ou_ex_aequo_ecartee_et_comptee(repo):
    sans = course(repo, numero=1)
    ex_aequo = course(repo, numero=2, rangs={1: 1, 2: 1})
    for cid in (sans, ex_aequo):
        instantane(repo, cid, 10, COTES)
        pronostic(repo, cid, "h10", PROBAS)
    bilan = bp.calculer(repo, JOUR, JOUR)
    assert bilan.sans_arrivee == 2
    assert bilan.lignes["h10"] == []


@pytest.mark.parametrize("cotes", [None, {1: None, 2: 2.0, 3: 4.0}, {1: 1.0, 2: 2.0, 3: 4.0}])
def test_horizon_sans_instantane_ou_cote_gagnant_invalide_ecarte(repo, cotes):
    cid = course(repo, rangs={1: 1})
    if cotes is not None:
        instantane(repo, cid, 10, cotes)
    pronostic(repo, cid, "h10", PROBAS)
    assert bp.calculer(repo, JOUR, JOUR).lignes["h10"] == []


def test_periode_bornee(repo):
    dedans = course(repo, rangs={1: 1})
    dehors = course(repo, jour=date(2026, 11, 13), rangs={1: 1})
    for cid in (dedans, dehors):
        instantane(repo, cid, 30, COTES)
        pronostic(repo, cid, "h30", PROBAS)
    assert len(bp.calculer(repo, JOUR, JOUR).lignes["h30"]) == 1
    assert bp.premier_jour(repo) == date(2026, 11, 13)


def test_intervalle_bootstrap():
    assert all(math.isnan(x) for x in bp.intervalle([0.1]))
    bas, haut = bp.intervalle([0.1, -0.1] * 50)
    assert bas < 0 < haut
    assert bp.intervalle([0.2] * 10) == (pytest.approx(0.2), pytest.approx(0.2))


def test_rapport_markdown(repo):
    cid = course(repo, rangs={1: 1})
    instantane(repo, cid, 10, COTES)
    pronostic(repo, cid, "h10", PROBAS)
    texte = bp.rapport_quotidien(repo, JOUR)
    assert "## Veille (2026-11-15 → 2026-11-15)" in texte
    assert "## Cumul" in texte
    assert "| h10 | 1 | 0.693 |" in texte
    assert "| matin | 0 |" in texte
    assert "Désaccords à h10" in texte and "| 2026-11-15 R1C1 | 1 | 2 | 1 |" in texte


def test_ecrire_si_du(repo, tmp_path):
    dossier = str(tmp_path / "bilans")
    cid = course(repo)  # arrivée pas encore ingérée
    instantane(repo, cid, 10, COTES)
    pronostic(repo, cid, "h10", PROBAS)
    lendemain = datetime(2026, 11, 16, 9, 59)
    # Avant l'heure : rien pour le 15 (seul le rattrapage du 14 peut partir).
    assert bp.ecrire_si_du(repo, lendemain, 10, dossier) != os.path.join(dossier, "bilan_2026-11-15.md")
    assert not os.path.exists(os.path.join(dossier, "bilan_2026-11-15.md"))
    assert bp.ecrire_si_du(repo, lendemain.replace(hour=11), 10, dossier) is None  # attend les arrivées
    chemin = bp.ecrire_si_du(repo, lendemain.replace(hour=14), 10, dossier)  # écrit quand même
    assert chemin == os.path.join(dossier, "bilan_2026-11-15.md")
    assert "1 course(s) écartée(s)" in open(chemin, encoding="utf-8").read()
    assert bp.ecrire_si_du(repo, lendemain.replace(hour=15), 10, dossier) is None  # jamais réécrit


def test_ecrire_si_du_des_que_les_arrivees_sont_la(repo, tmp_path):
    cid = course(repo, rangs={1: 1})
    instantane(repo, cid, 10, COTES)
    pronostic(repo, cid, "h10", PROBAS)
    assert bp.ecrire_si_du(repo, datetime(2026, 11, 16, 10), 10, str(tmp_path)) is not None


def test_cli(repo, monkeypatch, tmp_path, capsys):
    cid = course(repo, rangs={1: 1})
    instantane(repo, cid, 10, COTES)
    pronostic(repo, cid, "h10", PROBAS)
    monkeypatch.setattr(bp, "Repository", lambda: repo)
    assert bp.main(["--fin", "2026-11-15", "--jours", "1", "--sortie", str(tmp_path)]) == 0
    assert "| h10 | 1 |" in capsys.readouterr().out
    assert (tmp_path / "bilan_2026-11-15.md").exists()
    with pytest.raises(SystemExit):
        bp.parse_args(["--debut", "2026-11-14", "--jours", "2"])


def test_indisponible_ignore(repo):
    cid = course(repo, rangs={1: 1})
    instantane(repo, cid, 10, COTES)
    repo.enregistrer_pronostic_indisponible(cid, "h10", datetime(2026, 11, 15, 11), "v1", "partants_manquants")
    assert bp.calculer(repo, JOUR, JOUR).lignes["h10"] == []
    assert bp.premier_jour(repo) is None
    assert bp.arrivees_manquantes(repo, JOUR) == 0


def test_course_seulement_indisponible_sans_arrivee_n_attend_pas(repo):
    cid = course(repo)  # aucune arrivée
    repo.enregistrer_pronostic_indisponible(cid, "h10", datetime(2026, 11, 15, 11), "v1", "partants_manquants")
    assert bp.arrivees_manquantes(repo, JOUR) == 0


def test_une_ligne_par_horizon_la_plus_recente(repo):
    cid = course(repo, rangs={1: 1})
    instantane(repo, cid, 10, COTES)
    pronostic(repo, cid, "h10", {1: 0.2, 2: 0.5, 3: 0.3}, version="v1")
    pronostic(repo, cid, "h10", PROBAS, version="v2", cree_le=datetime(2026, 11, 15, 11, 5))
    [ligne] = bp.calculer(repo, JOUR, JOUR).lignes["h10"]
    assert ligne.ll_modele == pytest.approx(-math.log(0.5))


def test_ecrire_si_du_pas_avant_l_heure_utc_du_jour_de_paris(repo, tmp_path):
    """23:30 UTC le 15 novembre : à Paris c'est le 16, mais le bilan du 15
    n'est dû qu'à `heure` UTC le 16 (pas dès minuit à Paris)."""
    from datetime import timezone

    cid = course(repo, rangs={1: 1})
    instantane(repo, cid, 10, COTES)
    pronostic(repo, cid, "h10", PROBAS)
    du_15 = os.path.join(str(tmp_path), "bilan_2026-11-15.md")
    soir = datetime(2026, 11, 15, 23, 30, tzinfo=timezone.utc)
    assert bp.ecrire_si_du(repo, soir, 10, str(tmp_path)) != du_15
    assert bp.ecrire_si_du(repo, datetime(2026, 11, 16, 9, 59, tzinfo=timezone.utc), 10, str(tmp_path)) != du_15
    assert not os.path.exists(du_15)
    chemin = bp.ecrire_si_du(repo, datetime(2026, 11, 16, 10, 0, tzinfo=timezone.utc), 10, str(tmp_path))
    assert chemin == du_15


def _bilan_du_15(repo):
    cid = course(repo, rangs={1: 1})
    instantane(repo, cid, 10, COTES)
    pronostic(repo, cid, "h10", PROBAS)


def test_ecrire_si_du_heure_tardive_part_a_l_heure_utc(repo, tmp_path):
    """Heure 23 : le bilan du 15 part le 16 à 23:00 UTC (un seuil « jour de
    Paris à 23 h UTC » ne serait jamais atteint : Paris est déjà le 17)."""
    from datetime import timezone

    _bilan_du_15(repo)
    du_15 = os.path.join(str(tmp_path), "bilan_2026-11-15.md")
    assert bp.ecrire_si_du(repo, datetime(2026, 11, 16, 22, 59, tzinfo=timezone.utc), 23, str(tmp_path)) != du_15
    assert bp.ecrire_si_du(repo, datetime(2026, 11, 16, 23, 0, tzinfo=timezone.utc), 23, str(tmp_path)) == du_15


def test_ecrire_si_du_rattrape_pendant_24_h(repo, tmp_path):
    """PC en veille de 10 h UTC le 16 au 17 à 9:59 UTC : le bilan du 15 est
    encore écrit au réveil ; à 10 h UTC le 17, c'est celui du 16 qui est dû."""
    from datetime import timezone

    _bilan_du_15(repo)
    du_15 = os.path.join(str(tmp_path), "bilan_2026-11-15.md")
    assert bp.ecrire_si_du(repo, datetime(2026, 11, 17, 9, 59, tzinfo=timezone.utc), 10, str(tmp_path)) == du_15


@pytest.mark.parametrize("nuit", [(2026, 3, 29), (2026, 10, 25)])
def test_ecrire_si_du_nuits_de_changement_d_heure(repo, tmp_path, nuit):
    """Nuits de changement d'heure : à 23:30 UTC la veille, rien pour la
    veille du jour de Paris ; à 10 h UTC le jour J, le bilan de J-1 part."""
    from datetime import date, timedelta, timezone

    jour = date(*nuit)
    veille = jour - timedelta(days=1)
    chemin = os.path.join(str(tmp_path), f"bilan_{veille.isoformat()}.md")
    soir = datetime.combine(veille, datetime.min.time(), tzinfo=timezone.utc).replace(hour=23, minute=30)
    assert bp.ecrire_si_du(repo, soir, 10, str(tmp_path)) != chemin
    assert not os.path.exists(chemin)
    matin = datetime.combine(jour, datetime.min.time(), tzinfo=timezone.utc).replace(hour=10)
    assert bp.ecrire_si_du(repo, matin, 10, str(tmp_path)) == chemin
