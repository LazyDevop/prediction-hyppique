"""Story 7.2-B2b : configuration résolue des deux modes du compose.

`docker compose config --format json` sur une copie temporaire des fichiers
du dépôt, avec des secrets factices (jamais les vrais). Rien n'est démarré,
aucun conteneur ni volume n'est créé. Ignoré si Docker Compose est absent."""

import json
import re
import os
import shutil
import subprocess
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[2]
BASE = "docker-compose.yml"
SURCOUCHE = "docker-compose.postgresql.yml"
PROJET = "b2b-test-config"  # jamais `prediction-hyppique`
URL_SQLITE = "sqlite:////app/data/hippique.db"
SERVICES_APP = ("api", "ingestion", "cotes", "pronostics", "rebuild")
LIMITES = {"api": 512, "ingestion": 384, "cotes": 256, "pronostics": 640}
AGES_MAX = {"ingestion": "3600", "cotes": "600", "pronostics": "1800", "sauvegarde": "7200"}


def _url(utilisateur: str) -> str:
    return f"postgresql+psycopg://{utilisateur}:factice-{utilisateur}@postgres:5432/hippique"


SECRETS = {
    "postgresql/admin.env": {"POSTGRES_PASSWORD": "factice-admin",
                             "POSTGRES_ADMIN_URL": "postgresql://postgres:factice-admin@postgres:5432/postgres"},
    "postgresql/api.env": {"DATABASE_URL": _url("api_user"), "DATABASE_URL_MIGRATION": _url("migration_user")},
    "postgresql/ingestion.env": {"DATABASE_URL": _url("ingestion_user")},
    "postgresql/cotes.env": {"DATABASE_URL": _url("cotes_user")},
    "postgresql/pronostics.env": {"DATABASE_URL": _url("pronostics_user")},
    "postgresql/sauvegarde.env": {"DATABASE_URL_SAUVEGARDE": _url("sauvegarde_user")},
    "postgresql/migration.env": {"DATABASE_URL_MIGRATION": _url("migration_user")},
    "sauvegarde/rclone.env": {"SAUVEGARDE_DISTANT": "distant:factice", "RCLONE_CONFIG_DISTANT_TYPE": "s3"},
}
URL_ATTENDUE = {"api": _url("api_user"), "ingestion": _url("ingestion_user"), "cotes": _url("cotes_user"),
                "pronostics": _url("pronostics_user"), "rebuild": _url("ingestion_user")}


SECRETS_PAR_SERVICE = {"DATABASE_URL", "DATABASE_URL_MIGRATION"}


