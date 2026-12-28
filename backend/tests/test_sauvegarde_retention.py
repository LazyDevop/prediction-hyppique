"""Story 7.2-B2a : rétention des sauvegardes (`a_conserver`), noms, simulation.

Fonctions pures et fichiers factices : ni PostgreSQL, ni binaire."""

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.jobs import sauvegarder_postgresql as sp


def t(annee, mois, jour, heure=3, minute=0):
    return datetime(annee, mois, jour, heure, minute, tzinfo=timezone.utc)


def quotidiennes(debut: date, fin: date, heure=3):
    jour, instants = debut, []
    while jour <= fin:
        instants.append(t(jour.year, jour.month, jour.day, heure))
        jour += timedelta(days=1)
    return instants


# -- a_conserver

def test_quotidiennes_sur_sept_mois():
    """Une sauvegarde par jour du 1er juin au 27 décembre 2026 (un dimanche) :
    7 jours, 4 dimanches, 6 premiers du mois."""
    instants = quotidiennes(date(2026, 6, 1), date(2026, 12, 27))
    gardes = sp.a_conserver(instants, date(2026, 12, 27))
    jours = {t(2026, 12, d) for d in range(21, 28)}
    dimanches = {t(2026, 12, 27), t(2026, 12, 20), t(2026, 12, 13), t(2026, 12, 6)}
    premiers = {t(2026, m, 1) for m in range(7, 13)}
    assert gardes == jours | dimanches | premiers
    assert len(gardes) == 7 + 3 + 6  # le dimanche 27 compte aussi dans les jours


def test_quarante_fichiers_sur_sept_mois():
    """Matrice I/O : 40 fichiers quotidiens irréguliers sur 7 mois."""
    instants = []
    for mois in range(6, 13):  # juin à décembre : 5 ou 6 par mois
        for jour in (1, 5, 9, 14, 20, 26):
            instants.append(t(2026, mois, jour))
    instants = sorted(instants)[:40]  # jusqu'au lundi 14 décembre
    assert len(instants) == 40
    aujourd_hui = date(2026, 12, 14)
    gardes = sp.a_conserver(instants, aujourd_hui)
    # 7 jours les plus récents qui ont une sauvegarde.
    jours = set(sorted(instants)[-7:])
    # 4 semaines ISO les plus récentes : aucune sauvegarde un dimanche ->
    # la plus récente de chaque semaine.
    semaines = {t(2026, 12, 14), t(2026, 12, 9), t(2026, 12, 5), t(2026, 11, 26)}
    # 6 mois les plus récents : le 1er de chaque mois, juillet à décembre.
    mois = {t(2026, m, 1) for m in range(7, 13)}
    assert gardes == jours | semaines | mois
    supprimes = sp.a_supprimer(instants, aujourd_hui)
    assert set(supprimes) == set(instants) - gardes
    assert t(2026, 6, 1) in supprimes  # 7e mois en arrière


def test_plus_recente_du_jour_et_dimanche_prefere():
    instants = [t(2026, 12, 27, 1), t(2026, 12, 27, 23), t(2026, 12, 26, 2), t(2026, 12, 28, 4)]
    gardes = sp.a_conserver(instants, date(2026, 12, 28))
    # Lundi 28 (semaine 53) et dimanche 27 (semaine 52) : la plus récente de chaque jour.
    assert t(2026, 12, 27, 1) not in gardes
    assert {t(2026, 12, 27, 23), t(2026, 12, 26, 2), t(2026, 12, 28, 4)} <= gardes


def test_dimanche_prefere_dans_la_semaine():
    # Semaine 51 de 2026 : 14 au 20 décembre ; seul le dimanche 20 est gardé
    # pour la semaine, même si une sauvegarde plus récente n'existe pas après.
    instants = [t(2026, 12, d) for d in (14, 16, 20)] + [t(2027, 1, d) for d in range(4, 12)]
    gardes = sp.a_conserver(instants, date(2027, 1, 11))
    assert t(2026, 12, 20) in gardes and t(2026, 12, 16) not in gardes and t(2026, 12, 14) not in gardes


