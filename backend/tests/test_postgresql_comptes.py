"""Story 7.2-B1 : utilisateurs LOGIN réels, provisionnement, garde des comptes.

Matrice I/O de la spec (_bmad-output/implementation-artifacts/
spec-7-2b1-utilisateurs-login.md) avec de vraies connexions par mot de passe
(anomalie F1 de l'audit : les tests de 7.2-A n'endossaient les rôles que par
SET ROLE). Le module provisionne le serveur de TEST_POSTGRES_URL avec
`scripts/provisionner_postgresql.py` (utilisateurs globaux au serveur, base
`test72a_<pid>_comptes`), puis migre la base avec `migration_user`.

Indépendance de l'ordre : le fichier partagé (`sortie`) n'est jamais
réécrit ; un test qui change des mots de passe travaille sur une copie
(`copie_sortie`) et, à sa fin, le provisionnement est relancé sur le
fichier partagé, qui réapplique ses mots de passe. Sans TEST_POSTGRES_URL,
tout le module est ignoré, avec la raison."""

import itertools
import os
import secrets
import shutil
import subprocess
from datetime import date, datetime
from pathlib import Path
from typing import Dict
from urllib.parse import unquote, urlsplit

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

pytestmark = pytest.mark.skipif(not conftest.postgres_actif(), reason=conftest.RAISON_SANS_POSTGRES)

BASE = f"{conftest.PREFIXE_BASES}comptes"
SERVICES = ("INGESTION", "COTES", "PRONOSTICS", "API", "BACKOFFICE")
NOMS_UTILISATEURS = [u for u, _r in comptes.UTILISATEURS.values()]
REFUS = "42501"
INSERER_RUN = (
    "INSERT INTO courses.prediction_runs (course_id, cree_le, variante, degradee, manques) "
    "VALUES (:c, now(), :v, false, '[]')"
)


def _provisionnement():
    return conftest._charger_provisionnement()


def _hote_port():
    url = make_url(conftest.URL_POSTGRES_TEST)
    return url.host, url.port or 5432


def _provisionner(sortie: Path, base: str = BASE, renouveler: bool = False):
    hote, port = _hote_port()
    return _provisionnement().provisionner(conftest.URL_POSTGRES_TEST, sortie, hote, port, base, renouveler=renouveler)


def urls(sortie: Path) -> Dict[str, str]:
    """DATABASE_URL_<CLÉ> du fichier de sortie, par clé (MIGRATION, API...)."""
    trouvees = {}
    for ligne in sortie.read_text(encoding="utf-8").splitlines():
        nom, _sep, valeur = ligne.partition("=")
        if nom.startswith(comptes.PREFIXE_VARIABLE_URL):
            trouvees[nom[len(comptes.PREFIXE_VARIABLE_URL):]] = valeur
    return trouvees


def mots_de_passe(sortie: Path) -> Dict[str, str]:
    return {cle: unquote(urlsplit(url).password) for cle, url in urls(sortie).items()}


def verificateurs() -> Dict[str, str]:
    with conftest._moteur_admin().connect() as connexion:
        return dict(connexion.execute(text(
            "SELECT rolname, rolpassword FROM pg_authid WHERE rolname = ANY(:u)"), {"u": NOMS_UTILISATEURS}).all())


def se_connecte(url: str) -> str:
    """current_user d'une vraie connexion par mot de passe."""
    engine = create_engine(url)
    try:
        with engine.connect() as connexion:
            return connexion.execute(text("SELECT current_user")).scalar()
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def depot(tmp_path_factory) -> Path:
    dossier = tmp_path_factory.mktemp("depot_7_2b1")
    subprocess.run(["git", "init", "-q", str(dossier)], check=True)
    (dossier / ".gitignore").write_text(".env\n.env.*\n", encoding="utf-8")
    return dossier


@pytest.fixture(scope="module")
def sortie(depot):
    """Serveur provisionné, base migrée à head par migration_user ; rend le
    fichier des URL, jamais réécrit par les tests."""
    fichier = depot / ".env.postgresql"
    conftest.supprimer_base_postgres(BASE)
    _provisionner(fichier)
    command.upgrade(migration.config_alembic(urls(fichier)["MIGRATION"]), "head")
    yield fichier
    conftest.supprimer_base_postgres(BASE)


