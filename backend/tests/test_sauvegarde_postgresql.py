"""Story 7.2-B2a : sauvegarde chiffrée et restauration vérifiée.

Matrice I/O de la spec (_bmad-output/implementation-artifacts/
spec-7-2b2a-sauvegarde-chiffree.md), sur un serveur provisionné par
`scripts/provisionner_postgresql.py` (base `test72a_<pid>_sauvegarde`,
migrée par `migration_user`, quelques lignes écrites par les utilisateurs de
service), avec un vrai `sauvegarde_user`. Les tests du compte lui-même sont
dans test_postgresql_comptes.py.

- Sans TEST_POSTGRES_URL : tout le module est ignoré, avec la raison.
- Sans `pg_dump`, `pg_restore`, `age`, `age-keygen` ou `rclone` : les tests
  qui les lancent sont ignorés, avec la raison ; ils tournent dans l'image
  `backend/Dockerfile.sauvegarde` (docs/sauvegarde-postgresql.md).
- Restauration : `TEST_RESTAURATION_URL`, URL super-utilisateur d'une
  instance PostgreSQL neuve et jetable (la restauration refuse une instance
  qui contient des bases ou des utilisateurs de l'application, donc celle de
  TEST_POSTGRES_URL) ; sans elle, les tests de restauration sont ignorés,
  avec la raison.
- Stockage distant : `TEST_SAUVEGARDE_DISTANT` (ex. `minio:sauvegardes`,
  identifiants par `RCLONE_CONFIG_MINIO_*`) ; sinon un remote rclone de type
  `local` dans un dossier temporaire (même chemin de code)."""

import itertools
import json
import os
import secrets
import shutil
import subprocess
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict
from urllib.parse import unquote, urlsplit

import psycopg
import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

import conftest
from app.data import comptes_postgresql as comptes
from app.data import migration
from app.data.base_donnees import creer_moteur
from app.data.pmu_client import CourseInfo, PartantInfo
from app.data.repository import Repository
from app.jobs import restaurer_postgresql as rp
from app.jobs import sauvegarder_postgresql as sp

pytestmark = pytest.mark.skipif(not conftest.postgres_actif(), reason=conftest.RAISON_SANS_POSTGRES)

BASE = f"{conftest.PREFIXE_BASES}sauvegarde"
BINAIRES = ("pg_dump", "pg_restore", "age", "age-keygen", "rclone")
MANQUANTS = [b for b in BINAIRES if shutil.which(b) is None]
avec_binaires = pytest.mark.skipif(
    bool(MANQUANTS),
    reason=f"{', '.join(MANQUANTS)} absent(s) : tests lancés dans l'image backend/Dockerfile.sauvegarde "
           "(docs/sauvegarde-postgresql.md)")
URL_RESTAURATION = os.environ.get("TEST_RESTAURATION_URL")
avec_restauration = pytest.mark.skipif(
    bool(MANQUANTS) or not URL_RESTAURATION,
    reason="restauration : binaires de l'image et TEST_RESTAURATION_URL (instance neuve et jetable) exigés "
           "(docs/sauvegarde-postgresql.md)")
avec_sh = pytest.mark.skipif(os.name == "nt" or shutil.which("sh") is None,
                             reason="faux binaires en sh : lancés dans l'image")
_restaurees = itertools.count()


# -- aides

def urls(sortie: Path) -> Dict[str, str]:
    trouvees = {}
    for ligne in sortie.read_text(encoding="utf-8").splitlines():
        nom, _sep, valeur = ligne.partition("=")
        if nom.startswith(comptes.PREFIXE_VARIABLE_URL):
            trouvees[nom[len(comptes.PREFIXE_VARIABLE_URL):]] = valeur
    return trouvees


def secrets_connus(sortie: Path, cles: Dict[str, Path]) -> list:
    """Mots de passe du fichier, URL d'administration, clé privée, secret
    rclone : rien de tout cela ne doit apparaître dans les traces."""
    valeurs = [unquote(urlsplit(u).password) for u in urls(sortie).values()]
    valeurs.append(conftest.URL_POSTGRES_TEST)
    if URL_RESTAURATION:
        valeurs.append(URL_RESTAURATION)
        valeurs.append(unquote(urlsplit(URL_RESTAURATION).password or ""))
    if cles:
        valeurs.extend(l for l in cles["privee"].read_text().splitlines() if l.startswith("AGE-SECRET-KEY-"))
    valeurs.extend(v for k, v in os.environ.items() if k.startswith("RCLONE_CONFIG_") and "SECRET" in k and v)
    return [v for v in valeurs if v]


def cible(nom: str) -> str:
    return make_url(URL_RESTAURATION).set(database=nom).render_as_string(hide_password=False)


def _admin_restauration():
    return psycopg.connect(rp._conninfo(URL_RESTAURATION, "postgres"), autocommit=True)


def base_restauree_existe(nom: str) -> bool:
    with _admin_restauration() as connexion:
        return connexion.execute("SELECT 1 FROM pg_database WHERE datname = %s", (nom,)).fetchone() is not None


@pytest.fixture
def nom_restauree():
    """Nom d'une base à restaurer dans l'instance jetable, supprimée à la fin
    (la restauration suivante exige une instance sans autre base)."""
    nom = f"restauree_{os.getpid()}_{next(_restaurees)}"
    yield nom
    with _admin_restauration() as connexion:
        connexion.execute(f'DROP DATABASE IF EXISTS "{nom}" WITH (FORCE)')


@pytest.fixture(scope="module")
def depot(tmp_path_factory) -> Path:
    dossier = tmp_path_factory.mktemp("depot_7_2b2a")
    subprocess.run(["git", "init", "-q", str(dossier)], check=True)
    (dossier / ".gitignore").write_text(".env\n.env.*\n", encoding="utf-8")
    return dossier


@pytest.fixture(scope="module")
def sortie(depot):
    """Serveur provisionné (sept utilisateurs LOGIN), base migrée à head par
    migration_user, puis quelques lignes écrites par les services."""
    fichier = depot / ".env.postgresql"
    url = make_url(conftest.URL_POSTGRES_TEST)
    conftest.supprimer_base_postgres(BASE)
    conftest._charger_provisionnement().provisionner(conftest.URL_POSTGRES_TEST, fichier, url.host, url.port or 5432,
                                                     BASE)
    command.upgrade(migration.config_alembic(urls(fichier)["MIGRATION"]), "head")
    _ecrire_donnees(urls(fichier))
    yield fichier
    conftest.supprimer_base_postgres(BASE)


