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
    with pytest.raises(prov.ProvisionnementRefuse, match="ignoré par git"):
        prov.cible_sortie(tmp_path_factory.mktemp("hors_depot") / ".env.pg")
    assert prov.cible_sortie(depot / ".env.pg") == (depot / ".env.pg").resolve()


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