_copies = itertools.count()


@pytest.fixture
def copie_sortie(sortie, depot):
    """Copie du fichier partagé, que le test peut faire réécrire ; à la fin,
    le serveur est remis aux mots de passe du fichier partagé."""
    copie = depot / f".env.copie_{next(_copies)}"
    shutil.copyfile(sortie, copie)
    yield copie
    _provisionner(sortie)
    copie.unlink(missing_ok=True)


@pytest.fixture
def sans_echappement(monkeypatch):
    monkeypatch.delenv(comptes.VARIABLE_ECHAPPEMENT, raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)


def _moteur(sortie: Path, cle: str):
    return creer_moteur(urls(sortie)[cle])


_numero = itertools.count(1)


@pytest.fixture
def course(sortie) -> int:
    """Une course et deux partants, écrits par ingestion_user."""
    repository = Repository(urls(sortie)["INGESTION"])
    try:
        info = CourseInfo(
            date=date(2026, 12, 26), numero_reunion=1, numero_course=next(_numero), hippodrome="Deauville",
            pays="FRA", libelle="Prix", discipline="plat", discipline_brute="PLAT", distance=1600.0,
            allocation=None, corde=None, nb_partants_declares=2, arrivee_definitive=False,
            heure_depart=datetime(2026, 12, 26, 15, 0), terrain=None,
        )
        course_id = repository.upsert_course(info).id
        repository.save_partants(course_id, [
            PartantInfo(num_pmu=n, nom=nom, age=4, sexe="MALES", statut="PARTANT", driver_jockey=None,
                        entraineur=None, musique=None, nombre_courses=3, inedit=False, handicap_poids=None,
                        cote_reference=3.0, cote_direct=2.5, ordre_arrivee=None, incident=None)
            for n, nom in ((1, "ALPHA"), (2, "BETA"))
        ])
        return course_id
    finally:
        repository.engine.dispose()


# -- provisionnement

def test_roles_utilisateurs_et_appartenances(sortie):
    with conftest._moteur_admin().connect() as connexion:
        attributs = {r[0]: tuple(r[1:]) for r in connexion.execute(text(
            "SELECT rolname, rolcanlogin, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole, rolconnlimit "
            "FROM pg_roles WHERE rolname = ANY(:r)"), {"r": list(comptes.ROLES_NOLOGIN) + NOMS_UTILISATEURS})}
        appartenances = {(r[0], r[1]): (r[2], r[3]) for r in connexion.execute(text(
            "SELECT u.rolname, g.rolname, m.inherit_option, m.set_option FROM pg_auth_members m "
            "JOIN pg_roles u ON u.oid = m.member JOIN pg_roles g ON g.oid = m.roleid "
            "WHERE u.rolname = ANY(:u)"), {"u": NOMS_UTILISATEURS})}
    for role in comptes.ROLES_NOLOGIN:
        assert attributs[role][:5] == (False, False, False, False, False), role
    for utilisateur in NOMS_UTILISATEURS:
        assert attributs[utilisateur] == (True, False, False, False, False, comptes.LIMITE_CONNEXIONS), utilisateur
    assert appartenances == {
        (u, r): ((False, True) if r == comptes.ROLE_PROPRIETAIRE else (True, False))
        for u, r in comptes.UTILISATEURS.values()
    }
    # Seul le vérificateur SCRAM est connu du serveur.
    connus = verificateurs()
    assert len(connus) == len(comptes.UTILISATEURS)
    assert all(v.startswith("SCRAM-SHA-256$") for v in connus.values())
    assert not any(m in v for v in connus.values() for m in mots_de_passe(sortie).values())


def test_base_a_role_proprietaire_et_fermee_a_public(sortie):
    with conftest._moteur_admin().connect() as connexion:
        proprietaire, acl = connexion.execute(text(
            "SELECT pg_get_userbyid(datdba), datacl::text[] FROM pg_database WHERE datname = :b"), {"b": BASE}).one()
        connexion_permise = {u: connexion.execute(text("SELECT has_database_privilege(:u, :b, 'CONNECT')"),
                                                  {"u": u, "b": BASE}).scalar()
                             for u in NOMS_UTILISATEURS}
    assert proprietaire == comptes.ROLE_PROPRIETAIRE
    # Entrée PUBLIC : « =Tc/… » ; aucune ne doit rester.
    assert not [entree for entree in acl if entree.startswith("=")]
    assert all(connexion_permise.values())


