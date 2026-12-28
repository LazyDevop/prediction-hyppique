"""Story 7.2-B2b : boucle de la sauvegarde quotidienne
(app/jobs/sauvegarde_quotidienne.py). Horloge et job factices : aucun
PostgreSQL, aucun sous-processus réel sauf le test de `lancer_job`."""

import json
import os
import sys
from datetime import date, datetime, timedelta, timezone

import pytest

from app.jobs import battement
from app.jobs import sauvegarde_quotidienne as sq
from app.jobs import sauvegarder_postgresql as sp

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


# -- marqueurs (correctif P13)

def marquer(dossier, instant: datetime) -> None:
    """Ce qu'écrit le job une fois la paire de sa passe vérifiée au distant."""
    sp.ecrire_marqueur_copie_distante(dossier, instant, sp.nom_dump(instant), "a" * 64)


def test_marqueur_ecrit_par_le_job_relu_par_la_boucle(tmp_path):
    marquer(tmp_path, utc(JOUR, 2, 3))
    assert sq.lire_marqueur(tmp_path) == utc(JOUR, 2, 3)
    assert sq.reussie_le_selon_marqueur(tmp_path, JOUR) == JOUR
    contenu = json.loads((tmp_path / sp.MARQUEUR_COPIE_DISTANTE).read_text(encoding="utf-8"))
    assert contenu == {"instant": "2026-12-27T02:03:00Z", "fichier": "prediction_20261227T020300Z.dump.age",
                       "sha256": "a" * 64}
    assert [p.name for p in tmp_path.iterdir()] == [sp.MARQUEUR_COPIE_DISTANTE]  # aucun temporaire laissé
    if os.name != "nt":
        assert (tmp_path / sp.MARQUEUR_COPIE_DISTANTE).stat().st_mode & 0o777 == 0o600


def test_manifeste_local_seul_n_est_pas_une_reussite(tmp_path):
    (tmp_path / "prediction_20261227T020001Z.json").write_text("{}", encoding="utf-8")
    (tmp_path / "prediction_20261227T020001Z.dump.age").write_bytes(b"age")
    assert sq.reussie_le_selon_marqueur(tmp_path, JOUR) is None


@pytest.mark.parametrize("contenu", [
    "{pas du json", "[]", "{}", '{"instant": "hier", "fichier": "f", "sha256": "' + "a" * 64 + '"}',
    '{"instant": "2026-12-27T02:00:00Z", "fichier": "f", "sha256": "court"}',
    '{"instant": "2026-12-27T02:00:00Z", "fichier": "", "sha256": "' + "a" * 64 + '"}',
    # Nom de dump qui ne correspond pas à l'instant (règle de nommage du job).
    '{"instant": "2026-12-27T02:00:00Z", "fichier": "prediction_20261227T020001Z.dump.age", "sha256": "'
    + "a" * 64 + '"}',
    '{"instant": "2026-12-27T02:00:00Z", "fichier": "autre.dump.age", "sha256": "' + "a" * 64 + '"}',
    # sha256 : exactement 64 hexadécimaux minuscules (fullmatch, pas de saut de ligne final).
    '{"instant": "2026-12-27T02:00:00Z", "fichier": "prediction_20261227T020000Z.dump.age", "sha256": "'
    + "a" * 64 + '\\n"}',
    '{"instant": "2026-12-27T02:00:00Z", "fichier": "prediction_20261227T020000Z.dump.age", "sha256": "'
    + "a" * 65 + '"}',
    '{"instant": "2026-12-27T02:00:00Z", "fichier": "prediction_20261227T020000Z.dump.age", "sha256": "'
    + "A" * 64 + '"}',
])
def test_marqueur_invalide_ignore(tmp_path, caplog, contenu):
    (tmp_path / sp.MARQUEUR_COPIE_DISTANTE).write_text(contenu, encoding="utf-8")
    assert sq.reussie_le_selon_marqueur(tmp_path, JOUR) is None
    assert sp.MARQUEUR_COPIE_DISTANTE in caplog.text and "WARNING" in caplog.text


def test_marqueur_valide_de_reference(tmp_path):
    (tmp_path / sp.MARQUEUR_COPIE_DISTANTE).write_text(
        '{"instant": "2026-12-27T02:00:00Z", "fichier": "prediction_20261227T020000Z.dump.age", "sha256": "'
        + "0123456789abcdef" * 4 + '"}', encoding="utf-8")
    assert sq.reussie_le_selon_marqueur(tmp_path, JOUR) == JOUR