def test_changement_d_annee_et_semaine_53():
    """2026 a 53 semaines ISO : du lundi 28 décembre 2026 au dimanche
    3 janvier 2027, une seule semaine (2026-W53)."""
    assert date(2027, 1, 1).isocalendar()[:2] == (2026, 53)
    instants = [t(2026, 12, 28), t(2026, 12, 31), t(2027, 1, 1), t(2027, 1, 3),
                t(2026, 12, 20), t(2026, 12, 13), t(2026, 12, 6), t(2026, 11, 29)]
    gardes = sp.a_conserver(instants, date(2027, 1, 3))
    # 7 jours : les 7 plus récents ; semaines : W53 -> dimanche 3 janvier,
    # W51 dimanche 20, W50 dimanche 13, W49 dimanche 6 ; mois : 1er janvier,
    # décembre -> aucun 1er -> le plus récent (31), novembre -> 29.
    assert gardes == set(instants)  # 8 sauvegardes, toutes justifiées
    assert sp.a_supprimer(instants, date(2027, 1, 3)) == []
    mois = sp.a_conserver([t(2026, 11, 29), t(2026, 12, 31), t(2027, 1, 1)] + [t(2027, 1, d) for d in range(2, 12)],
                          date(2027, 1, 11))
    assert t(2026, 12, 31) in mois and t(2026, 11, 29) in mois


def test_trous_ne_font_rien_perdre():
    """Sauvegardes arrêtées 3 semaines : les 7 dernières restent gardées."""
    instants = [t(2026, 11, d) for d in range(1, 8)]
    gardes = sp.a_conserver(instants, date(2026, 11, 30))
    assert gardes == set(instants)


def test_sauvegarde_datee_dans_le_futur_gardee():
    instants = [t(2026, 12, 29)] + quotidiennes(date(2026, 12, 1), date(2026, 12, 27))
    assert t(2026, 12, 29) in sp.a_conserver(instants, date(2026, 12, 27))


def test_protegee_jamais_supprimee():
    instants = quotidiennes(date(2026, 1, 1), date(2026, 12, 27))
    vieille = t(2026, 2, 17)
    assert vieille in sp.a_supprimer(instants, date(2026, 12, 27))
    assert vieille not in sp.a_supprimer(instants, date(2026, 12, 27), protegee=vieille)


def test_liste_vide():
    assert sp.a_conserver([], date(2026, 12, 27)) == set()


# -- noms

def test_noms_et_sauvegardes_completes():
    instant = t(2026, 12, 27, 14, 5)
    assert sp.nom_dump(instant) == "prediction_20261227T140500Z.dump.age"
    assert sp.nom_manifeste_pour(sp.nom_dump(instant)) == "prediction_20261227T140500Z.json"
    assert sp.instant_du_nom("prediction_20261227T140500Z.dump.age") == instant
    assert sp.instant_du_nom("prediction_20261227T140500Z.dump.age.partiel") is None
    noms = ["prediction_20261227T140500Z.dump.age", "prediction_20261227T140500Z.json",
            "prediction_20261226T140500Z.dump.age",  # sans manifeste : incomplète
            "prediction_20261225T140500Z.json",  # sans dump
            "prediction_20261224T140500Z.dump.age.partiel", "prediction_20261224T140500Z.json.partiel",
            "autre.txt"]
    assert sp.sauvegardes_completes(noms) == [instant]


# -- rétention locale sur des fichiers factices

def _factices(dossier: Path, instants):
    for instant in instants:
        for nom in (sp.nom_dump(instant), sp.nom_manifeste_pour(sp.nom_dump(instant))):
            (dossier / nom).write_bytes(b"x")


def test_simulation_ne_supprime_rien(tmp_path, capsys):
    instants = quotidiennes(date(2026, 6, 1), date(2026, 12, 27))
    _factices(tmp_path, instants)
    (tmp_path / "prediction_20261227T050000Z.dump.age.partiel").write_bytes(b"x")
    avant = sorted(p.name for p in tmp_path.iterdir())

    assert sp.simuler_retention(tmp_path, None, date(2026, 12, 27)) == 0

    assert sorted(p.name for p in tmp_path.iterdir()) == avant
    sortie = capsys.readouterr().out
    attendus = sp.a_supprimer(instants, date(2026, 12, 27))
    assert sortie.count("serait supprimé") == 2 * len(attendus)
    assert sp.nom_dump(t(2026, 6, 2)) in sortie and sp.nom_dump(t(2026, 12, 27)) not in sortie


def test_main_simulation(tmp_path, monkeypatch):
    _factices(tmp_path, quotidiennes(date(2026, 1, 1), date(2026, 1, 20)))
    avant = sorted(p.name for p in tmp_path.iterdir())
    monkeypatch.delenv(sp.VARIABLE_DISTANT, raising=False)
    assert sp.main(["--simulation", "--dossier", str(tmp_path)]) == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == avant