def test_relance_garde_les_mots_de_passe(copie_sortie):
    avant, verifs_avant = copie_sortie.read_text(encoding="utf-8"), verificateurs()
    _provisionner(copie_sortie)
    assert copie_sortie.read_text(encoding="utf-8") == avant
    # Vérificateur réappliqué (nouveau sel), même mot de passe : connexion acceptée.
    assert set(verificateurs()) == set(verifs_avant)
    assert se_connecte(urls(copie_sortie)["API"]) == "api_user"


def test_utilisateur_absent_du_fichier_recoit_un_nouveau_mot_de_passe(copie_sortie):
    avant = mots_de_passe(copie_sortie)
    lignes = [l for l in copie_sortie.read_text(encoding="utf-8").splitlines()
              if not l.startswith("DATABASE_URL_COTES=")]
    copie_sortie.write_text("\n".join(lignes) + "\n", encoding="utf-8")

    _provisionner(copie_sortie)

    apres = mots_de_passe(copie_sortie)
    assert apres["COTES"] != avant["COTES"]
    assert {c: m for c, m in apres.items() if c != "COTES"} == {c: m for c, m in avant.items() if c != "COTES"}
    assert se_connecte(urls(copie_sortie)["COTES"]) == "cotes_user"


def test_lignes_export_et_guillemets_relues(copie_sortie):
    avant = mots_de_passe(copie_sortie)
    lignes = []
    for ligne in copie_sortie.read_text(encoding="utf-8").splitlines():
        nom, _sep, valeur = ligne.partition("=")
        lignes.append(f"export {nom} = '{valeur}'" if nom.endswith("_API") else f'{nom}="{valeur}"')
    copie_sortie.write_text("\n".join(lignes) + "\n", encoding="utf-8")

    _provisionner(copie_sortie)

    assert mots_de_passe(copie_sortie) == avant
    contenu = copie_sortie.read_text(encoding="utf-8")
    assert contenu.count("DATABASE_URL_API") == 1 and "export" not in contenu
    assert se_connecte(urls(copie_sortie)["API"]) == "api_user"


def test_utilisateur_supprime_du_serveur_recree_avec_le_mot_de_passe_du_fichier(sortie):
    with conftest._moteur_admin().connect() as connexion:
        connexion.execute(text(f'REVOKE CONNECT ON DATABASE "{BASE}" FROM backoffice_user'))
        connexion.execute(text("DROP ROLE backoffice_user"))
    contenu = sortie.read_text(encoding="utf-8")

    _provisionner(sortie)

    assert sortie.read_text(encoding="utf-8") == contenu
    assert se_connecte(urls(sortie)["BACKOFFICE"]) == "backoffice_user"


def test_renouveler_sans_rien_afficher_ni_journaliser(copie_sortie, depot, monkeypatch, capsys, caplog):
    avant = mots_de_passe(copie_sortie)
    hote, port = _hote_port()
    monkeypatch.setenv("POSTGRES_ADMIN_URL", conftest.URL_POSTGRES_TEST)
    caplog.set_level("DEBUG")

    code = _provisionnement().main(["--sortie", str(copie_sortie), "--hote", hote, "--port", str(port),
                                    "--base", BASE, "--renouveler"])

    assert code == 0
    apres = mots_de_passe(copie_sortie)
    assert set(apres) == set(comptes.COMPTES_LOGIN)
    assert all(apres[c] != avant[c] for c in apres)
    sorties = capsys.readouterr()
    traces = sorties.out + sorties.err + caplog.text
    for secret in list(avant.values()) + list(apres.values()):
        assert secret not in traces
    assert conftest.URL_POSTGRES_TEST not in traces
    assert "DATABASE_URL_API" in caplog.text
    # Le fichier est ignoré : rien de nouveau à suivre dans le dépôt.
    etat = subprocess.run(["git", "status", "--porcelain"], cwd=depot, capture_output=True, text=True, check=True)
    assert etat.stdout.split() == ["??", ".gitignore"]
    if os.name != "nt":  # NTFS : le mode 0600 n'est pas appliqué (docs/postgresql-dev.md)
        assert os.stat(copie_sortie).st_mode & 0o077 == 0
    for cle in comptes.UTILISATEURS:
        assert se_connecte(urls(copie_sortie)[cle]) == comptes.UTILISATEURS[cle][0]
    # L'ancien mot de passe ne vaut plus.
    with pytest.raises(DBAPIError):
        se_connecte(make_url(urls(copie_sortie)["API"]).set(password=avant["API"]))