@pytest.mark.parametrize("cas", ["absent", "fichier"])
def test_dossier_absent_erreur_qui_le_nomme(tmp_path, caplog, cas):
    dossier = tmp_path / "sauvegardes"
    if cas == "fichier":
        dossier.write_text("pas un dossier", encoding="utf-8")
    assert sq.reussie_le_selon_marqueur(dossier, JOUR) is None
    erreurs = [r for r in caplog.records if r.levelname == "ERROR"]
    assert erreurs and str(dossier) in erreurs[0].getMessage() and sq.VARIABLE_DOSSIER in erreurs[0].getMessage()
    # Relu à chaque tour : signalé une seule fois tant que rien ne change.
    sq.reussie_le_selon_marqueur(dossier, JOUR)
    assert len([r for r in caplog.records if r.levelname == "ERROR"]) == 1


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="droits POSIX d'un utilisateur non root exigés")
def test_dossier_illisible_erreur_qui_le_nomme(tmp_path, caplog):
    dossier = tmp_path / "sauvegardes"
    dossier.mkdir()
    marquer(dossier, utc(JOUR, 2))
    dossier.chmod(0o000)
    try:
        assert sq.reussie_le_selon_marqueur(dossier, JOUR) is None
    finally:
        dossier.chmod(0o700)
    assert any(r.levelname == "ERROR" and "illisible" in r.getMessage() and str(dossier) in r.getMessage()
               for r in caplog.records)


def test_marqueur_echec_ecrit_relu_retire(tmp_path, caplog):
    maintenant = utc(JOUR, 4)
    assert sq.lire_echec(tmp_path, maintenant) is None
    sq.ecrire_echec(tmp_path, utc(JOUR, 3, 15))
    assert (tmp_path / sp.MARQUEUR_ECHEC).read_text(encoding="ascii") == "2026-12-27T03:15:00Z\n"
    assert sq.lire_echec(tmp_path, maintenant) == utc(JOUR, 3, 15)
    sq.retirer_echec(tmp_path)
    assert not (tmp_path / sp.MARQUEUR_ECHEC).exists()
    (tmp_path / sp.MARQUEUR_ECHEC).write_text("n'importe quoi", encoding="utf-8")
    assert sq.lire_echec(tmp_path, maintenant) is None and sp.MARQUEUR_ECHEC in caplog.text


def test_echec_dans_le_futur_ignore_avec_avertissement(tmp_path, caplog):
    sq.ecrire_echec(tmp_path, utc(JOUR, 4, 2))
    assert sq.lire_echec(tmp_path, utc(JOUR, 4, 0)) is None  # 2 min d'avance > 60 s
    assert "après maintenant" in caplog.text
    assert (tmp_path / sp.MARQUEUR_ECHEC).exists()
    assert sq.lire_echec(tmp_path, utc(JOUR, 4, 1)) == utc(JOUR, 4, 2)  # 60 s d'avance : tolérées


def test_echec_d_un_jour_precedent_ignore_et_retire(tmp_path):
    sq.ecrire_echec(tmp_path, utc(JOUR - timedelta(days=1), 23, 30))
    assert sq.lire_echec(tmp_path, utc(JOUR, 0, 10)) is None
    assert not (tmp_path / sp.MARQUEUR_ECHEC).exists()


def test_noms_des_marqueurs_ignores_par_retention_orphelins_et_rattrapage():
    for nom in (sp.MARQUEUR_COPIE_DISTANTE, sp.MARQUEUR_ECHEC):
        assert sp.instant_du_nom(nom) is None
    noms = [sp.MARQUEUR_COPIE_DISTANTE, sp.MARQUEUR_ECHEC, "prediction_20261227T020001Z.json",
            "prediction_20261227T020001Z.dump.age"]
    assert sp.sauvegardes_completes(noms) == [datetime(2026, 12, 27, 2, 0, 1, tzinfo=timezone.utc)]
    assert sp.orphelins(noms) == []
    completes, orphelines = sp.plan_retention(noms, JOUR)
    assert sp.MARQUEUR_COPIE_DISTANTE not in completes + orphelines
    assert sp.MARQUEUR_ECHEC not in completes + orphelines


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