def test_retention_locale_applique_a_conserver(tmp_path):
    instants = quotidiennes(date(2026, 6, 1), date(2026, 12, 27))
    _factices(tmp_path, instants)
    (tmp_path / "prediction_20260601T030000Z.dump.age.partiel").write_bytes(b"x")
    sp.retention_locale(tmp_path, date(2026, 12, 27), t(2026, 12, 27), simulation=False)
    restants = sp.sauvegardes_completes(p.name for p in tmp_path.iterdir())
    assert set(restants) == sp.a_conserver(instants, date(2026, 12, 27))
    # La rétention ne touche qu'aux sauvegardes complètes.
    assert (tmp_path / "prediction_20260601T030000Z.dump.age.partiel").exists()


def test_nettoyer_partiels(tmp_path):
    _factices(tmp_path, [t(2026, 12, 26)])
    (tmp_path / "prediction_20261227T030000Z.dump.age.partiel").write_bytes(b"x")
    (tmp_path / "prediction_20261227T030000Z.json.partiel").write_bytes(b"x")
    sp.nettoyer_partiels(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "prediction_20261226T030000Z.dump.age", "prediction_20261226T030000Z.json"]


# -- clé publique

def test_cle_publique(tmp_path):
    fichier = tmp_path / "cle.pub"
    fichier.write_text("# créée le 2026-12-27\nage1" + "q" * 58 + "\n", encoding="utf-8")
    assert sp.lire_destinataires(fichier) == ["age1" + "q" * 58]
    assert sp.empreinte_destinataires(["age1" + "q" * 58]).startswith("sha256:")


@pytest.mark.parametrize("contenu, message", [
    ("AGE-SECRET-KEY-1" + "Q" * 58 + "\n", "clé PRIVÉE"),
    ("pas une clé\n", "une clé publique age"),
    ("", "une clé publique age"),
])
def test_cle_publique_refusee(tmp_path, contenu, message):
    fichier = tmp_path / "cle.pub"
    fichier.write_text(contenu, encoding="utf-8")
    with pytest.raises(sp.ErreurSauvegarde, match=message):
        sp.lire_destinataires(fichier)


def test_cle_publique_avec_bom_acceptee(tmp_path):
    fichier = tmp_path / "cle.pub"
    fichier.write_bytes(b"\xef\xbb\xbfage1" + b"q" * 58 + b"\r\n")
    assert sp.lire_destinataires(fichier) == ["age1" + "q" * 58]


def test_cle_publique_non_utf8_refusee(tmp_path):
    fichier = tmp_path / "cle.pub"
    fichier.write_bytes(b"age1\xe9\xff")
    with pytest.raises(sp.ErreurSauvegarde, match="illisible en UTF-8"):
        sp.lire_destinataires(fichier)


# -- moitiés de paire orphelines

def test_orphelines_plus_anciennes_que_la_plus_ancienne_gardee_supprimees(tmp_path):
    instants = quotidiennes(date(2026, 12, 1), date(2026, 12, 27))
    _factices(tmp_path, instants)
    vieux_dump = sp.nom_dump(t(2026, 1, 3))
    vieux_manifeste = sp.nom_manifeste_pour(sp.nom_dump(t(2026, 1, 4)))
    recent = sp.nom_dump(t(2026, 12, 27, 5))  # passe en cours ou récente : jamais touchée
    for nom in (vieux_dump, vieux_manifeste, recent):
        (tmp_path / nom).write_bytes(b"x")

    supprimes = sp.retention_locale(tmp_path, date(2026, 12, 27), t(2026, 12, 27), simulation=False)

    assert vieux_dump in supprimes and vieux_manifeste in supprimes
    assert not (tmp_path / vieux_dump).exists() and not (tmp_path / vieux_manifeste).exists()
    assert (tmp_path / recent).exists()


def test_plan_retention_sans_sauvegarde_complete_ne_supprime_aucune_orpheline():
    assert sp.plan_retention([sp.nom_dump(t(2020, 1, 1))], date(2026, 12, 27)) == ([], [])


# -- instant, environnement, options d'URL

def test_maintenant_normalise_en_utc():
    paris = timezone(timedelta(hours=1))
    assert sp.utc(datetime(2026, 12, 27, 4, 0, tzinfo=paris)) == t(2026, 12, 27, 3)
    assert sp.utc(datetime(2026, 12, 27, 3, 0)) == t(2026, 12, 27, 3)
    assert sp.nom_dump(sp.utc(datetime(2026, 12, 27, 4, 0, tzinfo=paris))) == "prediction_20261227T030000Z.dump.age"