def test_fichier_ecrit_avant_les_mots_de_passe(copie_sortie, monkeypatch):
    """Un échec en cours de route (ici le 3e utilisateur) ne perd aucun mot de
    passe : le fichier les tient déjà, et la relance les applique tous."""
    prov = _provisionnement()
    original = prov._creer_utilisateur
    appels = itertools.count()

    def en_panne(connexion, utilisateur, *args, **kwargs):
        if next(appels) == 2:
            raise RuntimeError("ALTER ROLE en échec (simulé)")
        return original(connexion, utilisateur, *args, **kwargs)

    monkeypatch.setattr(prov, "_creer_utilisateur", en_panne)
    avant = mots_de_passe(copie_sortie)
    with pytest.raises(RuntimeError, match="simulé"):
        _provisionner(copie_sortie, renouveler=True)
    ecrits = mots_de_passe(copie_sortie)
    assert all(ecrits[c] != avant[c] for c in ecrits)

    monkeypatch.setattr(prov, "_creer_utilisateur", original)
    _provisionner(copie_sortie)

    assert mots_de_passe(copie_sortie) == ecrits
    for cle in comptes.UTILISATEURS:
        assert se_connecte(urls(copie_sortie)[cle]) == comptes.UTILISATEURS[cle][0]


def test_autre_appartenance_refusee_sans_rien_changer(copie_sortie):
    prov = _provisionnement()
    contenu, verifs = copie_sortie.read_text(encoding="utf-8"), verificateurs()
    with conftest._moteur_admin().connect() as connexion:
        connexion.execute(text("GRANT pg_read_all_data TO cotes_user"))
    try:
        with pytest.raises(prov.ProvisionnementRefuse, match="cotes_user est aussi membre de pg_read_all_data"):
            _provisionner(copie_sortie, renouveler=True)
    finally:
        with conftest._moteur_admin().connect() as connexion:
            connexion.execute(text("REVOKE pg_read_all_data FROM cotes_user"))
    assert copie_sortie.read_text(encoding="utf-8") == contenu
    assert verificateurs() == verifs


def test_cible_non_ignoree_refusee_avant_tout_changement(depot, tmp_path):
    prov = _provisionnement()
    base = f"{conftest.PREFIXE_BASES}jamais_creee"
    verifs = verificateurs()
    # Story 7.2-B2b : hors de tout dépôt git, refus sauf --hors-depot.
    for cible, motif in ((depot / "sortie.txt", "ignoré par git"),
                         (tmp_path / ".env.hors_depot", "hors de tout dépôt git")):
        with pytest.raises(prov.ProvisionnementRefuse, match=motif):
            _provisionner(cible, base=base)
        assert not cible.exists()
    with conftest._moteur_admin().connect() as connexion:
        assert connexion.execute(text("SELECT count(*) FROM pg_database WHERE datname = :b"), {"b": base}).scalar() == 0
    assert verificateurs() == verifs