def _ecrire_donnees(adresses: Dict[str, str]) -> None:
    ingestion = Repository(adresses["INGESTION"])
    try:
        info = CourseInfo(
            date=date(2026, 12, 27), numero_reunion=1, numero_course=1, hippodrome="Vincennes", pays="FRA",
            libelle="Prix", discipline="attele", discipline_brute="ATTELE", distance=2700.0, allocation=None,
            corde=None, nb_partants_declares=2, arrivee_definitive=False,
            heure_depart=datetime(2026, 12, 27, 14, 0), terrain=None,
        )
        course_id = ingestion.upsert_course(info).id
        ingestion.save_partants(course_id, [
            PartantInfo(num_pmu=n, nom=nom, age=5, sexe="HONGRES", statut="PARTANT", driver_jockey=None,
                        entraineur=None, musique=None, nombre_courses=4, inedit=False, handicap_poids=None,
                        cote_reference=4.0, cote_direct=3.5, ordre_arrivee=None,
                        incident="DISQUALIFIE_POUR_ALLURE_IRREGULIERE" if n == 2 else None)
            for n, nom in ((1, "ALPHA"), (2, "BETA"))
        ])
    finally:
        ingestion.engine.dispose()
    pronostics = Repository(adresses["PRONOSTICS"])
    try:
        chevaux = [{"num_pmu": 1, "probabilite": 0.6, "probabilite_fondamentale": 0.55},
                   {"num_pmu": 2, "probabilite": 0.4, "probabilite_fondamentale": 0.45}]
        pronostics.enregistrer_pronostic_ml(course_id, "matin", datetime(2026, 12, 27, 9, 0), chevaux, [], {},
                                            modele_version="b2a", donnees_le=None)
    finally:
        pronostics.engine.dispose()


@pytest.fixture(scope="module")
def cles(tmp_path_factory):
    if MANQUANTS:
        pytest.skip(f"{', '.join(MANQUANTS)} absent(s)")
    dossier = tmp_path_factory.mktemp("cles_7_2b2a")
    privee, publique = dossier / "cle.age", dossier / "cle.pub"
    subprocess.run(["age-keygen", "-o", str(privee)], check=True, capture_output=True)
    publique.write_text(subprocess.run(["age-keygen", "-y", str(privee)], check=True, capture_output=True,
                                       text=True).stdout, encoding="utf-8")
    return {"privee": privee, "publique": publique}


_distants = itertools.count()


@pytest.fixture
def distant(tmp_path, monkeypatch):
    """Chemin rclone neuf par test : MinIO si TEST_SAUVEGARDE_DISTANT, sinon
    un remote `local`."""
    base = os.environ.get("TEST_SAUVEGARDE_DISTANT")
    if base:
        return sp.joindre_distant(base, f"t{os.getpid()}_{next(_distants)}_{secrets.token_hex(3)}")
    monkeypatch.setenv("RCLONE_CONFIG_TESTLOCAL_TYPE", "local")
    dossier = tmp_path / "distant"
    dossier.mkdir()
    return f"testlocal:{dossier.as_posix()}"


@pytest.fixture
def lancer(sortie, cles, tmp_path, monkeypatch):
    """Lance le job (in-process) avec la configuration du test."""
    dossier = tmp_path / "sauvegardes"
    dossier.mkdir()

    def _lancer(distant_: str, url: str = None, *options: str) -> int:
        monkeypatch.setenv(comptes.VARIABLE_URL_SAUVEGARDE, url or urls(sortie)["SAUVEGARDE"])
        monkeypatch.setenv(sp.VARIABLE_CLE_PUBLIQUE, str(cles["publique"]))
        monkeypatch.setenv(sp.VARIABLE_DOSSIER, str(dossier))
        monkeypatch.setenv(sp.VARIABLE_DISTANT, distant_)
        return sp.main(list(options))

    _lancer.dossier = dossier
    return _lancer


def _fichiers(dossier: Path):
    return sorted(p.name for p in dossier.iterdir())


def _distants_noms(distant_: str):
    """Noms au distant ; un dossier jamais écrit (S3 : préfixe absent) est vide."""
    resultat = sp.rclone("lsf", "--files-only", distant_, verifier=False)
    if resultat.returncode == 3:  # rclone : dossier introuvable
        return []
    assert resultat.returncode == 0, resultat.stderr
    return sorted(l.strip() for l in resultat.stdout.decode().splitlines() if l.strip())


def lire_json(chemin: Path) -> dict:
    return json.loads(chemin.read_text(encoding="utf-8"))


def _anciennes(dossier: Path, jours: int):
    """Sauvegardes factices (une par jour sur `jours` jours, avant
    aujourd'hui), avec un manifeste qui décrit leur dump (rattrapage)."""
    aujourd_hui = datetime.now(timezone.utc).replace(hour=1, minute=0, second=0, microsecond=0)
    instants = [aujourd_hui - timedelta(days=n) for n in range(1, jours + 1)]
    for instant in instants:
        dump = dossier / sp.nom_dump(instant)
        dump.write_bytes(sp.EN_TETE_AGE + b"factice " + dump.name.encode())
        sha256, taille = sp.sha256_fichier(dump)
        (dossier / sp.nom_manifeste_pour(dump.name)).write_text(json.dumps({"sha256": sha256, "taille": taille}),
                                                                encoding="utf-8")
    return instants


def _faux_binaires(tmp_path: Path, monkeypatch, **scripts: str) -> None:
    """Remplace des binaires par des scripts sh (nom=contenu)."""
    dossier = tmp_path / "faux"
    dossier.mkdir(exist_ok=True)
    faux = {}
    for nom, contenu in scripts.items():
        chemin = dossier / nom
        chemin.write_text("#!/bin/sh\n" + contenu + "\n", encoding="utf-8")
        chemin.chmod(0o755)
        faux[nom] = str(chemin)
    original = sp.binaire
    monkeypatch.setattr(sp, "binaire", lambda nom: faux.get(nom) or original(nom))


# -- contrôles de la restauration sur une base à head (PostgreSQL seul)

def _base_a_head():
    return creer_moteur(conftest.url_base_postgres(BASE))