@pytest.fixture
def environnement_charge(monkeypatch):
    for nom, valeur in {"DATABASE_URL_SAUVEGARDE": "postgresql://u:secret-url@h/b", "DATABASE_URL": "x",
                        "RCLONE_CONFIG_DISTANT_SECRET_ACCESS_KEY": "secret-rclone", "PGPASSWORD": "pg-env",
                        "PGSERVICEFILE": "/x", "AWS_SECRET_ACCESS_KEY": "aws", "SAUVEGARDE_CLE_PUBLIQUE_FICHIER": "/k",
                        "PATH": "/usr/bin", "HOME": "/home/sauvegarde", "LANG": "C.UTF-8"}.items():
        monkeypatch.setenv(nom, valeur)
    for nom in ("LC_ALL", "TZ", "PGCONNECT_TIMEOUT"):
        monkeypatch.delenv(nom, raising=False)


def test_environnements_minimaux_des_sous_processus(environnement_charge):
    pg = sp.env_libpq("postgresql://sauvegarde_user:mdp@db:5432/prediction?sslmode=verify-full&sslrootcert=/ca.pem")
    assert pg == {"PATH": "/usr/bin", "HOME": "/home/sauvegarde", "LANG": "C.UTF-8", "PGHOST": "db",
                  "PGPORT": "5432", "PGUSER": "sauvegarde_user", "PGPASSWORD": "mdp", "PGDATABASE": "prediction",
                  "PGSSLMODE": "verify-full", "PGSSLROOTCERT": "/ca.pem", "PGCONNECT_TIMEOUT": "15"}
    rclone = sp.env_rclone()
    assert rclone["RCLONE_CONFIG_DISTANT_SECRET_ACCESS_KEY"] == "secret-rclone"
    assert not [k for k in rclone if k.startswith(("DATABASE_URL", "PG", "AWS", "SAUVEGARDE"))]
    assert sp.env_age() == {"PATH": "/usr/bin", "HOME": "/home/sauvegarde", "LANG": "C.UTF-8"}


def test_env_libpq_sans_mot_de_passe_dans_l_url_prend_pgpassword(environnement_charge):
    assert sp.env_libpq("postgresql://postgres@127.0.0.1/b")["PGPASSWORD"] == "pg-env"


@pytest.mark.parametrize("requete", ["application_name=x", "sslmode=require&options=-c%20x", "service=prod"])
def test_option_d_url_inconnue_refusee(requete):
    with pytest.raises(sp.ErreurSauvegarde, match="non prises en charge"):
        sp.env_libpq(f"postgresql://u:p@h/b?{requete}")


# -- verrou et espace disque

def test_verrou_exclusif(tmp_path):
    premier, second = sp.Verrou(tmp_path), sp.Verrou(tmp_path)
    premier.prendre()
    contenu = (tmp_path / sp.VERROU).read_text(encoding="utf-8")
    assert contenu.startswith("pid ")
    with pytest.raises(sp.ErreurSauvegarde, match="une autre sauvegarde tourne") as erreur:
        second.prendre()
    assert sp.VERROU in str(erreur.value) and "12 h" not in str(erreur.value)
    second.liberer()  # jamais pris : ne retire pas le verrou du premier
    assert (tmp_path / sp.VERROU).exists()
    premier.liberer()
    assert not (tmp_path / sp.VERROU).exists()


def test_verrou_perime_signale_jamais_retire(tmp_path):
    import os
    import time
    chemin = tmp_path / sp.VERROU
    chemin.write_text("pid 1 depuis 2026-12-26T03:00:00Z\n", encoding="utf-8")
    vieux = time.time() - 13 * 3600
    os.utime(chemin, (vieux, vieux))
    with pytest.raises(sp.ErreurSauvegarde, match="plus de 12 h") as erreur:
        sp.Verrou(tmp_path).prendre()
    assert "supprimer" in str(erreur.value) and "à la main" in str(erreur.value)
    assert chemin.exists()


def test_espace_disque_insuffisant(tmp_path, monkeypatch):
    from collections import namedtuple
    Usage = namedtuple("Usage", "total used free")
    (tmp_path / sp.nom_dump(t(2026, 12, 26))).write_bytes(b"x" * 1000)
    monkeypatch.setattr(sp.shutil, "disk_usage", lambda _d: Usage(10 ** 6, 0, 1999))
    with pytest.raises(sp.ErreurSauvegarde, match="2 × la dernière sauvegarde"):
        sp.verifier_espace(tmp_path)
    monkeypatch.setattr(sp.shutil, "disk_usage", lambda _d: Usage(10 ** 6, 0, 2000))
    assert sp.verifier_espace(tmp_path) == 2000