def test_fichiers_par_service_hors_depot_connectent_chacun_son_utilisateur(sortie, tmp_path_factory):
    """Story 7.2-B2b : --sortie-services et --hors-depot (conteneur sans git).
    La référence est une copie du fichier partagé : mêmes mots de passe (les
    URL du fichier partagé restent valables) ; chaque fichier ne donne que
    son utilisateur."""
    prov = _provisionnement()
    dossier = tmp_path_factory.mktemp("secrets_hors_depot")
    reference = dossier / "provisionnement.env"
    shutil.copyfile(sortie, reference)
    hote, port = _hote_port()
    prov.provisionner(conftest.URL_POSTGRES_TEST, reference, hote, port, BASE,
                      sortie_services=dossier, hors_depot=True)
    assert se_connecte(urls(sortie)["API"]) == "api_user"
    attendus = {"api.env": ("DATABASE_URL", "api_user"), "ingestion.env": ("DATABASE_URL", "ingestion_user"),
                "cotes.env": ("DATABASE_URL", "cotes_user"), "pronostics.env": ("DATABASE_URL", "pronostics_user"),
                "sauvegarde.env": ("DATABASE_URL_SAUVEGARDE", "sauvegarde_user"),
                "migration.env": ("DATABASE_URL_MIGRATION", "migration_user")}
    for nom, (variable, utilisateur) in attendus.items():
        lignes = dict(l.split("=", 1) for l in (dossier / nom).read_text(encoding="utf-8").splitlines())
        assert se_connecte(lignes[variable]) == utilisateur, nom
    api = dict(l.split("=", 1) for l in (dossier / "api.env").read_text(encoding="utf-8").splitlines())
    assert set(api) == {"DATABASE_URL", "DATABASE_URL_MIGRATION"}
    assert se_connecte(api["DATABASE_URL_MIGRATION"]) == "migration_user"


def test_base_existante_d_un_autre_proprietaire_refusee(depot, sortie):
    prov = _provisionnement()
    base = f"{conftest.PREFIXE_BASES}autre_proprietaire"
    verifs = verificateurs()
    with conftest._moteur_admin().connect() as connexion:
        connexion.execute(text(f'CREATE DATABASE "{base}"'))
    try:
        with pytest.raises(prov.ProvisionnementRefuse, match="propriétaire postgres"):
            _provisionner(depot / ".env.autre", base=base)
        assert not (depot / ".env.autre").exists()
    finally:
        conftest.supprimer_base_postgres(base)
    # Refusé avant tout changement.
    assert verificateurs() == verifs
    assert se_connecte(urls(sortie)["API"]) == "api_user"


# -- vrais utilisateurs LOGIN

def test_pronostics_user_publie_un_run_ml(sortie, course):
    repository = Repository(urls(sortie)["PRONOSTICS"])
    chevaux = [{"num_pmu": 1, "probabilite": 0.6, "probabilite_fondamentale": 0.55},
               {"num_pmu": 2, "probabilite": 0.4, "probabilite_fondamentale": 0.45}]
    run_id = repository.enregistrer_pronostic_ml(course, "matin", datetime(2026, 12, 26, 9, 0), chevaux, [], {},
                                                 modele_version="abc", donnees_le=None)
    repository.engine.dispose()
    engine = _moteur(sortie, "BACKOFFICE")
    with engine.connect() as connexion:
        assert connexion.execute(text(
            "SELECT count(*) FROM courses.prediction_chevaux WHERE run_id = :r"), {"r": run_id}).scalar() == 2
    engine.dispose()


def test_api_user_refuse_un_run_ml(sortie, course):
    engine = _moteur(sortie, "API")
    with pytest.raises(DBAPIError) as erreur:
        with engine.begin() as connexion:
            connexion.execute(text(INSERER_RUN), {"c": course, "v": "ml"})
    engine.dispose()
    assert erreur.value.orig.sqlstate == REFUS


def test_migration_user_sans_set_role_ne_lit_rien(sortie):
    """INHERIT FALSE : sans SET ROLE, migration_user n'a aucun droit."""
    engine = _moteur(sortie, "MIGRATION")
    with pytest.raises(DBAPIError) as erreur:
        with engine.connect() as connexion:
            connexion.execute(text("SELECT count(*) FROM courses.prediction_runs"))
    engine.dispose()
    assert erreur.value.orig.sqlstate == REFUS


# -- compte de sauvegarde (story 7.2-B2a)

def test_compte_sauvegarde_attributs_et_appartenance(sortie):
    """NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE, CONNECTION LIMIT 2,
    membre du seul pg_read_all_data (INHERIT TRUE, SET FALSE)."""
    with conftest._moteur_admin().connect() as connexion:
        attributs = connexion.execute(text(
            "SELECT rolcanlogin, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole, rolconnlimit "
            "FROM pg_roles WHERE rolname = :u"), {"u": comptes.UTILISATEUR_SAUVEGARDE}).one()
        appartenances = connexion.execute(text(
            "SELECT g.rolname, m.inherit_option, m.set_option FROM pg_auth_members m "
            "JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles u ON u.oid = m.member WHERE u.rolname = :u"),
            {"u": comptes.UTILISATEUR_SAUVEGARDE}).all()
    assert tuple(attributs) == (True, False, True, False, False, 2)
    assert comptes.LIMITE_CONNEXIONS_SAUVEGARDE == 2
    assert [tuple(a) for a in appartenances] == [(comptes.ROLE_LECTURE_TOTALE, True, False)]