def test_controles_droits_rls_scellement_sur_une_base_a_head(sortie):
    """La matrice attendue par la restauration est celle que produit la
    chaîne Alembic ; une dérive est signalée."""
    engine = _base_a_head()
    try:
        with engine.connect() as connexion:
            with connexion.begin():
                controles = (rp.controles_droits(connexion) + rp.controles_rls(connexion)
                             + rp.controles_scellement(connexion) + [rp.controle_proprietaires(connexion)])
            assert [c.ligne() for c in controles if not c.ok] == []
            assert any(c.nom == "scellement.insertion_refusee" and "refusé par pronostic_scelle (23514)" in c.detail
                       for c in controles)
            transaction = connexion.begin()  # dérive annulée à la fin : la base reste à la matrice
            try:
                connexion.execute(text("GRANT UPDATE ON courses.performances_historiques_quarantaine TO role_api"))
                connexion.execute(text("ALTER TABLE courses.cotes_instantanees NO FORCE ROW LEVEL SECURITY"))
                connexion.execute(text("ALTER TABLE courses.prediction_chevaux DISABLE TRIGGER pronostic_scelle"))
                echecs = {c.nom for c in rp.controles_droits(connexion) + rp.controles_rls(connexion)
                          + rp.controles_scellement(connexion) if not c.ok}
            finally:
                transaction.rollback()
    finally:
        engine.dispose()
    assert {"droits.tables_et_sequences", "rls.active_et_forcee", "scellement.trigger",
            "scellement.insertion_refusee"} <= echecs


@pytest.mark.parametrize("derive, controle", [
    ("ALTER TABLE courses.chevaux OWNER TO role_api", "proprietaire"),
    ("GRANT UPDATE ON courses.performances_historiques_quarantaine TO role_proprietaire",
     "droits.quarantaine_sans_update_delete"),
    ("DROP POLICY lecture ON courses.cotes_instantanees", "rls.politiques"),
    ("ALTER DEFAULT PRIVILEGES FOR ROLE role_proprietaire IN SCHEMA courses GRANT SELECT ON TABLES TO role_cotes",
     "droits.par_defaut"),
])
def test_chaque_derive_fait_echouer_son_controle(sortie, derive, controle):
    engine = _base_a_head()
    try:
        with engine.connect() as connexion:
            transaction = connexion.begin()
            try:
                connexion.execute(text(derive))
                resultats = (rp.controles_droits(connexion) + rp.controles_rls(connexion)
                             + [rp.controle_proprietaires(connexion)])
            finally:
                transaction.rollback()
    finally:
        engine.dispose()
    assert controle in {c.nom for c in resultats if not c.ok}, [c.ligne() for c in resultats]


def test_une_autre_violation_check_ne_prouve_pas_le_scellement(sortie):
    """Trigger désactivé, CHECK quelconque qui refuse l'INSERT (23514 aussi) :
    le contrôle échoue, seul le message du trigger compte."""
    engine = _base_a_head()
    try:
        with engine.connect() as connexion:
            transaction = connexion.begin()
            try:
                connexion.execute(text("ALTER TABLE courses.prediction_chevaux DISABLE TRIGGER pronostic_scelle"))
                connexion.execute(text("ALTER TABLE courses.prediction_chevaux ADD CONSTRAINT essai_b2a "
                                       "CHECK (num_pmu < 50) NOT VALID"))
                resultats = {c.nom: c for c in rp.controles_scellement(connexion)}
            finally:
                transaction.rollback()
    finally:
        engine.dispose()
    refus = resultats["scellement.insertion_refusee"]
    assert not refus.ok and "autre raison (SQLSTATE 23514)" in refus.detail


def test_manifeste_different_fait_echouer_les_controles(sortie):
    engine = _base_a_head()
    try:
        with engine.connect() as connexion:
            with connexion.begin():
                manifeste = sp.etat_base(connexion)
                assert rp.controle_lignes(connexion, manifeste).ok
                assert rp.controle_revision(connexion, manifeste).ok
                assert rp.controle_colonnes(connexion, manifeste).ok
                assert all(c.ok for c in rp.controles_agregats(connexion, manifeste))

                lignes = dict(manifeste["lignes"], **{"courses.participations": 3})
                assert not rp.controle_lignes(connexion, dict(manifeste, lignes=lignes)).ok
                assert not rp.controle_revision(connexion, dict(manifeste, revision="0001")).ok
                assert not rp.controle_colonnes(connexion, dict(manifeste, colonnes="0" * 64)).ok
                premiere = sorted(manifeste["agregats"])[0]
                agregats = dict(manifeste["agregats"], **{premiere: "0" * 64})
                echecs = [c.nom for c in rp.controles_agregats(connexion, dict(manifeste, agregats=agregats))
                          if not c.ok]
                assert echecs == [premiere]
    finally:
        engine.dispose()


def test_restauration_refuse_un_hote_non_local(tmp_path):
    rapport = tmp_path / "rapport.txt"
    assert rp.restaurer("prediction_20261227T030000Z.dump.age", Path("cle.age"),
                        "postgresql://postgres@db.exemple.org:5432/restauration", rapport=rapport) == rp.CODE_REFUS
    texte = rapport.read_text(encoding="utf-8")
    assert "ÉCHEC — refus à l'étape « vérification de la cible »" in texte and "RTO non mesuré" in texte


def test_restauration_refuse_une_instance_non_isolee(sortie, caplog):
    """L'instance de TEST_POSTGRES_URL contient des bases et les utilisateurs
    de l'application : refus même sur 127.0.0.1 (cas d'un tunnel SSH vers la
    production), rien n'est écrit."""
    nom = f"restauree_{os.getpid()}_{next(_restaurees)}"
    code = rp.restaurer("prediction_20261227T030000Z.dump.age", Path("cle.age"), conftest.url_base_postgres(nom),
                        hote_isole_confirme=True)
    assert code == rp.CODE_REFUS
    assert "Instance cible non isolée" in caplog.text and comptes.UTILISATEUR_SAUVEGARDE in caplog.text
    with conftest._moteur_admin().connect() as connexion:
        assert not connexion.execute(text("SELECT count(*) FROM pg_database WHERE datname = :b"), {"b": nom}).scalar()


def test_rapport_non_ecrit_code_1(tmp_path, caplog):
    rapport = tmp_path / "absent" / "rapport.txt"
    assert rp.restaurer("prediction_20261227T030000Z.dump.age", Path("cle.age"),
                        "postgresql://postgres@db.exemple.org:5432/restauration", rapport=rapport) == rp.CODE_ECHEC
    assert "Rapport non écrit" in caplog.text


# -- sauvegarde (binaires)