def test_espace_minimal_sans_sauvegarde(tmp_path, monkeypatch):
    from collections import namedtuple
    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(sp.shutil, "disk_usage", lambda _d: Usage(10 ** 12, 0, 10 ** 6))
    with pytest.raises(sp.ErreurSauvegarde, match=sp.VARIABLE_ESPACE):
        sp.verifier_espace(tmp_path)
    monkeypatch.setenv(sp.VARIABLE_ESPACE, "1000")
    assert sp.verifier_espace(tmp_path) == 1000


# -- manifeste (outil de restauration, sans serveur)

def _manifeste_valide():
    return {"format": 1, "fichier": "prediction_20261227T030000Z.dump.age", "cree_le": "2026-12-27T03:00:00Z",
            "taille": 10, "sha256": "a" * 64, "serveur": "17.7 (Debian 17.7-1.pgdg13+1)", "base": "prediction",
            "revision": "0007", "lignes": {"courses.courses": 1}, "colonnes": "b" * 64, "agregats": {"m": "c"},
            "destinataire": "sha256:0123456789abcdef", "destinataires": ["sha256:0123456789abcdef"]}


@pytest.mark.parametrize("modifier, champ", [
    (lambda m: m.update(format=2), "format"),
    (lambda m: m.update(format="1"), "format"),
    (lambda m: m.pop("sha256"), "sha256"),
    (lambda m: m.update(sha256=12), "sha256"),
    (lambda m: m.update(sha256="z" * 64), "sha256"),
    (lambda m: m.update(taille="10"), "taille"),
    (lambda m: m.update(taille=True), "taille"),
    (lambda m: m.update(revision=7), "revision"),
    (lambda m: m.update(lignes=[]), "lignes"),
    (lambda m: m.update(lignes={"t": "1"}), "lignes"),
    (lambda m: m.pop("colonnes"), "colonnes"),
    (lambda m: m.update(agregats=None), "agregats"),
    (lambda m: m.update(destinataires="x"), "destinataires"),
    (lambda m: m.update(serveur="inconnu"), "serveur"),
])
def test_manifeste_invalide_refuse_en_nommant_le_champ(modifier, champ):
    from app.jobs import restaurer_postgresql as rp
    manifeste = _manifeste_valide()
    rp.valider_manifeste(manifeste, "m.json")
    modifier(manifeste)
    with pytest.raises(rp.Refus, match=f"champ {champ}"):
        rp.valider_manifeste(manifeste, "m.json")


def test_manifeste_non_objet_refuse():
    from app.jobs import restaurer_postgresql as rp
    with pytest.raises(rp.Refus, match="objet JSON attendu"):
        rp.valider_manifeste([1], "m.json")


def test_revision_ou_serveur_incompatibles_refuses():
    from app.data import migration
    from app.jobs import restaurer_postgresql as rp
    manifeste = _manifeste_valide()
    manifeste["revision"] = migration.revision_head()
    rp.verifier_compatibilite(manifeste, 170007)
    rp.verifier_compatibilite(manifeste, 180001)
    with pytest.raises(rp.Refus, match="plus ancien"):
        rp.verifier_compatibilite(manifeste, 160010)
    manifeste.update(revision="0001", outil_commit="abc1234")
    with pytest.raises(rp.Refus, match="restaurer avec le code de cette révision \\(commit abc1234"):
        rp.verifier_compatibilite(manifeste, 170007)


def test_refus_de_scellement_exige_le_message_du_trigger():
    from types import SimpleNamespace
    from app.jobs import restaurer_postgresql as rp

    def erreur(sqlstate, message):
        return SimpleNamespace(sqlstate=sqlstate, diag=SimpleNamespace(message_primary=message))

    assert rp.est_refus_de_scellement(erreur(
        "23514", "Pronostic 4 scellé : aucune ligne ne s'ajoute à un run déjà validé"))
    assert not rp.est_refus_de_scellement(erreur(
        "23514", 'new row for relation "prediction_chevaux" violates check constraint "x"'))
    assert not rp.est_refus_de_scellement(erreur("23505", "aucune ligne ne s'ajoute à un run déjà validé"))