def test_compte_sauvegarde_ne_possede_rien_et_n_ecrit_rien(sortie, course):
    engine = _moteur(sortie, comptes.CLE_SAUVEGARDE)
    reference = creer_moteur(conftest.url_base_postgres(BASE))
    try:
        with engine.connect() as connexion, reference.connect() as admin:
            # Ni objet, ni schéma, ni la base.
            possede = connexion.execute(comptes._POSSEDE, {
                "schemas": ["courses", "comptes", "audit", "public"], "u": comptes.UTILISATEUR_SAUVEGARDE}).scalar()
            assert possede is None
            assert admin.execute(text("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = :b"),
                                 {"b": BASE}).scalar() != comptes.UTILISATEUR_SAUVEGARDE
            # Il lit tout (BYPASSRLS sous FORCE RLS).
            for table in ("courses", "participations"):
                requete = text(f"SELECT count(*) FROM courses.{table}")
                assert connexion.execute(requete).scalar() == admin.execute(requete).scalar() > 0
        for instruction in (
                "INSERT INTO courses.chevaux DEFAULT VALUES",
                "UPDATE courses.courses SET hippodrome = 'X'",
                "DELETE FROM courses.participations",
                "INSERT INTO courses.performances_historiques_quarantaine DEFAULT VALUES",
                "UPDATE courses.performances_historiques_quarantaine SET id = id",
                "DELETE FROM courses.performances_historiques_quarantaine",
                "CREATE TABLE courses.essai_b2a (id int)"):
            with pytest.raises(DBAPIError) as erreur:
                with engine.begin() as connexion:
                    connexion.execute(text(instruction))
            assert erreur.value.orig.sqlstate == REFUS, instruction
    finally:
        engine.dispose()
        reference.dispose()


def test_garde_refuse_le_compte_de_sauvegarde(sortie, sans_echappement):
    """Un service lancé avec sauvegarde_user est refusé (BYPASSRLS)."""
    engine = _moteur(sortie, comptes.CLE_SAUVEGARDE)
    try:
        with pytest.raises(comptes.CompteRefuse, match="sauvegarde_user a l'attribut BYPASSRLS"):
            comptes.verifier_compte_service(engine)
    finally:
        engine.dispose()


# -- garde des comptes

@pytest.mark.parametrize("cle", SERVICES)
def test_garde_accepte_chaque_service(sortie, sans_echappement, cle, caplog):
    repository = Repository(urls(sortie)[cle])
    try:
        assert migration.base_a_jour_sinon_signaler(repository), caplog.text
    finally:
        repository.engine.dispose()


def test_compte_accepte_memorise_pour_le_moteur(sortie, sans_echappement, monkeypatch):
    engine = _moteur(sortie, "API")
    try:
        comptes.verifier_compte_service(engine)
        monkeypatch.setattr(comptes, "raison_refus", lambda connexion: pytest.fail("revérifié"))
        comptes.verifier_compte_service(engine)  # mémorisé : aucune connexion
    finally:
        engine.dispose()


def test_compte_refuse_jamais_memorise(sortie, sans_echappement, monkeypatch):
    engine = creer_moteur(conftest.url_base_postgres(BASE))
    try:
        for _ in range(2):
            with pytest.raises(comptes.CompteRefuse):
                comptes.verifier_compte_service(engine)
    finally:
        engine.dispose()


_jetables = itertools.count()