@pytest.fixture(scope="module")
def sauvegarde(sortie, cles, tmp_path_factory):
    """Une sauvegarde réussie, partagée par les tests de restauration."""
    if MANQUANTS:
        pytest.skip(f"{', '.join(MANQUANTS)} absent(s)")
    dossier = tmp_path_factory.mktemp("sauvegarde_partagee")
    config = sp.Configuration(urls(sortie)["SAUVEGARDE"], cles["publique"], dossier, "")
    os.environ["RCLONE_CONFIG_TESTPARTAGE_TYPE"] = "local"
    (dossier / "distant").mkdir()
    config.distant = f"testpartage:{(dossier / 'distant').as_posix()}"
    try:
        assert sp.sauvegarder(config) == 0
    finally:
        os.environ.pop("RCLONE_CONFIG_TESTPARTAGE_TYPE", None)
    dumps = sorted(dossier.glob("*.dump.age"))
    assert len(dumps) == 1
    return dumps[0]


@avec_binaires
def test_sauvegarde_ok(lancer, distant, sortie, cles, capsys, caplog, monkeypatch):
    caplog.set_level("DEBUG")
    monkeypatch.setenv(sp.VARIABLE_COMMIT, "abc1234")
    (lancer.dossier / "prediction_20200101T000000Z.dump.age.partiel").write_bytes(b"reste")

    assert lancer(distant) == 0

    locaux = [n for n in _fichiers(lancer.dossier) if not n.startswith(".")]
    assert len(locaux) == 2 and locaux[0].endswith(".dump.age") and locaux[1].endswith(".json")
    assert _distants_noms(distant) == locaux
    # Correctif P13 : marqueur de la copie distante vérifiée, jamais copié au distant.
    assert _fichiers(lancer.dossier) == [sp.MARQUEUR_COPIE_DISTANTE] + locaux
    marqueur = lire_json(lancer.dossier / sp.MARQUEUR_COPIE_DISTANTE)
    assert marqueur["fichier"] == locaux[0] and marqueur["sha256"] == lire_json(lancer.dossier / locaux[1])["sha256"]
    assert caplog.text.index(f"Copie distante de {locaux[1]} vérifiée") < caplog.text.index(
        f"Marqueur {sp.MARQUEUR_COPIE_DISTANTE} écrit")
    dump = lancer.dossier / locaux[0]
    manifeste = lire_json(lancer.dossier / locaux[1])
    assert dump.read_bytes().startswith(sp.EN_TETE_AGE)
    assert (manifeste["sha256"], manifeste["taille"]) == sp.sha256_fichier(dump)
    assert sp.sha256_distant(sp.joindre_distant(distant, dump.name)) == (manifeste["sha256"], manifeste["taille"])
    assert manifeste["revision"] == migration.revision_head()
    assert manifeste["lignes"]["courses.prediction_chevaux"] == 2
    assert manifeste["lignes"]["courses.participations"] == 2
    assert set(manifeste["agregats"]) == set(rp.b3.mesures_agregats())
    assert manifeste["destinataire"] == sp.empreinte_destinataires(sp.lire_destinataires(cles["publique"]))
    assert manifeste["outil_commit"] == "abc1234"
    assert manifeste["pg_dump"].startswith("pg_dump (PostgreSQL)")
    rp.valider_manifeste(manifeste, locaux[1])
    if os.name != "nt":
        assert all((lancer.dossier / n).stat().st_mode & 0o077 == 0 for n in locaux)
    # Dump copié et vérifié avant le manifeste.
    assert caplog.text.index(f"Copie distante de {locaux[0]} vérifiée") < caplog.text.index(
        f"Copie distante de {locaux[1]} vérifiée")
    traces = capsys.readouterr()
    for secret in secrets_connus(sortie, cles):
        assert secret not in traces.out + traces.err + caplog.text


@avec_binaires
def test_retention_appliquee_apres_verification(lancer, distant):
    anciennes = _anciennes(lancer.dossier, 70)
    sp.rclone("copy", str(lancer.dossier), distant)
    assert len(_distants_noms(distant)) == 140

    assert lancer(distant) == 0

    restants = sp.sauvegardes_completes(_fichiers(lancer.dossier))
    nouvelle = max(restants)
    attendus = sp.a_conserver(anciennes + [nouvelle], nouvelle.date())
    assert set(restants) == attendus and nouvelle in attendus
    assert set(sp.sauvegardes_completes(_distants_noms(distant))) == attendus
    assert len(attendus) < 71


@avec_binaires
def test_sans_retention_distante(lancer, distant, caplog):
    caplog.set_level("INFO")
    _anciennes(lancer.dossier, 20)
    sp.rclone("copy", str(lancer.dossier), distant)

    assert lancer(distant, None, "--sans-retention-distante") == 0

    assert len(sp.sauvegardes_completes(_distants_noms(distant))) == 21
    assert len(sp.sauvegardes_completes(_fichiers(lancer.dossier))) < 21
    assert "Rétention distante désactivée" in caplog.text


@avec_binaires
def test_rattrapage_des_sauvegardes_absentes_du_distant(lancer, distant, caplog):
    caplog.set_level("INFO")
    anciennes = _anciennes(lancer.dossier, 3)  # passes précédentes dont la copie distante a échoué

    assert lancer(distant) == 0

    assert set(anciennes) < set(sp.sauvegardes_completes(_distants_noms(distant)))
    assert caplog.text.count("Rattrapage :") == 3


@avec_binaires
def test_rattrapage_refuse_une_copie_locale_alteree(lancer, distant, caplog):
    anciennes = _anciennes(lancer.dossier, 2)
    (lancer.dossier / sp.nom_dump(anciennes[0])).write_bytes(sp.EN_TETE_AGE + b"altere")

    assert lancer(distant) == 1

    assert "ne correspond plus à son manifeste" in caplog.text
    assert "étape « rattrapage distant »" in caplog.text
    assert len(sp.sauvegardes_completes(_fichiers(lancer.dossier))) == 3  # aucune rétention


@avec_binaires
def test_dump_en_echec_rien_ne_change(lancer, distant, sortie, caplog):
    anciennes = _anciennes(lancer.dossier, 40)
    sp.rclone("copy", str(lancer.dossier), distant)
    avant, avant_distant = _fichiers(lancer.dossier), _distants_noms(distant)
    mauvaise = make_url(urls(sortie)["SAUVEGARDE"]).set(password="mauvais-mot-de-passe").render_as_string(
        hide_password=False)

    assert lancer(distant, mauvaise) == 1

    assert _fichiers(lancer.dossier) == avant  # aucune nouvelle, aucune supprimée, aucun .partiel, pas de verrou
    assert _distants_noms(distant) == avant_distant
    assert len(anciennes) == 40
    assert "étape « dump »" in caplog.text
    assert "mauvais-mot-de-passe" not in caplog.text


