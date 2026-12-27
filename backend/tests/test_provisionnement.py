"""Story 7.2-B1 : parties du provisionnement et de la garde testables sans
PostgreSQL (lecture et écriture du fichier de sortie, URL, refus de cible,
erreurs sans secret, échappement de test). Les cas sur un vrai serveur sont
dans test_postgresql_comptes.py."""

import subprocess
import sys
from pathlib import Path

import pytest

import conftest
from app.data import comptes_postgresql as comptes

prov = conftest._charger_provisionnement()

URL_API = "postgresql+psycopg://api_user:secretapi@h:5432/hippique"
URL_COTES = "postgresql+psycopg://cotes_user:secretcotes@h:5432/hippique"


@pytest.fixture
def depot(tmp_path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text(".env\n.env.*\n", encoding="utf-8")
    return tmp_path


def test_lecture_tolere_export_espaces_et_guillemets(tmp_path):
    fichier = tmp_path / ".env.pg"
    fichier.write_text(
        "AUTRE=1\n"
        f"export DATABASE_URL_API = '{URL_API}'\n"
        f'DATABASE_URL_COTES="{URL_COTES}"\n'
        "DATABASE_URL_INGESTION=postgresql+psycopg://pas_le_bon:x@h:5432/hippique\n",
        encoding="utf-8",
    )
    assert prov.lire_mots_de_passe(fichier) == {"api_user": "secretapi", "cotes_user": "secretcotes"}


def test_reecriture_retire_toute_ancienne_definition(tmp_path):
    fichier = tmp_path / ".env.pg"
    fichier.write_text(
        "AUTRE=1\n"
        "export DATABASE_URL_API = 'ancienne'\n"
        "DATABASE_URL_API=ancienne2\n"
        "  DATABASE_URL_API =\"ancienne3\"\n"
        "# commentaire\n",
        encoding="utf-8",
    )
    prov.ecrire_sortie(fichier, {"DATABASE_URL_API": URL_API})
    assert fichier.read_text(encoding="utf-8").splitlines() == [
        "AUTRE=1", "# commentaire", f"DATABASE_URL_API={URL_API}"]
    assert not fichier.with_name(".env.pg.tmp").exists()


@pytest.mark.parametrize("hote, attendu", [
    ("postgres", "@postgres:5432/"),
    ("::1", "@[::1]:5432/"),
    ("[::1]", "@[::1]:5432/"),
    ("fe80::1%eth0", "@[fe80::1%eth0]:5432/"),
])
def test_hote_ipv6_entre_crochets(hote, attendu):
    assert attendu in prov.url_utilisateur("api_user", "m-d_p", hote, 5432, "hippique")


def test_cible_lien_symbolique_refusee(depot):
    vrai = depot / ".env.vrai"
    vrai.write_text("", encoding="utf-8")
    lien = depot / ".env.lien"
    try:
        lien.symlink_to(vrai)
    except (OSError, NotImplementedError):
        pytest.skip("liens symboliques indisponibles (Windows sans le mode développeur)")
    with pytest.raises(prov.ProvisionnementRefuse, match="lien symbolique"):
        prov.cible_sortie(lien)


def test_cible_non_ignoree_ou_hors_depot_refusee(depot, tmp_path_factory):
    with pytest.raises(prov.ProvisionnementRefuse, match="ignoré par git"):
        prov.cible_sortie(depot / "sortie.txt")
    # Story 7.2-B2b : hors de tout dépôt, refus sauf --hors-depot.
    hors_depot = tmp_path_factory.mktemp("hors_depot")
    assert not prov.dans_un_depot(hors_depot / ".env.pg")
    with pytest.raises(prov.ProvisionnementRefuse, match="hors de tout dépôt git"):
        prov.cible_sortie(hors_depot / ".env.pg")
    assert prov.cible_sortie(depot / ".env.pg") == (depot / ".env.pg").resolve()


def test_hors_depot_autorise_hors_de_tout_depot_seulement(depot, tmp_path_factory):
    hors_depot = tmp_path_factory.mktemp("hors_depot")
    assert prov.cible_sortie(hors_depot / "api.env", hors_depot=True) == (hors_depot / "api.env").resolve()
    # Dans un dépôt, --hors-depot ne lève pas la règle git.
    with pytest.raises(prov.ProvisionnementRefuse, match="ignoré par git"):
        prov.cible_sortie(depot / "sortie.txt", hors_depot=True)


def test_dans_un_depot_reconnait_le_fichier_git_d_un_worktree(tmp_path):
    (tmp_path / ".git").write_text("gitdir: ailleurs\n", encoding="utf-8")
    (tmp_path / "secrets").mkdir()
    assert prov.dans_un_depot(tmp_path / "secrets" / "api.env")


# -- story 7.2-B2b : un fichier par service

URLS = {cle: f"postgresql+psycopg://{u}:mdp-{cle.lower()}@postgres:5432/hippique"
        for cle, (u, _role) in comptes.COMPTES_LOGIN.items()}


def test_fichiers_services_ne_contiennent_que_leurs_cles(tmp_path_factory):
    dossier = tmp_path_factory.mktemp("secrets")
    (dossier / "api.env").write_text("ANCIENNE=1\nDATABASE_URL_COTES=fuite\n", encoding="utf-8")
    prov.ecrire_services(prov.cibles_services(dossier, hors_depot=True), URLS)
    lu = {f.name: f.read_text(encoding="utf-8").splitlines() for f in dossier.iterdir()}
    assert lu == {
        "api.env": [f"DATABASE_URL={URLS['API']}", f"DATABASE_URL_MIGRATION={URLS['MIGRATION']}"],
        "ingestion.env": [f"DATABASE_URL={URLS['INGESTION']}"],
        "cotes.env": [f"DATABASE_URL={URLS['COTES']}"],
        "pronostics.env": [f"DATABASE_URL={URLS['PRONOSTICS']}"],
        "sauvegarde.env": [f"DATABASE_URL_SAUVEGARDE={URLS['SAUVEGARDE']}"],
        "migration.env": [f"DATABASE_URL_MIGRATION={URLS['MIGRATION']}"],
    }
    # Aucune URL d'un autre service : chaque mot de passe n'apparaît que dans son fichier.
    for nom, lignes in lu.items():
        cles = set(prov.FICHIERS_SERVICES[nom].values())
        for cle, url in URLS.items():
            assert (url in "\n".join(lignes)) == (cle in cles), (nom, cle)


@pytest.mark.skipif(sys.platform == "win32", reason="mode 0600 non appliqué sous Windows (droits NTFS)")
def test_fichiers_services_en_mode_0600(tmp_path_factory):
    dossier = tmp_path_factory.mktemp("secrets")
    prov.ecrire_services(prov.cibles_services(dossier, hors_depot=True), URLS)
    assert {oct(f.stat().st_mode & 0o777) for f in dossier.iterdir()} == {"0o600"}


def test_cles_des_fichiers_services_existent():
    for cles in prov.FICHIERS_SERVICES.values():
        assert set(cles.values()) <= set(comptes.COMPTES_LOGIN)


def test_dossier_services_absent_refuse(depot):
    with pytest.raises(prov.ProvisionnementRefuse, match="Dossier absent"):
        prov.cibles_services(depot / "absent")


def test_provisionnement_en_conteneur_sans_hors_depot_refuse(tmp_path_factory, monkeypatch, caplog):
    """Conteneur sans git : pas de .git, pas de --hors-depot -> refus, rien
    d'écrit, code 1, avant toute connexion."""
    dossier = tmp_path_factory.mktemp("secrets")
    monkeypatch.setenv(prov.VARIABLE_URL_ADMIN, "postgresql+psycopg://postgres:SECRETADMIN@127.0.0.1:1/postgres")
    connexions = []
    monkeypatch.setattr(prov.psycopg, "connect", lambda *a, **k: connexions.append(a))
    code = prov.main(["--sortie", str(dossier / "provisionnement.env"), "--sortie-services", str(dossier),
                      "--hote", "postgres", "--port", "5432", "--base", "hippique"])
    assert code == 1
    assert "Provisionnement refusé" in caplog.text and "--hors-depot" in caplog.text
    assert list(dossier.iterdir()) == []
    assert connexions == []
    assert "SECRETADMIN" not in caplog.text


def test_dossier_services_dans_un_depot_doit_etre_ignore(depot, monkeypatch, caplog):
    """Le dossier de --sortie-services suit la règle git, fichier par fichier."""
    (depot / "secrets").mkdir()
    monkeypatch.setenv(prov.VARIABLE_URL_ADMIN, "postgresql+psycopg://postgres:x@127.0.0.1:1/postgres")
    monkeypatch.setattr(prov.psycopg, "connect", lambda *a, **k: pytest.fail("connexion avant refus"))
    code = prov.main(["--sortie", str(depot / ".env.pg"), "--sortie-services", str(depot / "secrets"),
                      "--hote", "postgres", "--port", "5432", "--base", "hippique"])
    assert code == 1
    assert "ignoré par git" in caplog.text
    assert list((depot / "secrets").iterdir()) == [] and not (depot / ".env.pg").exists()


@pytest.mark.parametrize("url_admin", [
    "postgresql+psycopg://postgres:SECRETADMIN@hote:pasunport/postgres",
    "pas-une-url SECRETADMIN",
    "postgresql+psycopg://postgres:SECRETADMIN@127.0.0.1:1/postgres",  # connexion impossible
])
def test_echec_sans_secret_ni_trace(depot, monkeypatch, capsys, caplog, url_admin):
    monkeypatch.setenv(prov.VARIABLE_URL_ADMIN, url_admin)
    caplog.set_level("DEBUG")

    code = prov.main(["--sortie", str(depot / ".env.pg"), "--hote", "h", "--port", "5432", "--base", "b"])

    assert code == 1
    sorties = capsys.readouterr()
    traces = sorties.out + sorties.err + caplog.text
    assert "SECRETADMIN" not in traces
    assert "Traceback" not in traces
    assert "Provisionnement en échec" in caplog.text
    assert not (depot / ".env.pg").exists()


def test_url_admin_absente(monkeypatch, depot, caplog):
    monkeypatch.delenv(prov.VARIABLE_URL_ADMIN, raising=False)
    assert prov.main(["--sortie", str(depot / ".env.pg"), "--hote", "h", "--port", "1", "--base", "b"]) == 1
    assert "POSTGRES_ADMIN_URL absente" in caplog.text


# -- échappement de test de la garde

@pytest.fixture
def echappement(monkeypatch):
    monkeypatch.setenv(comptes.VARIABLE_ECHAPPEMENT, comptes.VALEUR_ECHAPPEMENT)
    monkeypatch.delenv("APP_ENV", raising=False)


def test_echappement_actif_sous_pytest_hors_production(echappement):
    assert comptes.echappement_actif()


@pytest.mark.parametrize("app_env", ["production", "prod", " Production "])
def test_echappement_ignore_en_production(echappement, monkeypatch, caplog, app_env):
    monkeypatch.setenv("APP_ENV", app_env)
    assert not comptes.echappement_actif()
    assert "ignorée" in caplog.text


def test_echappement_ignore_hors_de_pytest(echappement, monkeypatch, caplog):
    monkeypatch.delitem(sys.modules, "pytest")
    assert not comptes.echappement_actif()
    assert "hors des tests" in caplog.text


def test_echappement_exige_la_valeur_exacte(monkeypatch):
    monkeypatch.setenv(comptes.VARIABLE_ECHAPPEMENT, "1")
    monkeypatch.delenv("APP_ENV", raising=False)
    assert not comptes.echappement_actif()


def test_acces_restreint_et_garde_partagent_les_environnements_de_production():
    from app import environnement
    from app.api import acces_restreint

    assert acces_restreint.ENVIRONNEMENTS_PRODUCTION is environnement.ENVIRONNEMENTS_PRODUCTION
    assert environnement.est_production("prod") and not environnement.est_production("")


def test_chemin_relatif_dans_un_depot_suit_la_regle_git_meme_avec_hors_depot(depot, monkeypatch):
    """Un --sortie relatif (lancé depuis un sous-dossier) remonte jusqu'au
    .git : --hors-depot ne lève pas la règle git."""
    (depot / "backend").mkdir()
    monkeypatch.chdir(depot / "backend")
    with pytest.raises(prov.ProvisionnementRefuse, match="ignoré par git"):
        prov.cible_sortie(Path("sortie.txt"), hors_depot=True)
    assert prov.cible_sortie(Path(".env.pg"), hors_depot=True) == (depot / "backend" / ".env.pg").resolve()
    assert prov.cible_sortie(Path(".env.pg")).is_absolute()


def test_hors_depot_rend_le_chemin_resolu(tmp_path_factory, monkeypatch):
    dossier = tmp_path_factory.mktemp("hors_depot")
    monkeypatch.chdir(dossier)
    assert prov.cible_sortie(Path("ref.env"), hors_depot=True) == (dossier / "ref.env").resolve()


def test_reference_egale_a_un_fichier_service_refusee(tmp_path_factory, monkeypatch, caplog):
    dossier = tmp_path_factory.mktemp("secrets")
    monkeypatch.setenv(prov.VARIABLE_URL_ADMIN, "postgresql+psycopg://postgres:x@127.0.0.1:1/postgres")
    monkeypatch.setattr(prov.psycopg, "connect", lambda *a, **k: pytest.fail("connexion avant refus"))
    code = prov.main(["--sortie", str(dossier / "api.env"), "--sortie-services", str(dossier), "--hors-depot",
                      "--hote", "postgres", "--port", "5432", "--base", "hippique"])
    assert code == 1
    assert "aussi un fichier de --sortie-services" in caplog.text
    assert list(dossier.iterdir()) == []