class Job:
    """Job factice : `copie_distante` dit s'il écrit le marqueur (paire
    vérifiée au distant), `manifeste` s'il laisse un manifeste local (écrit
    par le vrai job avant la copie distante), `code` son code de sortie."""

    def __init__(self, horloge: Horloge, dossier, code: int = 0, copie_distante: bool = True,
                 manifeste: bool = True, duree: timedelta = timedelta(minutes=3)):
        self.horloge, self.dossier, self.code = horloge, dossier, code
        self.copie_distante, self.manifeste, self.duree = copie_distante, manifeste, duree
        self.lancements = []

    def __call__(self) -> int:
        debut = self.horloge()
        self.lancements.append(debut)
        if self.manifeste:
            (self.dossier / sp.nom_manifeste_pour(sp.nom_dump(debut))).write_text("{}", encoding="utf-8")
        if self.copie_distante:
            marquer(self.dossier, debut)
        self.horloge.instant += self.duree
        return self.code


def lancer_boucle(dossier, horloge, job, tours):
    sq.boucle(dossier, HEURE, 3600, lancer=job, horloge=horloge, dormir=horloge.dormir, tours=tours)


def test_boucle_lance_a_l_heure_puis_attend_demain(tmp_path):
    horloge = Horloge(utc(JOUR, 1, 58))
    job = Job(horloge, tmp_path)
    lancer_boucle(tmp_path, horloge, job, 200)
    assert job.lancements == [utc(JOUR, 2)]
    assert all(s <= sq.TRANCHE_S for s in horloge.dormi)
    assert battement.chemin().exists()


def test_boucle_rattrape_au_demarrage_tardif(tmp_path):
    marquer(tmp_path, utc(JOUR - timedelta(days=1), 2))
    horloge = Horloge(utc(JOUR, 15))
    job = Job(horloge, tmp_path)
    lancer_boucle(tmp_path, horloge, job, 3)
    assert job.lancements == [utc(JOUR, 15)]


# -- boucle : une ligne de la matrice du correctif P13 par test

def test_p13_copie_distante_verifiee_attend_demain(tmp_path):
    horloge = Horloge(utc(JOUR, 2))
    job = Job(horloge, tmp_path, code=0)
    lancer_boucle(tmp_path, horloge, job, 3 * 60)
    assert job.lancements == [utc(JOUR, 2)]
    assert not (tmp_path / sp.MARQUEUR_ECHEC).exists()


def test_p13_copie_distante_en_echec_echec_persiste_et_nouvel_essai(tmp_path):
    horloge = Horloge(utc(JOUR, 2))
    job = Job(horloge, tmp_path, code=1, copie_distante=False, duree=timedelta(0))
    lancer_boucle(tmp_path, horloge, job, 70)
    assert job.lancements == [utc(JOUR, 2), utc(JOUR, 3)]
    assert sq.lire_echec(tmp_path, utc(JOUR, 4)) == utc(JOUR, 3)
    assert sq.lire_marqueur(tmp_path) is None


def test_p13_rattrapage_ou_retention_en_echec_apres_copie_verifiee_pas_de_nouveau_dump(tmp_path, caplog):
    horloge = Horloge(utc(JOUR, 2))
    job = Job(horloge, tmp_path, code=1, copie_distante=True)
    lancer_boucle(tmp_path, horloge, job, 24 * 60 + 5)  # jusqu'au lendemain 02:0x
    assert job.lancements == [utc(JOUR, 2), DEMAIN_2H]
    assert not (tmp_path / sp.MARQUEUR_ECHEC).exists()
    assert "pas de nouveau dump" in caplog.text


def test_p13_code_0_sans_marqueur_compte_comme_un_echec(tmp_path, caplog):
    horloge = Horloge(utc(JOUR, 2))
    job = Job(horloge, tmp_path, code=0, copie_distante=False, duree=timedelta(0))
    lancer_boucle(tmp_path, horloge, job, 70)
    assert job.lancements == [utc(JOUR, 2), utc(JOUR, 3)]
    assert "compté comme un échec" in caplog.text