@avec_binaires
@avec_sh
def test_pg_dump_en_echec_au_milieu_du_flux(lancer, distant, tmp_path, monkeypatch, caplog):
    _faux_binaires(tmp_path, monkeypatch,
                   pg_dump="printf 'PGDMP debut du flux'\necho 'pg_dump: error: coupure simulee' >&2\nexit 1")
    avant = _fichiers(lancer.dossier)

    assert lancer(distant) == 1

    assert _fichiers(lancer.dossier) == avant
    assert "pg_dump en échec (code 1) : pg_dump: error: coupure simulee" in caplog.text


@avec_binaires
@avec_sh
def test_age_en_echec_nomme_age(lancer, distant, tmp_path, monkeypatch, caplog):
    _faux_binaires(tmp_path, monkeypatch, age="head -c 100 >/dev/null\necho 'age: error: panne simulee' >&2\nexit 1")
    avant = _fichiers(lancer.dossier)

    assert lancer(distant) == 1

    assert _fichiers(lancer.dossier) == avant
    assert "age en échec (code 1) : age: error: panne simulee" in caplog.text


@avec_binaires
@avec_sh
def test_delai_depasse_les_deux_processus_arretes(lancer, distant, tmp_path, monkeypatch, caplog):
    _faux_binaires(tmp_path, monkeypatch, pg_dump="exec sleep 60")
    monkeypatch.setenv(sp.VARIABLE_DELAI, "2")
    avant = _fichiers(lancer.dossier)
    debut = time.monotonic()

    assert lancer(distant) == 1

    assert time.monotonic() - debut < 30
    assert _fichiers(lancer.dossier) == avant
    assert "dépasse 2 s" in caplog.text


@avec_binaires
def test_copie_distante_en_echec(lancer, monkeypatch, caplog):
    for cle, valeur in {"TYPE": "s3", "PROVIDER": "Minio", "ENDPOINT": "http://127.0.0.1:9",
                        "ACCESS_KEY_ID": "cle", "SECRET_ACCESS_KEY": "secret-injoignable"}.items():
        monkeypatch.setenv(f"RCLONE_CONFIG_INJOIGNABLE_{cle}", valeur)
    for cle, valeur in {"RCLONE_RETRIES": "1", "RCLONE_LOW_LEVEL_RETRIES": "1", "RCLONE_CONTIMEOUT": "2s"}.items():
        monkeypatch.setenv(cle, valeur)
    anciennes = _anciennes(lancer.dossier, 40)

    assert lancer("injoignable:sauvegardes") == 1

    complets = sp.sauvegardes_completes(_fichiers(lancer.dossier))
    assert set(anciennes) < set(complets) and len(complets) == 41  # copie locale gardée, aucune rétention
    assert "étape « copie distante »" in caplog.text
    assert "secret-injoignable" not in caplog.text
    assert not (lancer.dossier / sp.MARQUEUR_COPIE_DISTANTE).exists()  # P13 : pas « faite »


@avec_binaires
def test_copie_distante_alteree(lancer, distant, monkeypatch, caplog):
    anciennes = _anciennes(lancer.dossier, 40)
    sp.rclone("copy", str(lancer.dossier), distant)
    avant_distant = _distants_noms(distant)
    monkeypatch.setattr(sp, "sha256_distant", lambda _chemin: ("0" * 64, 1))

    assert lancer(distant) == 1

    complets = sp.sauvegardes_completes(_fichiers(lancer.dossier))
    assert set(anciennes) < set(complets) and len(complets) == 41  # tout gardé localement
    assert _distants_noms(distant) == avant_distant  # moitié écrite retirée, rien d'autre supprimé
    assert "étape « copie distante »" in caplog.text and "Copie distante retirée" in caplog.text
    assert not (lancer.dossier / sp.MARQUEUR_COPIE_DISTANTE).exists()  # P13 : pas « faite »


@avec_binaires
def test_deux_passes_simultanees(lancer, distant, caplog):
    verrou = sp.Verrou(lancer.dossier)
    verrou.prendre()  # première passe en cours
    partiel = lancer.dossier / "prediction_20261227T030000Z.dump.age.partiel"
    partiel.write_bytes(b"en cours")
    try:
        assert lancer(distant) == 1
        assert partiel.read_bytes() == b"en cours"
        assert str(lancer.dossier / sp.VERROU) in caplog.text
    finally:
        verrou.liberer()


@avec_binaires
def test_espace_insuffisant_rien_n_est_ecrit(lancer, distant, monkeypatch, caplog):
    from collections import namedtuple
    monkeypatch.setattr(sp.shutil, "disk_usage", lambda _d: namedtuple("U", "total used free")(10, 10, 0))
    avant = _fichiers(lancer.dossier)

    assert lancer(distant) == 1

    assert _fichiers(lancer.dossier) == avant
    assert "Espace libre insuffisant" in caplog.text


@avec_binaires
def test_remplacement_du_manifeste_en_echec_sans_orphelin(lancer, distant, monkeypatch):
    original = os.replace

    def replace(source, destination):
        if str(destination).endswith(sp.SUFFIXE_MANIFESTE):
            raise OSError(28, "disque plein simulé")
        return original(source, destination)

    monkeypatch.setattr(sp.os, "replace", replace)
    avant = _fichiers(lancer.dossier)

    assert lancer(distant) == 1

    assert _fichiers(lancer.dossier) == avant
    assert _distants_noms(distant) == []


@avec_binaires
def test_retention_locale_en_echec(lancer, distant, monkeypatch, caplog):
    _anciennes(lancer.dossier, 20)
    unlink = Path.unlink

    def refuser(self, *args, **kwargs):
        if self.name.startswith(sp.PREFIXE) and not self.name.endswith(sp.SUFFIXE_PARTIEL):
            raise PermissionError(13, "refus simulé")
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuser)

    assert lancer(distant) == 1

    monkeypatch.setattr(Path, "unlink", unlink)
    assert "étape « rétention locale »" in caplog.text
    assert len(sp.sauvegardes_completes(_fichiers(lancer.dossier))) == 21
    nouvelle = max(sp.sauvegardes_completes(_fichiers(lancer.dossier)))
    assert sp.nom_dump(nouvelle) in _distants_noms(distant)  # copie distante faite et vérifiée