@pytest.fixture
def utilisateur_jetable(sortie):
    """Fabrique d'utilisateurs LOGIN de test (mot de passe aléatoire, jamais
    affiché), supprimés à la fin avec leurs objets dans BASE."""
    admin = conftest._moteur_admin()
    crees = []

    def creer(attributs: str = "", roles=()) -> str:
        nom = f"jetable_7_2b1_{os.getpid()}_{next(_jetables)}"
        mot_de_passe = secrets.token_urlsafe(16)
        with admin.connect() as connexion:
            connexion.execute(text(f"DROP ROLE IF EXISTS {nom}"))
            connexion.execute(text(f"CREATE ROLE {nom} LOGIN {attributs} PASSWORD '{mot_de_passe}'"))
            connexion.execute(text(f'GRANT CONNECT ON DATABASE "{BASE}" TO {nom}'))
            for role in roles:
                connexion.execute(text(f"GRANT {role} TO {nom}"))
        crees.append(nom)
        return make_url(urls(sortie)["API"]).set(username=nom, password=mot_de_passe).render_as_string(
            hide_password=False)

    yield creer
    with admin.connect() as connexion:
        for nom in crees:
            connexion.execute(text(f'REVOKE CONNECT ON DATABASE "{BASE}" FROM {nom}'))
            connexion.execute(text(f"DROP ROLE IF EXISTS {nom}"))


@pytest.mark.parametrize("cas, raison", [
    ("migration", "membre de role_proprietaire"),
    ("super_utilisateur", "super-utilisateur"),
    ("bypassrls", "BYPASSRLS"),
    ("createdb", "CREATEDB"),
    ("createrole", "CREATEROLE"),
    ("deux_roles", "exactement un rôle applicatif (role_api, role_cotes)"),
    ("aucun_role", "exactement un rôle applicatif (aucun)"),
    ("pg_read_all_data", "membre de pg_read_all_data, hors des rôles applicatifs"),
])
def test_garde_refuse(sortie, sans_echappement, utilisateur_jetable, caplog, cas, raison):
    url = {
        "migration": lambda: urls(sortie)["MIGRATION"],
        "super_utilisateur": lambda: conftest.url_base_postgres(BASE),
        "bypassrls": lambda: utilisateur_jetable("BYPASSRLS", ["role_api"]),
        "createdb": lambda: utilisateur_jetable("CREATEDB", ["role_api"]),
        "createrole": lambda: utilisateur_jetable("CREATEROLE", ["role_api"]),
        "deux_roles": lambda: utilisateur_jetable("", ["role_api", "role_cotes"]),
        "aucun_role": lambda: utilisateur_jetable(),
        "pg_read_all_data": lambda: utilisateur_jetable("", ["role_backoffice", "pg_read_all_data"]),
    }[cas]()
    repository = Repository(url)
    try:
        assert not migration.base_a_jour_sinon_signaler(repository)
        with pytest.raises(SystemExit) as sortie_job:
            migration.exiger_base_a_jour(repository)
        assert sortie_job.value.code == migration.CODE_BASE_NON_A_JOUR
    finally:
        repository.engine.dispose()
    assert raison in caplog.text
    assert "aucune écriture" in caplog.text


@pytest.mark.parametrize("objet, creer, supprimer, attendu", [
    ("table", "CREATE TABLE courses.essai_7_2b1 (id integer); ALTER TABLE courses.essai_7_2b1 OWNER TO {groupe}",
     "DROP TABLE IF EXISTS courses.essai_7_2b1", "possède table courses.essai_7_2b1"),
    ("schéma", "CREATE SCHEMA essai_7_2b1; ALTER SCHEMA courses OWNER TO {groupe}",
     "ALTER SCHEMA courses OWNER TO role_proprietaire; DROP SCHEMA IF EXISTS essai_7_2b1",
     "possède schéma courses"),
    ("fonction", "CREATE FUNCTION audit.essai_7_2b1() RETURNS int LANGUAGE sql AS 'SELECT 1'; "
     "ALTER FUNCTION audit.essai_7_2b1() OWNER TO {groupe}",
     "DROP FUNCTION IF EXISTS audit.essai_7_2b1()", "possède fonction audit.essai_7_2b1"),
])
def test_garde_refuse_le_proprietaire_par_appartenance(sortie, sans_echappement, utilisateur_jetable, objet, creer,
                                                       supprimer, attendu):
    """Un utilisateur qui hérite d'un rôle propriétaire d'un objet."""
    url = utilisateur_jetable("", ["role_api"])
    nom = make_url(url).username
    groupe = f"{nom}_groupe"
    with conftest._moteur_admin().connect() as connexion:
        connexion.execute(text(f"DROP ROLE IF EXISTS {groupe}"))
        connexion.execute(text(f"CREATE ROLE {groupe} NOLOGIN"))
        connexion.execute(text(f"GRANT {groupe} TO {nom}"))
    moteur_base = creer_moteur(conftest.url_base_postgres(BASE))
    try:
        with moteur_base.begin() as connexion:
            for instruction in creer.format(groupe=groupe).split("; "):
                connexion.execute(text(instruction))
        engine = creer_moteur(url)
        with pytest.raises(comptes.CompteRefuse, match=attendu):
            comptes.verifier_compte_service(engine)
        engine.dispose()
    finally:
        with moteur_base.begin() as connexion:
            for instruction in supprimer.split("; "):
                connexion.execute(text(instruction))
        moteur_base.dispose()
        with conftest._moteur_admin().connect() as connexion:
            connexion.execute(text(f"DROP ROLE IF EXISTS {groupe}"))