def _compose_disponible() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        return subprocess.run(["docker", "compose", "version"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


avec_compose = pytest.mark.skipif(not _compose_disponible(), reason="Docker Compose absent")


@pytest.fixture
def copie(tmp_path) -> Path:
    for nom in (BASE, SURCOUCHE):
        shutil.copy(RACINE / nom, tmp_path / nom)
    for relatif, variables in SECRETS.items():
        chemin = tmp_path / "secrets" / relatif
        chemin.parent.mkdir(parents=True, exist_ok=True)
        chemin.write_text("".join(f"{k}={v}\n" for k, v in variables.items()), encoding="utf-8")
    (tmp_path / "secrets" / "sauvegarde" / "sauvegarde.pub").write_text("age1factice\n", encoding="utf-8")
    return tmp_path


def _config(dossier: Path, *fichiers: str, profil: bool = False) -> subprocess.CompletedProcess:
    commande = ["docker", "compose", "-p", PROJET]
    for fichier in fichiers:
        commande += ["-f", fichier]
    if profil:
        commande += ["--profile", "outils"]
    return subprocess.run(commande + ["config", "--format", "json"], cwd=dossier, capture_output=True, text=True,
                          timeout=120, env=_env_sans_compose())


def _env_sans_compose() -> dict:
    return {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}


def _charger(dossier: Path, *fichiers: str, profil: bool = False) -> dict:
    resultat = _config(dossier, *fichiers, profil=profil)
    assert resultat.returncode == 0, resultat.stderr
    return json.loads(resultat.stdout)


def _mio(valeur) -> int:
    return int(valeur) // (1024 * 1024)


def _durcissement_commun(services: dict) -> None:
    for nom in SERVICES_APP:
        service = services[nom]
        assert service["init"] is True, nom
        assert service["stop_grace_period"] == "20s", nom
        assert service["environment"]["APP_ENV"] == "production", nom
    for nom, limite in LIMITES.items():
        assert _mio(services[nom]["mem_limit"]) == limite, nom
    assert "mem_limit" not in services["rebuild"]
    assert "/health" in " ".join(services["api"]["healthcheck"]["test"])
    for nom in ("ingestion", "cotes", "pronostics"):
        test = services[nom]["healthcheck"]["test"]
        assert test[-3:] == ["app.jobs.battement", "--age-max", AGES_MAX[nom]], (nom, test)


def _aucun_socket_docker(config: dict) -> None:
    assert "docker.sock" not in json.dumps(config)


@avec_compose
def test_mode_sqlite_inchange_sauf_durcissement(copie):
    config = _charger(copie, BASE)
    services = config["services"]
    assert set(services) == set(SERVICES_APP)
    for nom in SERVICES_APP:
        assert services[nom]["environment"]["DATABASE_URL"] == URL_SQLITE, nom
        assert [v["source"] for v in services[nom]["volumes"]][0] == "hippique_data"
    assert set(config["volumes"]) == {"hippique_data"}
    assert services["api"]["ports"][0]["published"] == "8000"
    _durcissement_commun(services)
    _aucun_socket_docker(config)


@avec_compose
def test_mode_postgresql_une_url_par_service(copie):
    config = _charger(copie, BASE, SURCOUCHE, profil=True)
    services = config["services"]
    texte = json.dumps(config)
    assert "sqlite" not in texte.lower()
    _aucun_socket_docker(config)
    _durcissement_commun(services)

    postgres = services["postgres"]
    assert not postgres.get("ports"), "PostgreSQL ne doit être publié sur aucun port"
    assert postgres["image"].startswith("postgres:17.12@sha256:")
    assert postgres["init"] is True and _mio(postgres["mem_limit"]) == 768
    assert "pg_isready" in postgres["healthcheck"]["test"]
    for reglage in ("shared_buffers=256MB", "effective_cache_size=768MB", "work_mem=8MB",
                    "maintenance_work_mem=128MB", "max_connections=60"):
        assert reglage in postgres["command"]
    assert any(v["source"] == "hippique_pgdata" for v in postgres["volumes"])

    # Chaque service n'a que son URL : celles des autres n'apparaissent pas.
    toutes = {s["environment"].get("DATABASE_URL") for s in services.values()} - {None}
    for nom, attendue in URL_ATTENDUE.items():
        env = services[nom]["environment"]
        assert env["DATABASE_URL"] == attendue, nom
        autres = [v for v in env.values() if v in toutes and v != attendue]
        assert autres == [], nom
        assert not any(k.startswith("DATABASE_URL_") and k != "DATABASE_URL_MIGRATION" for k in env), nom
        assert ("DATABASE_URL_MIGRATION" in env) == (nom == "api"), nom
    assert services["api"]["depends_on"]["postgres"]["condition"] == "service_healthy"
    for nom in ("ingestion", "cotes", "pronostics", "rebuild"):
        assert services[nom]["depends_on"]["api"]["condition"] == "service_healthy", nom

    sauvegarde = services["sauvegarde"]
    env = sauvegarde["environment"]
    assert env["DATABASE_URL_SAUVEGARDE"] == _url("sauvegarde_user")
    assert "DATABASE_URL" not in env and "DATABASE_URL_MIGRATION" not in env
    assert env["SAUVEGARDE_CLE_PUBLIQUE_FICHIER"] == "/cles/sauvegarde.pub"
    assert env["SAUVEGARDE_HEURE"] == "2"
    assert env["APP_ENV"] == "production"
    assert sauvegarde["command"] == ["python", "-m", "app.jobs.sauvegarde_quotidienne"]
    assert sauvegarde["init"] is True and _mio(sauvegarde["mem_limit"]) == 256
    assert sauvegarde["healthcheck"]["test"][-1] == AGES_MAX["sauvegarde"]
    assert sauvegarde["build"]["dockerfile"] == "Dockerfile.sauvegarde"
    cle = next(v for v in sauvegarde["volumes"] if v["target"] == "/cles/sauvegarde.pub")
    assert cle["read_only"] is True and cle["type"] == "bind"
    assert any(v["source"] == "hippique_sauvegardes" and v["target"] == "/sauvegardes"
               for v in sauvegarde["volumes"])
    assert {"hippique_data", "hippique_pgdata", "hippique_sauvegardes"} <= set(config["volumes"])

    outils = services["outils"]
    assert outils["profiles"] == ["outils"]
    assert outils["environment"]["DATABASE_URL_MIGRATION"] == _url("migration_user")
    assert "DATABASE_URL" not in outils["environment"]
    assert any(v["source"] == "hippique_data" for v in outils["volumes"])
    provisionnement = services["provisionnement"]
    assert provisionnement["profiles"] == ["outils"]
    assert "--hors-depot" in provisionnement["command"] and "--sortie-services" in provisionnement["command"]
    assert [v["target"] for v in provisionnement["volumes"]] == ["/secrets"]
    for nom in SERVICES_APP + ("sauvegarde", "outils"):
        assert "POSTGRES_PASSWORD" not in services[nom]["environment"], nom


@avec_compose
def test_sans_profil_les_outils_ne_demarrent_pas(copie):
    services = _charger(copie, BASE, SURCOUCHE)["services"]
    assert "outils" not in services and "provisionnement" not in services
    assert {"postgres", "sauvegarde"} <= set(services)


@avec_compose
def test_fichier_de_secret_absent_nomme(copie):
    (copie / "secrets" / "postgresql" / "api.env").unlink()
    resultat = _config(copie, BASE, SURCOUCHE)
    assert resultat.returncode != 0
    assert "api.env" in resultat.stderr


@avec_compose
def test_environnement_non_secret_identique_dans_les_deux_modes(copie):
    """Le `!override` de la surcouche répète toutes les variables non
    secrètes du mode SQLite : seules les URL changent."""
    sqlite = _charger(copie, BASE)["services"]
    postgresql = _charger(copie, BASE, SURCOUCHE)["services"]
    for nom in SERVICES_APP:
        sans_url = {k: v for k, v in sqlite[nom]["environment"].items() if k != "DATABASE_URL"}
        sans_secret = {k: v for k, v in postgresql[nom]["environment"].items() if k not in SECRETS_PAR_SERVICE}
        assert sans_secret == sans_url, nom


# -- sans Docker : lecture YAML brute (garantie P10 même sans Compose)

def _lire_yaml(nom: str) -> dict:
    yaml = pytest.importorskip("yaml", reason="PyYAML absent (requirements-dev.txt)")

    class Chargeur(yaml.SafeLoader):
        pass

    def _etiquette_compose(chargeur, _suffixe, noeud):
        # `!override`, `!reset` : on garde la valeur telle qu'écrite.
        if isinstance(noeud, yaml.MappingNode):
            return chargeur.construct_mapping(noeud, deep=True)
        if isinstance(noeud, yaml.SequenceNode):
            return chargeur.construct_sequence(noeud, deep=True)
        return chargeur.construct_scalar(noeud)

    Chargeur.add_multi_constructor("!", _etiquette_compose)
    return yaml.load((RACINE / nom).read_text(encoding="utf-8"), Loader=Chargeur)


def test_sans_docker_postgres_jamais_publie_et_epingle():
    surcouche = _lire_yaml(SURCOUCHE)
    postgres = surcouche["services"]["postgres"]
    assert "ports" not in postgres and "expose" not in postgres
    assert re.fullmatch(r"postgres:17\.\d+@sha256:[0-9a-f]{64}", postgres["image"]), postgres["image"]
    assert surcouche["services"]["sauvegarde"]["environment"][0] == "APP_ENV=production"
    # Aucun autre fichier ne publie postgres : la base n'en déclare pas.
    assert "postgres" not in _lire_yaml(BASE)["services"]


@pytest.mark.parametrize("nom", [BASE, SURCOUCHE])
def test_sans_docker_aucun_socket_docker(nom):
    assert "docker.sock" not in (RACINE / nom).read_text(encoding="utf-8")
    texte = json.dumps(_lire_yaml(nom))
    assert "docker.sock" not in texte and "/var/run/docker" not in texte