@avec_binaires
def test_retention_distante_en_echec(lancer, distant, monkeypatch, caplog):
    _anciennes(lancer.dossier, 20)
    sp.rclone("copy", str(lancer.dossier), distant)
    original = sp.rclone

    def rclone(*arguments, **kwargs):
        if arguments[0] == "deletefile":
            raise sp.ErreurSauvegarde("rclone deletefile en échec (code 1) : refus simulé")
        return original(*arguments, **kwargs)

    monkeypatch.setattr(sp, "rclone", rclone)

    assert lancer(distant) == 1

    assert "étape « rétention distante »" in caplog.text
    assert len(sp.sauvegardes_completes(_distants_noms(distant))) == 21
    nouvelle = max(sp.sauvegardes_completes(_fichiers(lancer.dossier)))
    assert lire_json(lancer.dossier / sp.MARQUEUR_COPIE_DISTANTE)["fichier"] == sp.nom_dump(nouvelle)  # P13


# -- marqueur de copie distante (correctif P13), job factice : sans binaires

URL_FACTICE = "postgresql+psycopg://sauvegarde_user@127.0.0.1:5432/hippique"
SHA_HIER = "b" * 64
HIER = datetime(2026, 12, 26, 2, 0, 1, tzinfo=timezone.utc)
INSTANT_PASSE = datetime(2026, 12, 27, 2, 0, 5, tzinfo=timezone.utc)


@pytest.fixture
def job_factice(tmp_path, monkeypatch):
    """`sauvegarder()` réel ; dump, clé, copie distante, rattrapage et
    rétention distante remplacés. `appels` garde l'ordre des étapes et, pour
    chacune, si le marqueur du jour existait déjà."""
    dossier = tmp_path / "sauvegardes"
    dossier.mkdir()
    appels = []
    pannes = {}

    def marque_du_jour():
        chemin = dossier / sp.MARQUEUR_COPIE_DISTANTE
        return chemin.exists() and lire_json(chemin)["fichier"] == sp.nom_dump(INSTANT_PASSE)

    def etape(nom):
        appels.append((nom, marque_du_jour()))
        if nom in pannes:
            raise pannes[nom]

    def dumper(_config, partiel, _delai):
        partiel.write_bytes(sp.EN_TETE_AGE + b"dump factice")
        return {"serveur": "17.0", "base": "hippique", "revision": "0007", "lignes": {}, "colonnes": "0" * 64,
                "agregats": {}, "duree_etat_s": 0.0, "duree_pg_dump_age_s": 0.0}

    monkeypatch.setattr(sp, "lire_destinataires", lambda _c: ["age1factice"])
    monkeypatch.setattr(sp, "dumper", dumper)
    monkeypatch.setattr(sp, "version_pg_dump", lambda: "pg_dump (PostgreSQL) 17.0")
    monkeypatch.setattr(sp, "televerser_paire", lambda *a: etape("copie distante"))
    monkeypatch.setattr(sp, "rattraper", lambda *a: etape("rattrapage distant"))
    monkeypatch.setattr(sp, "retention_distante", lambda *a, **k: etape("rétention distante"))
    retention_locale = sp.retention_locale

    def retention_locale_suivie(*a, **k):
        etape("rétention locale")
        return retention_locale(*a, **k)

    monkeypatch.setattr(sp, "retention_locale", retention_locale_suivie)
    config = sp.Configuration(URL_FACTICE, tmp_path / "cle.pub", dossier, "factice:bucket")

    def _lancer() -> int:
        return sp.sauvegarder(config, INSTANT_PASSE)

    _lancer.dossier, _lancer.appels, _lancer.pannes = dossier, appels, pannes
    return _lancer


def _marqueur_d_hier(dossier: Path) -> bytes:
    sp.ecrire_marqueur_copie_distante(dossier, HIER, sp.nom_dump(HIER), SHA_HIER)
    return (dossier / sp.MARQUEUR_COPIE_DISTANTE).read_bytes()


def test_p13_marqueur_ecrit_seulement_apres_la_copie_distante_verifiee(job_factice, caplog):
    caplog.set_level("INFO")
    _marqueur_d_hier(job_factice.dossier)

    assert job_factice() == 0

    assert job_factice.appels == [("copie distante", False), ("rattrapage distant", True),
                                  ("rétention locale", True), ("rétention distante", True)]
    dump = job_factice.dossier / sp.nom_dump(INSTANT_PASSE)
    marqueur = lire_json(job_factice.dossier / sp.MARQUEUR_COPIE_DISTANTE)
    assert marqueur == {"instant": "2026-12-27T02:00:05Z", "fichier": dump.name,
                        "sha256": sp.sha256_fichier(dump)[0]}
    assert sorted(p.name for p in job_factice.dossier.iterdir()) == [
        sp.MARQUEUR_COPIE_DISTANTE, dump.name, sp.nom_manifeste_pour(dump.name)]  # aucun temporaire
    if os.name != "nt":
        assert (job_factice.dossier / sp.MARQUEUR_COPIE_DISTANTE).stat().st_mode & 0o777 == 0o600
    assert f"Marqueur {sp.MARQUEUR_COPIE_DISTANTE} écrit" in caplog.text


@pytest.mark.parametrize("message", [
    "rclone copyto en échec (code 1) : distant injoignable",
    "Copie distante de prediction_20261227T020005Z.dump.age différente : sha256 0000…",  # copie altérée
])
def test_p13_copie_distante_en_echec_ou_alteree_marqueur_inchange(job_factice, caplog, message):
    avant = _marqueur_d_hier(job_factice.dossier)
    job_factice.pannes["copie distante"] = sp.ErreurSauvegarde(message)

    assert job_factice() == 1

    assert (job_factice.dossier / sp.MARQUEUR_COPIE_DISTANTE).read_bytes() == avant
    assert [n for n, _ in job_factice.appels] == ["copie distante"]  # ni rattrapage ni rétention
    assert sp.nom_dump(INSTANT_PASSE) in os.listdir(job_factice.dossier)  # copie locale gardée
    assert "étape « copie distante »" in caplog.text


def test_p13_copie_distante_en_echec_sans_marqueur_rien_n_est_ecrit(job_factice):
    job_factice.pannes["copie distante"] = sp.ErreurSauvegarde("rclone copyto en échec (code 1)")
    assert job_factice() == 1
    assert not (job_factice.dossier / sp.MARQUEUR_COPIE_DISTANTE).exists()