def test_garde_refuse_si_role_proprietaire_absent(sortie, sans_echappement):
    renomme = f"role_proprietaire_cache_{os.getpid()}"
    with conftest._moteur_admin().connect() as connexion:
        connexion.execute(text(f"ALTER ROLE role_proprietaire RENAME TO {renomme}"))
    try:
        engine = _moteur(sortie, "API")
        with pytest.raises(comptes.CompteRefuse, match="role_proprietaire absent"):
            comptes.verifier_compte_service(engine)
        engine.dispose()
    finally:
        with conftest._moteur_admin().connect() as connexion:
            connexion.execute(text(f"ALTER ROLE {renomme} RENAME TO role_proprietaire"))


def test_echappement_ignore_en_production(sortie, monkeypatch, caplog):
    monkeypatch.setenv(comptes.VARIABLE_ECHAPPEMENT, comptes.VALEUR_ECHAPPEMENT)
    engine = creer_moteur(conftest.url_base_postgres(BASE))
    try:
        comptes.verifier_compte_service(engine)  # hors production : désactivée
        monkeypatch.setenv("APP_ENV", "production")
        with pytest.raises(comptes.CompteRefuse, match="super-utilisateur"):
            comptes.verifier_compte_service(engine)
    finally:
        engine.dispose()
    assert "ignorée" in caplog.text


# -- migration et démarrage de l'api

def test_migration_refusee_sans_set_role_proprietaire(sortie):
    with pytest.raises(comptes.MigrationRefusee, match="scripts/provisionner_postgresql.py"):
        command.upgrade(migration.config_alembic(urls(sortie)["API"]), "head")


def test_demarrage_avec_migration_user_et_api_user(sortie, sans_echappement, monkeypatch):
    from test_migration import Lanceur, demarrer_api

    monkeypatch.setenv("DATABASE_URL_MIGRATION", urls(sortie)["MIGRATION"])
    monkeypatch.setenv("DATABASE_URL", urls(sortie)["API"])
    lanceur = Lanceur()

    assert demarrer_api.main([], lancer=lanceur) == 0
    assert lanceur.appels == 1


@pytest.mark.parametrize("cas, raison", [
    ("migration_user", "migration_user est membre de role_proprietaire (compte de migration)"),
    ("super_utilisateur", "postgres est super-utilisateur"),
])
def test_demarrage_refuse_si_l_api_sert_avec_un_compte_interdit(sortie, sans_echappement, monkeypatch, caplog,
                                                                cas, raison):
    from test_migration import Lanceur, demarrer_api

    super_utilisateur = conftest.url_base_postgres(BASE)
    # Migration et api : deux utilisateurs différents, même base ; la garde
    # seule doit refuser le compte de l'api.
    migrer, servir = ((super_utilisateur, urls(sortie)["MIGRATION"]) if cas == "migration_user"
                      else (urls(sortie)["MIGRATION"], super_utilisateur))
    monkeypatch.setenv("DATABASE_URL_MIGRATION", migrer)
    monkeypatch.setenv("DATABASE_URL", servir)
    lanceur = Lanceur()

    assert demarrer_api.main([], lancer=lanceur) == 1
    assert lanceur.appels == 0
    assert f"{raison} ; api non démarrée" in caplog.text