def test_p13_repetition_copie_distante_en_echec_puis_redemarrage(tmp_path):
    """Cas de la répétition v2 : manifeste local du jour, copie distante en
    échec, redémarrage du conteneur 20 min plus tard."""
    horloge = Horloge(utc(JOUR, 15))
    en_echec = Job(horloge, tmp_path, code=1, copie_distante=False, duree=timedelta(0))
    lancer_boucle(tmp_path, horloge, en_echec, 1)
    assert en_echec.lancements == [utc(JOUR, 15)]  # aucun marqueur : lancé aussitôt
    assert any(n.endswith(sp.SUFFIXE_MANIFESTE) and sp.instant_du_nom(n) for n in os.listdir(tmp_path))

    horloge.instant = utc(JOUR, 15, 20)  # redémarrage : nouvelle boucle, rien en mémoire
    reprise = Job(horloge, tmp_path, code=0, copie_distante=True)
    lancer_boucle(tmp_path, horloge, reprise, 45)
    assert reprise.lancements == [utc(JOUR, 16)]  # nouvel essai 1 h après l'échec, pas demain
    assert sq.reussie_le_selon_marqueur(tmp_path, JOUR) == JOUR
    assert not (tmp_path / sp.MARQUEUR_ECHEC).exists()


def test_p13_manifeste_du_jour_sans_marqueur_lance_aussitot(tmp_path):
    (tmp_path / "prediction_20261227T020001Z.json").write_text("{}", encoding="utf-8")
    (tmp_path / "prediction_20261227T020001Z.dump.age").write_bytes(b"age")
    marquer(tmp_path, utc(JOUR - timedelta(days=1), 2))
    horloge = Horloge(utc(JOUR, 15))
    job = Job(horloge, tmp_path)
    lancer_boucle(tmp_path, horloge, job, 3)
    assert job.lancements == [utc(JOUR, 15)]


def test_p13_marqueur_du_jour_au_redemarrage_attend_demain(tmp_path):
    marquer(tmp_path, utc(JOUR, 2, 1))
    sq.ecrire_echec(tmp_path, utc(JOUR, 1, 0))  # ancien échec : retiré
    horloge = Horloge(utc(JOUR, 15))
    job = Job(horloge, tmp_path)
    lancer_boucle(tmp_path, horloge, job, 11 * 60 + 5)  # jusqu'au lendemain 02:0x
    assert job.lancements == [DEMAIN_2H]
    assert not (tmp_path / sp.MARQUEUR_ECHEC).exists()


def test_p13_echec_persiste_il_y_a_20_min_attend_40_min(tmp_path):
    sq.ecrire_echec(tmp_path, utc(JOUR, 14, 40))
    horloge = Horloge(utc(JOUR, 15))
    job = Job(horloge, tmp_path)
    lancer_boucle(tmp_path, horloge, job, 45)
    assert job.lancements == [utc(JOUR, 15, 40)]
    assert sum(horloge.dormi) >= 40 * 60


def test_p13_marqueur_date_dans_le_futur_ignore(tmp_path, caplog):
    marquer(tmp_path, utc(JOUR + timedelta(days=2), 2))
    horloge = Horloge(utc(JOUR, 15))
    job = Job(horloge, tmp_path, copie_distante=False, code=1)
    lancer_boucle(tmp_path, horloge, job, 3)
    assert job.lancements == [utc(JOUR, 15)]
    assert "après aujourd'hui" in caplog.text


def test_p13_marqueur_corrompu_lance_le_job(tmp_path, caplog):
    (tmp_path / sp.MARQUEUR_COPIE_DISTANTE).write_text("{corrompu", encoding="utf-8")
    horloge = Horloge(utc(JOUR, 15))
    job = Job(horloge, tmp_path)
    lancer_boucle(tmp_path, horloge, job, 3)
    assert job.lancements == [utc(JOUR, 15)]
    assert "illisible" in caplog.text
    assert sq.lire_marqueur(tmp_path) == utc(JOUR, 15)  # remplacé par le job


def test_p13_job_a_cheval_sur_minuit_compte_pour_son_jour(tmp_path):
    """Lancé à 23:50, marqueur écrit, fin à 00:05 : réussite (marqueur de CE
    job), aucun échec persisté, prochaine passe à 02:00 ce jour-là."""
    horloge = Horloge(utc(JOUR, 23, 50))
    job = Job(horloge, tmp_path, code=0, duree=timedelta(minutes=15))
    lancer_boucle(tmp_path, horloge, job, 2 * 60 + 10)
    assert job.lancements == [utc(JOUR, 23, 50), DEMAIN_2H]  # pas 01:05
    assert not (tmp_path / sp.MARQUEUR_ECHEC).exists()