@pytest.mark.parametrize("etape", ["rattrapage distant", "rétention locale", "rétention distante"])
def test_p13_echec_apres_la_copie_verifiee_marqueur_ecrit_code_1(job_factice, caplog, etape):
    _marqueur_d_hier(job_factice.dossier)
    job_factice.pannes[etape] = sp.ErreurSauvegarde(f"{etape} : panne simulée")

    assert job_factice() == 1

    marqueur = lire_json(job_factice.dossier / sp.MARQUEUR_COPIE_DISTANTE)
    assert marqueur["fichier"] == sp.nom_dump(INSTANT_PASSE) and marqueur["instant"] == "2026-12-27T02:00:05Z"
    assert f"étape « {etape} »" in caplog.text
    etapes = [n for n, _ in job_factice.appels]
    assert etapes == ["copie distante", "rattrapage distant", "rétention locale", "rétention distante"][
        :etapes.index(etape) + 1]  # rien après l'étape en échec
    if etape == "rattrapage distant":
        assert not {"rétention locale", "rétention distante"} & set(etapes)  # aucune rétention


def test_p13_ecriture_du_marqueur_en_echec_code_1_copies_gardees(job_factice, monkeypatch, caplog):
    avant = _marqueur_d_hier(job_factice.dossier)
    original = os.replace

    def replace(source, destination):
        if Path(destination).name == sp.MARQUEUR_COPIE_DISTANTE:
            raise OSError(28, "disque plein simulé")
        return original(source, destination)

    monkeypatch.setattr(sp.os, "replace", replace)

    assert job_factice() == 1

    assert "étape « marqueur »" in caplog.text and "Copies locale et distante gardées" in caplog.text
    assert [n for n, _ in job_factice.appels] == ["copie distante"]  # ni rattrapage ni rétention
    dump = sp.nom_dump(INSTANT_PASSE)
    assert sorted(os.listdir(job_factice.dossier)) == [sp.MARQUEUR_COPIE_DISTANTE, dump,
                                                       sp.nom_manifeste_pour(dump)]  # temporaire retiré
    assert (job_factice.dossier / sp.MARQUEUR_COPIE_DISTANTE).read_bytes() == avant


def test_p13_retention_et_orphelins_ignorent_les_marqueurs(job_factice):
    """Les deux fichiers cachés survivent à la rétention locale réelle, même
    avec de vieilles sauvegardes et des orphelines à supprimer."""
    dossier = job_factice.dossier
    for jours in range(1, 80):
        instant = INSTANT_PASSE - timedelta(days=jours)
        (dossier / sp.nom_dump(instant)).write_bytes(sp.EN_TETE_AGE + b"ancienne")
        (dossier / sp.nom_manifeste_pour(sp.nom_dump(instant))).write_text("{}", encoding="utf-8")
    orpheline = sp.nom_dump(INSTANT_PASSE - timedelta(days=200))
    (dossier / orpheline).write_bytes(sp.EN_TETE_AGE)
    _marqueur_d_hier(dossier)
    (dossier / sp.MARQUEUR_ECHEC).write_text("2026-12-27T01:00:00Z\n", encoding="utf-8")
    marqueurs = {sp.MARQUEUR_COPIE_DISTANTE, sp.MARQUEUR_ECHEC}
    noms = os.listdir(dossier)
    assert marqueurs <= set(noms)
    assert not marqueurs & set(sp.orphelins(noms))
    completes, orphelines = sp.plan_retention(noms, INSTANT_PASSE.date())
    assert orpheline in orphelines and completes  # la rétention aura bien du travail
    assert not marqueurs & set(completes + orphelines)

    assert job_factice() == 0

    restants = os.listdir(dossier)
    assert orpheline not in restants  # la rétention a tourné
    assert (dossier / sp.MARQUEUR_COPIE_DISTANTE).is_file() and (dossier / sp.MARQUEUR_ECHEC).is_file()
    assert (dossier / sp.MARQUEUR_ECHEC).read_text(encoding="utf-8") == "2026-12-27T01:00:00Z\n"  # intact
    assert not marqueurs & set(sp.orphelins(restants))
    assert not marqueurs & {n for i in sp.sauvegardes_completes(restants) for n in sp._fichiers(i)}
    completes, orphelines = sp.plan_retention(restants, INSTANT_PASSE.date())
    assert not marqueurs & set(completes + orphelines)


def test_p13_nettoyage_des_temporaires_de_marqueur(tmp_path, caplog):
    caplog.set_level("INFO")
    restes = [f"{sp.MARQUEUR_COPIE_DISTANTE}.abc123.tmp", f"{sp.MARQUEUR_ECHEC}.xyz789.tmp"]
    for nom in restes:
        (tmp_path / nom).write_bytes(b"interrompu")
    gardes = [sp.MARQUEUR_COPIE_DISTANTE, sp.MARQUEUR_ECHEC, "prediction_20261227T020001Z.json", "autre.tmp"]
    for nom in gardes:
        (tmp_path / nom).write_text("{}", encoding="utf-8")

    sp.nettoyer_partiels(tmp_path)

    assert sorted(os.listdir(tmp_path)) == sorted(gardes)
    assert all(nom in caplog.text for nom in restes)


@avec_binaires
def test_simulation_avec_distant(lancer, distant, capsys):
    _anciennes(lancer.dossier, 20)
    sp.rclone("copy", str(lancer.dossier), distant)
    avant, avant_distant = _fichiers(lancer.dossier), _distants_noms(distant)

    assert sp.main(["--simulation", "--dossier", str(lancer.dossier), "--distant", distant]) == 0

    assert _fichiers(lancer.dossier) == avant and _distants_noms(distant) == avant_distant
    sortie = capsys.readouterr().out
    assert "[simulation] rétention locale" in sortie and "[simulation] rétention distante" in sortie


# -- restauration (binaires et instance jetable)

def _restaurer(sauvegarde: Path, cle: Path, nom: str, **kwargs) -> int:
    return rp.restaurer(str(sauvegarde), cle, cible(nom), hote_isole_confirme=True, **kwargs)


def _copie_avec_manifeste(sauvegarde: Path, dossier: Path, **changements) -> Path:
    copie = dossier / sauvegarde.name
    shutil.copyfile(sauvegarde, copie)
    manifeste = lire_json(sauvegarde.with_name(sp.nom_manifeste_pour(sauvegarde.name)))
    manifeste.update(changements)
    (dossier / sp.nom_manifeste_pour(sauvegarde.name)).write_text(json.dumps(manifeste), encoding="utf-8")
    return copie