def test_p13_marqueur_d_une_passe_precedente_n_est_pas_celui_du_job(tmp_path, caplog):
    """Marqueur antérieur au lancement (passe précédente) : le job qui n'en
    écrit pas est un échec, le journal ne prétend pas le contraire."""
    marquer(tmp_path, utc(JOUR - timedelta(days=1), 23, 0))
    horloge = Horloge(utc(JOUR, 2))
    job = Job(horloge, tmp_path, code=1, copie_distante=False, duree=timedelta(minutes=5))
    sq.boucle(tmp_path, HEURE, 3600, lancer=job, horloge=horloge, dormir=horloge.dormir, tours=1)
    assert job.lancements == [utc(JOUR, 2)]
    assert "aucune copie distante vérifiée par ce job" in caplog.text
    assert "après la copie distante vérifiée" not in caplog.text
    assert sq.lire_echec(tmp_path, horloge()) == utc(JOUR, 2, 5)


def test_p13_marqueur_apparu_pendant_l_attente_sans_redemarrage(tmp_path, caplog):
    """Boucle en attente d'un nouvel essai ; une passe manuelle écrit le
    marqueur du jour : aucun lancement, attente jusqu'à demain, échec retiré."""
    caplog.set_level("INFO")
    horloge = Horloge(utc(JOUR, 2))
    lancements = []

    def lancer():
        lancements.append(horloge())
        return 1  # copie distante en échec : aucun marqueur

    def dormir(secondes):
        horloge.dormir(secondes)
        if horloge() == utc(JOUR, 2, 20):  # passe manuelle à 02:20
            marquer(tmp_path, horloge())

    sq.boucle(tmp_path, HEURE, 3600, lancer=lancer, horloge=horloge, dormir=dormir, tours=24 * 60)
    assert lancements == [utc(JOUR, 2)]  # pas de nouvel essai à 03:00
    assert not (tmp_path / sp.MARQUEUR_ECHEC).exists()
    assert "nouvel essai annulé" in caplog.text


def test_p13_echec_d_hier_redemarrage_apres_l_heure_lance_aussitot(tmp_path):
    sq.ecrire_echec(tmp_path, utc(JOUR - timedelta(days=1), 23, 30))
    horloge = Horloge(utc(JOUR, 15))
    job = Job(horloge, tmp_path)
    lancer_boucle(tmp_path, horloge, job, 3)
    assert job.lancements == [utc(JOUR, 15)]
    assert not (tmp_path / sp.MARQUEUR_ECHEC).exists()


def test_p13_echec_futur_au_demarrage_ignore(tmp_path, caplog):
    sq.ecrire_echec(tmp_path, utc(JOUR, 18))  # horloge reculée
    horloge = Horloge(utc(JOUR, 15))
    job = Job(horloge, tmp_path)
    lancer_boucle(tmp_path, horloge, job, 3)
    assert job.lancements == [utc(JOUR, 15)]
    assert "après maintenant" in caplog.text


def test_p13_ecriture_de_l_echec_impossible_la_boucle_continue(tmp_path, monkeypatch, caplog):
    def refuser(*_a, **_k):
        raise OSError(28, "disque plein simulé")

    monkeypatch.setattr(sq, "ecrire_atomique_0600", refuser)
    horloge = Horloge(utc(JOUR, 2))
    job = Job(horloge, tmp_path, code=1, copie_distante=False, duree=timedelta(0))
    lancer_boucle(tmp_path, horloge, job, 70)
    assert job.lancements == [utc(JOUR, 2), utc(JOUR, 3)]  # nouvel essai horaire en mémoire
    assert f"Marqueur {sp.MARQUEUR_ECHEC} non écrit" in caplog.text
    assert "échec plus ancien encore présent" in caplog.text


def test_p13_retrait_de_l_echec_impossible_la_boucle_continue(tmp_path, monkeypatch, caplog):
    sq.ecrire_echec(tmp_path, utc(JOUR, 1, 30))
    unlink = type(tmp_path).unlink

    def refuser(self, *a, **k):
        if self.name == sp.MARQUEUR_ECHEC:
            raise OSError(28, "refus simulé")
        return unlink(self, *a, **k)

    monkeypatch.setattr(type(tmp_path), "unlink", refuser)
    horloge = Horloge(utc(JOUR, 2, 30))
    job = Job(horloge, tmp_path, code=0)
    lancer_boucle(tmp_path, horloge, job, 60)
    assert job.lancements == [utc(JOUR, 2, 30)]  # réussite comptée, pas de nouvel essai
    assert f"Marqueur {sp.MARQUEUR_ECHEC} non retiré" in caplog.text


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