@avec_restauration
def test_restauration_ok_et_scellement(sauvegarde, cles, sortie, nom_restauree, tmp_path, capsys, caplog):
    caplog.set_level("DEBUG")
    rapport = tmp_path / "rapport.txt"
    code = _restaurer(sauvegarde, cles["privee"], nom_restauree, comparer=conftest.url_base_postgres(BASE),
                      rapport=rapport)

    texte = rapport.read_text(encoding="utf-8")
    assert code == 0, texte
    assert "ECHEC" not in texte and "RTO" in texte and "du début du téléchargement au dernier contrôle" in texte
    for nom_controle in ("lignes", "revision", "structure.colonnes", "proprietaire", "droits.tables_et_sequences",
                         "droits.quarantaine_sans_update_delete", "rls.active_et_forcee", "rls.politiques",
                         "scellement.trigger", "agregat.chevaux_par_run", "prediction_chevaux.empreinte",
                         "structure.contraintes_validees"):
        assert f"OK    {nom_controle}" in texte, nom_controle
    assert "INSERT d'un cheval dans le run" in texte and "refusé par pronostic_scelle (23514)" in texte
    # Aucun fichier déchiffré laissé, aucun secret dans les traces.
    traces = capsys.readouterr()
    for secret in secrets_connus(sortie, cles):
        assert secret not in traces.out + traces.err + caplog.text + texte
    # Base restaurée à role_proprietaire.
    engine = create_engine(cible(nom_restauree))
    try:
        with engine.connect() as connexion:
            assert connexion.execute(text("SELECT pg_get_userbyid(datdba) FROM pg_database "
                                          "WHERE datname = current_database()")).scalar() == comptes.ROLE_PROPRIETAIRE
            run = connexion.execute(text("SELECT min(id) FROM courses.prediction_runs")).scalar()
        with pytest.raises(DBAPIError) as erreur:
            with engine.begin() as essai:
                essai.execute(text("INSERT INTO courses.prediction_chevaux (run_id, num_pmu, probabilite) "
                                   "VALUES (:r, 7, 0.1)"), {"r": run})
        assert rp.est_refus_de_scellement(erreur.value.orig)
    finally:
        engine.dispose()


@avec_restauration
def test_restauration_depuis_le_distant(cles, distant, lancer, nom_restauree):
    assert lancer(distant) == 0
    nom_dump = next(n for n in _fichiers(lancer.dossier) if n.endswith(".dump.age"))
    code = rp.restaurer(sp.joindre_distant(distant, nom_dump), cles["privee"], cible(nom_restauree),
                        hote_isole_confirme=True)
    assert code == 0


@avec_restauration
def test_manifeste_distant_absent(cles, distant, lancer, nom_restauree, caplog):
    assert lancer(distant) == 0
    nom_dump = next(n for n in _fichiers(lancer.dossier) if n.endswith(".dump.age"))
    sp.rclone("deletefile", sp.joindre_distant(distant, sp.nom_manifeste_pour(nom_dump)))

    code = rp.restaurer(sp.joindre_distant(distant, nom_dump), cles["privee"], cible(nom_restauree),
                        hote_isole_confirme=True)

    assert code == 1
    assert "Manifeste distant" in caplog.text
    assert not base_restauree_existe(nom_restauree)


@avec_restauration
def test_mauvaise_cle_refusee_avant_dechiffrement(sauvegarde, tmp_path, nom_restauree, caplog):
    autre = tmp_path / "autre.age"
    subprocess.run(["age-keygen", "-o", str(autre)], check=True, capture_output=True)
    rapport = tmp_path / "rapport.txt"

    code = _restaurer(sauvegarde, autre, nom_restauree, rapport=rapport)

    assert code == 1
    assert "ne correspond pas à la sauvegarde" in caplog.text
    assert not base_restauree_existe(nom_restauree)
    texte = rapport.read_text(encoding="utf-8")
    assert "ÉCHEC — échec à l'étape « empreinte et déchiffrement » (aucune base créée)" in texte
    assert "RTO jusqu'à l'échec" in texte and "code 1" in texte


@avec_restauration
def test_fichier_corrompu_refuse(sauvegarde, cles, tmp_path, nom_restauree):
    copie = _copie_avec_manifeste(sauvegarde, tmp_path)
    octets = bytearray(copie.read_bytes())
    octets[len(octets) // 2] ^= 0x01
    copie.write_bytes(bytes(octets))
    assert _restaurer(copie, cles["privee"], nom_restauree) == 1
    assert not base_restauree_existe(nom_restauree)


@avec_restauration
def test_revision_differente_refusee_avant_toute_ecriture(sauvegarde, cles, tmp_path, nom_restauree, caplog):
    copie = _copie_avec_manifeste(sauvegarde, tmp_path, revision="0001", outil_commit="abc1234")
    assert _restaurer(copie, cles["privee"], nom_restauree) == 2
    assert "restaurer avec le code de cette révision (commit abc1234" in caplog.text
    assert not base_restauree_existe(nom_restauree)


@avec_restauration
def test_serveur_cible_plus_ancien_refuse(sauvegarde, cles, tmp_path, nom_restauree, caplog):
    copie = _copie_avec_manifeste(sauvegarde, tmp_path, serveur="99.1")
    assert _restaurer(copie, cles["privee"], nom_restauree) == 2
    assert "plus ancien que celui de la sauvegarde (99)" in caplog.text
    assert not base_restauree_existe(nom_restauree)


@avec_restauration
def test_manifeste_invalide_refuse(sauvegarde, cles, tmp_path, nom_restauree, caplog):
    copie = _copie_avec_manifeste(sauvegarde, tmp_path, format=2)
    assert _restaurer(copie, cles["privee"], nom_restauree) == 2
    assert "champ format" in caplog.text
    assert not base_restauree_existe(nom_restauree)


@avec_restauration
def test_cible_existante_refusee(sauvegarde, cles, nom_restauree):
    with _admin_restauration() as connexion:
        connexion.execute(f'CREATE DATABASE "{nom_restauree}"')
    assert _restaurer(sauvegarde, cles["privee"], nom_restauree) == 2
    with psycopg.connect(rp._conninfo(URL_RESTAURATION, nom_restauree)) as connexion:
        assert connexion.execute("SELECT count(*) FROM pg_namespace WHERE nspname = 'courses'").fetchone()[0] == 0
