"""Story 7.2-A : schémas, rôles, droits et RLS sur un vrai PostgreSQL.

Une ligne de la matrice I/O de la spec par test (voir
_bmad-output/implementation-artifacts/spec-7-2a-postgresql-schemas-roles.md).
Les rôles sont endossés par `SET ROLE` depuis le super-utilisateur de
TEST_POSTGRES_URL : la RLS s'applique alors (le rôle endossé n'est ni
super-utilisateur ni propriétaire des tables). Depuis la story 7.2-B1, les
tables appartiennent à `role_proprietaire`, lui aussi soumis à la RLS forcée
(révision 0005). Les vrais utilisateurs LOGIN sont dans
test_postgresql_comptes.py. Sans TEST_POSTGRES_URL, tout le module est
ignoré, avec la raison (docs/postgresql-dev.md)."""

import os
from datetime import date, datetime, timezone

import pytest
from alembic import command
from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

import conftest
from app.data import migration
from app.data.base_donnees import SCHEMAS, creer_moteur
from app.data.pmu_client import CourseInfo, PartantInfo, PerformancePassee
from app.data.repository import Repository
from app.engine.scoring import HorseAnalysis

pytestmark = pytest.mark.skipif(not conftest.postgres_actif(), reason=conftest.RAISON_SANS_POSTGRES)

ROLES = ("role_ingestion", "role_cotes", "role_pronostics", "role_api", "role_backoffice")
PROPRIETAIRE = "role_proprietaire"
TABLES = ("chevaux", "cotes_instantanees", "courses", "participations", "performances_historiques",
          "performances_historiques_quarantaine",
          "prediction_chevaux", "prediction_runs")
TABLES_JAMAIS_REECRITES = ("prediction_runs", "prediction_chevaux", "cotes_instantanees")
DEPART = datetime(2026, 12, 24, 15, 0)
# SQLSTATE 42501 : insufficient_privilege (droit absent ou politique RLS violée).
REFUS = "42501"


# -- préparation

@pytest.fixture
def url(tmp_path):
    return conftest.creer_base_migree(tmp_path / "ignoree.db")


@pytest.fixture
def proprietaire(url):
    """Moteur du super-utilisateur (hors RLS ; les tables appartiennent à
    `role_proprietaire`, endossé par `SET LOCAL ROLE`)."""
    engine = creer_moteur(url)
    yield engine
    engine.dispose()


def _partant(num: int, nom: str) -> PartantInfo:
    return PartantInfo(
        num_pmu=num, nom=nom, age=4, sexe="MALES", statut="PARTANT", driver_jockey=None, entraineur=None,
        musique=None, nombre_courses=3, inedit=False, handicap_poids=None, cote_reference=3.0, cote_direct=2.5,
        ordre_arrivee=None, incident=None,
    )


@pytest.fixture
def course(url):
    """Une course à venir et deux partants, écrits par le propriétaire."""
    repository = Repository(url)
    course = repository.upsert_course(CourseInfo(
        date=DEPART.date(), numero_reunion=1, numero_course=1, hippodrome="Deauville", pays="FRA",
        libelle="Prix", discipline="plat", discipline_brute="PLAT", distance=1600.0, allocation=None,
        corde=None, nb_partants_declares=2, arrivee_definitive=False, heure_depart=DEPART, terrain="Bon souple",
    ))
    repository.save_partants(course.id, [_partant(1, "ALPHA"), _partant(2, "BETA")])
    repository.engine.dispose()
    return course.id


def repository_en_role(url: str, role: str) -> Repository:
    """Repository dont chaque connexion endosse `role` (validé tout de suite :
    un ROLLBACK du pool n'annule pas le SET ROLE)."""
    repository = Repository(url)

    @event.listens_for(repository.engine, "connect")
    def _endosser(dbapi_connection, _record):
        with dbapi_connection.cursor() as curseur:
            curseur.execute(f"SET ROLE {role}")
        dbapi_connection.commit()

    return repository


def executer(engine, role: str, sql: str, **parametres):
    """Exécute `sql` sous `role`, dans une transaction validée."""
    with engine.begin() as connexion:
        connexion.execute(text(f"SET LOCAL ROLE {role}"))
        return connexion.execute(text(sql), parametres)


def refuse(engine, role: str, sql: str, **parametres) -> str:
    with pytest.raises(DBAPIError) as erreur:
        executer(engine, role, sql, **parametres)
    assert erreur.value.orig.sqlstate == REFUS, erreur.value
    return str(erreur.value.orig)


def _run(engine, variante: str) -> int:
    """Run inséré par le super-utilisateur (hors RLS)."""
    with engine.begin() as connexion:
        return connexion.execute(text(
            "INSERT INTO courses.prediction_runs (course_id, cree_le, variante, degradee, manques) "
            "SELECT id, :t, :v, false, '[]' FROM courses.courses LIMIT 1 RETURNING id"
        ), {"t": datetime(2026, 12, 24, 9, 0), "v": variante}).scalar_one()


INSERER_RUN = (
    "INSERT INTO courses.prediction_runs (course_id, cree_le, variante, degradee, manques) "
    "SELECT id, now(), :v, false, '[]' FROM courses.courses LIMIT 1"
)
INSERER_CHEVAL = "INSERT INTO courses.prediction_chevaux (run_id, num_pmu, probabilite) VALUES (:r, 1, 0.5)"


# -- upgrade sur une base vide

def test_upgrade_cree_schemas_tables_roles_et_politiques(proprietaire):
    with proprietaire.connect() as connexion:
        schemas = {r[0] for r in connexion.execute(text(
            "SELECT nspname FROM pg_namespace WHERE nspname = ANY(:s)"), {"s": list(SCHEMAS)})}
        tables = sorted(r[0] for r in connexion.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'courses'")))
        vides = connexion.execute(text(
            "SELECT count(*) FROM pg_tables WHERE schemaname IN ('comptes', 'audit')")).scalar()
        roles = {r[0]: r[1] for r in connexion.execute(text(
            "SELECT rolname, rolcanlogin FROM pg_roles WHERE rolname = ANY(:r)"), {"r": list(ROLES) + [PROPRIETAIRE]})}
        rls = {r[0]: r[1] for r in connexion.execute(text(
            "SELECT relname, relforcerowsecurity FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'courses' AND c.relrowsecurity"))}
        version = connexion.execute(text(
            "SELECT table_schema FROM information_schema.tables WHERE table_name = 'alembic_version'")).scalar()
    assert schemas == set(SCHEMAS)
    assert tuple(tables) == TABLES
    assert vides == 0
    assert roles == {role: False for role in ROLES + (PROPRIETAIRE,)}  # NOLOGIN
    # Forcée : le propriétaire y est soumis (0005).
    assert rls == {table: True for table in TABLES_JAMAIS_REECRITES}
    assert version == "public"
    assert migration.etat_base(proprietaire) == migration.A_JOUR
    assert migration.compter_lignes(proprietaire) == {f"courses.{table}": 0 for table in TABLES}


@pytest.fixture
def roles_avec_membres():
    """Un membre dans chacun des cinq rôles, comme en production (les
    utilisateurs LOGIN). Sinon le downgrade de 0002, exécuté sous
    `role_proprietaire` (sans CREATEROLE), tenterait DROP ROLE et serait
    refusé ; la suppression des rôles relève du script de provisionnement."""
    membre = f"membre_7_2b1_{os.getpid()}"
    admin = conftest._moteur_admin()
    with admin.connect() as connexion:
        connexion.execute(text(f"DROP ROLE IF EXISTS {membre}"))
        connexion.execute(text(f"CREATE ROLE {membre} NOLOGIN IN ROLE {', '.join(ROLES)}"))
    yield membre
    with admin.connect() as connexion:
        connexion.execute(text(f"DROP ROLE IF EXISTS {membre}"))


def test_downgrade_puis_upgrade(url, proprietaire, roles_avec_membres):
    config = migration.config_alembic(url)
    command.downgrade(config, migration.REVISION_BASELINE)
    with proprietaire.connect() as connexion:
        assert connexion.execute(text(
            "SELECT count(*) FROM pg_namespace WHERE nspname IN ('comptes', 'audit')")).scalar() == 0
        assert connexion.execute(text("SELECT count(*) FROM pg_policies")).scalar() == 0
    command.upgrade(config, "head")
    assert migration.revision_a_jour(proprietaire)


def test_compter_lignes_couvre_les_trois_schemas(proprietaire):
    with proprietaire.begin() as connexion:
        connexion.execute(text("CREATE TABLE comptes.essai (id integer)"))
        connexion.execute(text("INSERT INTO comptes.essai VALUES (1), (2)"))
    assert migration.compter_lignes(proprietaire)["comptes.essai"] == 2
    assert "comptes.essai" in migration.tables_applicatives(proprietaire)


def test_downgrade_garde_un_role_qui_a_des_membres(url, proprietaire, roles_avec_membres):
    membre = f"membre_7_2a_{os.getpid()}"
    with proprietaire.begin() as connexion:
        connexion.execute(text(f"DROP ROLE IF EXISTS {membre}"))
        connexion.execute(text(f"CREATE ROLE {membre} NOLOGIN IN ROLE role_api"))
    try:
        command.downgrade(migration.config_alembic(url), migration.REVISION_BASELINE)
        with proprietaire.connect() as connexion:
            assert connexion.execute(text("SELECT count(*) FROM pg_roles WHERE rolname = 'role_api'")).scalar() == 1
        command.upgrade(migration.config_alembic(url), "head")
    finally:
        with proprietaire.begin() as connexion:
            connexion.execute(text(f"DROP ROLE IF EXISTS {membre}"))


@pytest.mark.parametrize("role", ROLES)
def test_chaque_role_lit_la_revision_de_la_base(url, role):
    """Les services vérifient la révision avant d'écrire (exiger_base_a_jour)."""
    repository = repository_en_role(url, role)
    with repository.engine.connect() as connexion:
        assert connexion.execute(text("SELECT current_user")).scalar() == role
    assert repository.revision_a_jour()
    migration.exiger_base_a_jour(repository)  # ne sort pas
    repository.engine.dispose()


# -- role_pronostics

def test_pronostics_insere_ml_pas_live(proprietaire, course):
    executer(proprietaire, "role_pronostics", INSERER_RUN, v="ml")
    message = refuse(proprietaire, "role_pronostics", INSERER_RUN, v="live")
    assert "row-level security" in message


def test_pronostics_par_le_repository(url, course):
    repository = repository_en_role(url, "role_pronostics")
    chevaux = [{"num_pmu": 1, "probabilite": 0.6, "probabilite_fondamentale": 0.55},
               {"num_pmu": 2, "probabilite": 0.4, "probabilite_fondamentale": 0.45}]
    run_id = repository.enregistrer_pronostic_ml(course, "matin", datetime(2026, 12, 24, 9, 0), chevaux, [], {},
                                                 modele_version="abc", donnees_le=None)
    assert run_id is not None
    # Déjà écrit (index unique partiel) : None, sans erreur de droits.
    assert repository.enregistrer_pronostic_ml(course, "matin", datetime(2026, 12, 24, 9, 1), chevaux, [], {},
                                               modele_version="abc", donnees_le=None) is None
    repository.engine.dispose()


# -- role_api

def test_api_insere_app_pas_ml_ni_instantane(proprietaire, course):
    executer(proprietaire, "role_api", INSERER_RUN, v="app")
    assert "row-level security" in refuse(proprietaire, "role_api", INSERER_RUN, v="ml")
    message = refuse(
        proprietaire, "role_api",
        "INSERT INTO courses.cotes_instantanees (course_id, participation_id, cible_minutes, pris_le) "
        "SELECT course_id, id, 60, now() FROM courses.participations LIMIT 1",
    )
    assert "permission denied" in message


def test_post_pronostics_sous_role_api(url, course, monkeypatch):
    from fastapi.testclient import TestClient

    from app.api import routes_pronostics
    from app.main import app

    repository = repository_en_role(url, "role_api")
    monkeypatch.setattr(routes_pronostics, "repository", repository)
    monkeypatch.setattr(routes_pronostics, "maintenant", lambda: datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc))
    corps = {
        "course_id": course, "installation_id": "3f9a1c2e7b4d4e0f",
        "chevaux": [{"num_pmu": 1, "probabilite": 0.62, "cote": 2.5}, {"num_pmu": 2, "probabilite": 0.38}],
        "parametres": {"contraste": 3}, "reglages_par_defaut": True, "donnees_modifiees": False, "terrain": 0.97,
    }

    reponse = TestClient(app).post("/pronostics", json=corps)

    assert reponse.status_code == 201, reponse.text
    with repository.engine.connect() as connexion:
        assert connexion.execute(text(
            "SELECT variante, (SELECT count(*) FROM prediction_chevaux pc WHERE pc.run_id = pr.id) "
            "FROM prediction_runs pr")).all() == [("app", 2)]
    repository.engine.dispose()


def test_save_historique_sous_role_api(url, course):
    repository = repository_en_role(url, "role_api")
    perf = PerformancePassee(date=date(2026, 11, 1), hippodrome="CHANTILLY", discipline="plat", allocation=None,
                             distance=1600.0, nb_participants=10, rang=2, incident=None)
    # Deux fois : la seconde passe par ON CONFLICT DO UPDATE et le DELETE du
    # même jour sous un autre hippodrome.
    repository.save_historique(course, {1: [perf]})
    repository.save_historique(course, {1: [PerformancePassee(**{**perf.__dict__, "hippodrome": "CHANTILLY "})]})
    repository.save_historique(course, {1: [PerformancePassee(**{**perf.__dict__, "rang": 3})]})
    with repository.engine.connect() as connexion:
        assert connexion.execute(text("SELECT hippodrome, rang FROM performances_historiques")).all() == [
            ("CHANTILLY", 3)]
    repository.engine.dispose()


# -- role_ingestion

def test_ecrivains_de_l_ingestion_sous_role_ingestion(url, course):
    repository = repository_en_role(url, "role_ingestion")
    info = CourseInfo(
        date=date(2026, 12, 25), numero_reunion=2, numero_course=3, hippodrome="Vincennes", pays="FRA",
        libelle="Prix de Noël", discipline="trot", discipline_brute="ATTELE", distance=2700.0, allocation=None,
        corde=None, nb_partants_declares=2, arrivee_definitive=False, heure_depart=datetime(2026, 12, 25, 14, 0),
        terrain=None,
    )
    nouvelle = repository.upsert_course(info)
    info.libelle = "Prix de Noël (modifié)"
    assert repository.upsert_course(info).id == nouvelle.id
    repository.save_partants(nouvelle.id, [_partant(1, "GAMMA"), _partant(2, "DELTA")])
    arrivee = [_partant(1, "GAMMA"), _partant(2, "DELTA")]
    arrivee[0].ordre_arrivee, arrivee[1].ordre_arrivee = 2, 1
    repository.update_resultats(nouvelle.id, arrivee, arrivee_definitive=True)
    with repository.engine.connect() as connexion:
        assert connexion.execute(text(
            "SELECT c.libelle, c.finalisee, p.num_pmu, p.rang_arrivee FROM courses c "
            "JOIN participations p ON p.course_id = c.id WHERE c.id = :c ORDER BY p.num_pmu"
        ), {"c": nouvelle.id}).all() == [("Prix de Noël (modifié)", True, 1, 2), ("Prix de Noël (modifié)", True, 2, 1)]
    repository.engine.dispose()


# scheduler : predict.py

@pytest.mark.parametrize("variante", ["live", "rejeu"])
def test_ingestion_insere_live_et_rejeu(url, course, variante):
    repository = repository_en_role(url, "role_ingestion")
    analyses = [HorseAnalysis(nom="", num_pmu=1, probabilite=0.6), HorseAnalysis(nom="", num_pmu=2, probabilite=0.4)]
    run_id = repository.save_prediction_run(course, analyses, variante, datetime(2026, 12, 24, 9, 0), [])
    with repository.engine.connect() as connexion:
        assert connexion.execute(text(
            "SELECT count(*) FROM prediction_chevaux WHERE run_id = :r"), {"r": run_id}).scalar() == 2
    repository.engine.dispose()


def test_ingestion_refuse_ml_et_app(proprietaire, course):
    for variante in ("ml", "app"):
        refuse(proprietaire, "role_ingestion", INSERER_RUN, v=variante)


# -- role_cotes et role_backoffice

def test_cotes_insere_ses_instantanes_et_rien_d_autre(url, proprietaire, course):
    repository = repository_en_role(url, "role_cotes")
    assert repository.enregistrer_instantanes(course, 60, datetime(2026, 12, 24, 14, 0),
                                              [_partant(1, "ALPHA"), _partant(2, "BETA")]) == (2, 0)
    # Paire déjà relevée : ON CONFLICT DO NOTHING, pas d'erreur de droits.
    assert repository.enregistrer_instantanes(course, 60, datetime(2026, 12, 24, 14, 1),
                                              [_partant(1, "ALPHA")]) == (0, 0)
    repository.engine.dispose()
    for variante in ("live", "ml", "app"):
        refuse(proprietaire, "role_cotes", INSERER_RUN, v=variante)
    refuse(proprietaire, "role_cotes", "UPDATE courses.courses SET libelle = 'x'")


def test_backoffice_lit_sans_ecrire(proprietaire, course):
    for table in TABLES:
        executer(proprietaire, "role_backoffice", f"SELECT count(*) FROM courses.{table}")
    refuse(proprietaire, "role_backoffice", "UPDATE courses.courses SET libelle = 'x'")
    refuse(proprietaire, "role_backoffice", INSERER_RUN, v="app")


# -- lignes filles

@pytest.mark.parametrize("role, permise, interdite", [
    ("role_pronostics", "ml", "live"),
    ("role_api", "app", "ml"),
    ("role_ingestion", "live", "app"),
])
def test_ligne_fille_controlee_par_la_variante_du_run_parent(proprietaire, course, role, permise, interdite):
    # Run et cheval dans la même transaction : sinon le scellement (0003)
    # refuserait avant que la RLS ne soit consultée.
    _run_et_cheval(proprietaire, role, permise)
    with pytest.raises(DBAPIError) as erreur:
        _run_et_cheval(proprietaire, role, interdite)
    assert erreur.value.orig.sqlstate == REFUS
    assert "row-level security" in str(erreur.value.orig)


def _run_et_cheval(engine, role: str, variante: str, savepoint: bool = False) -> int:
    """Run écrit par le propriétaire puis cheval inséré sous `role`, dans une
    seule transaction (comme le Repository) ; `savepoint` : le run est écrit
    dans une sous-transaction."""
    with engine.begin() as connexion:
        if savepoint:
            with connexion.begin_nested():
                run_id = connexion.execute(text(INSERER_RUN + " RETURNING id"), {"v": variante}).scalar_one()
        else:
            run_id = connexion.execute(text(INSERER_RUN + " RETURNING id"), {"v": variante}).scalar_one()
        connexion.execute(text(f"SET LOCAL ROLE {role}"))
        connexion.execute(text(INSERER_CHEVAL), {"r": run_id})
    return run_id


def _chevaux(engine, run_id: int) -> int:
    with engine.connect() as connexion:
        return connexion.execute(text(
            "SELECT count(*) FROM courses.prediction_chevaux WHERE run_id = :r"), {"r": run_id}).scalar()


# -- pronostic scellé dès son commit (révision 0003, anomalie N1 de l'audit)

SCELLE = "23514"  # check_violation, levé par le trigger pronostic_scelle


@pytest.mark.parametrize("role, variante", [
    ("role_ingestion", "live"),
    ("role_ingestion", "rejeu"),
    ("role_pronostics", "ml"),
    ("role_api", "app"),
])
def test_aucun_cheval_ajoute_a_un_run_deja_publie(proprietaire, course, role, variante):
    """La RLS accepterait la ligne (bonne variante) : le scellement la refuse."""
    run_id = _run_et_cheval(proprietaire, role, variante)
    with pytest.raises(DBAPIError) as erreur:
        executer(proprietaire, role, INSERER_CHEVAL.replace("VALUES (:r, 1,", "VALUES (:r, 2,"), r=run_id)
    assert erreur.value.orig.sqlstate == SCELLE
    assert "scellé" in str(erreur.value.orig)
    assert _chevaux(proprietaire, run_id) == 1


def test_meme_le_proprietaire_n_ajoute_rien_a_un_run_publie(proprietaire, course):
    run_id = _run(proprietaire, "ml")
    with pytest.raises(DBAPIError) as erreur:
        with proprietaire.begin() as connexion:
            connexion.execute(text(INSERER_CHEVAL), {"r": run_id})
    assert erreur.value.orig.sqlstate == SCELLE
    assert _chevaux(proprietaire, run_id) == 0


def test_run_et_chevaux_dans_le_meme_savepoint_acceptes(proprietaire, course):
    with proprietaire.begin() as connexion:
        with connexion.begin_nested():
            run_id = connexion.execute(text(INSERER_RUN + " RETURNING id"), {"v": "ml"}).scalar_one()
            connexion.execute(text("SET LOCAL ROLE role_pronostics"))
            connexion.execute(text(INSERER_CHEVAL), {"r": run_id})
    assert _chevaux(proprietaire, run_id) == 1


def test_run_d_un_savepoint_libere_ouvert_jusqu_au_commit(proprietaire, course):
    """Le xid d'un SAVEPOINT dépasse celui de la transaction principale :
    le trigger ne doit pas le prendre pour un xid d'une époque passée."""
    run_id = _run_et_cheval(proprietaire, "role_pronostics", "ml", savepoint=True)
    assert _chevaux(proprietaire, run_id) == 1
    with pytest.raises(DBAPIError) as erreur:
        executer(proprietaire, "role_pronostics", INSERER_CHEVAL, r=run_id)
    assert erreur.value.orig.sqlstate == SCELLE


EPOQUE = 2 ** 32


@pytest.mark.parametrize("bas, reference, attendu", [
    (10, 5 * EPOQUE + 10, 5 * EPOQUE + 10),                        # transaction principale
    (12, 5 * EPOQUE + 10, 5 * EPOQUE + 12),                        # SAVEPOINT, xid plus grand
    (3, 5 * EPOQUE + EPOQUE - 6, 6 * EPOQUE + 3),                   # SAVEPOINT passé à l'époque suivante
    (EPOQUE - 6, 6 * EPOQUE + 5, 5 * EPOQUE + EPOQUE - 6),          # run ancien, époque précédente
    (7, 10, 7),                                                    # run plus ancien, même époque
    (2 ** 31 + 20, 10, 2 ** 31 + 20 - EPOQUE),                     # au-delà de 2^31 : passé (négatif, refusé)
])
def test_xid_complet_aux_frontieres_d_epoque(proprietaire, bas, reference, attendu):
    with proprietaire.connect() as connexion:
        assert connexion.execute(text("SELECT courses.xid_complet(:b, :r)"),
                                 {"b": bas, "r": reference}).scalar() == attendu


def test_run_inexistant_refuse(proprietaire, course):
    # Sous un rôle, la RLS (EXISTS sur le run) refuse d'abord ; le
    # propriétaire, hors RLS, bute sur la clé étrangère.
    refuse(proprietaire, "role_api", INSERER_CHEVAL, r=999999)
    with pytest.raises(DBAPIError) as erreur:
        with proprietaire.begin() as connexion:
            connexion.execute(text(INSERER_CHEVAL), {"r": 999999})
    assert erreur.value.orig.sqlstate == "23503"


def test_scellement_retire_par_le_downgrade_et_remis_par_l_upgrade(url, proprietaire):
    config = migration.config_alembic(url)
    requete = text("SELECT count(*) FROM pg_trigger WHERE tgname = 'pronostic_scelle' AND NOT tgisinternal")
    command.downgrade(config, "0002_schemas_roles_droits")
    with proprietaire.connect() as connexion:
        assert connexion.execute(requete).scalar() == 0
    command.upgrade(config, "head")
    with proprietaire.connect() as connexion:
        assert connexion.execute(requete).scalar() == 1


# -- jamais réécrits, ni DDL, ni comptes/audit

@pytest.mark.parametrize("role", ROLES)
def test_aucun_role_ne_reecrit_pronostics_ni_instantanes(proprietaire, course, role):
    with proprietaire.connect() as connexion:
        for table in TABLES_JAMAIS_REECRITES:
            for droit in ("UPDATE", "DELETE", "TRUNCATE"):
                assert not connexion.execute(text("SELECT has_table_privilege(:r, :t, :d)"),
                                             {"r": role, "t": f"courses.{table}", "d": droit}).scalar()
    _run(proprietaire, "ml")
    refuse(proprietaire, role, "UPDATE courses.prediction_runs SET en_evaluation = false")
    refuse(proprietaire, role, "DELETE FROM courses.prediction_runs")


@pytest.mark.parametrize("role", ["role_api", "role_ingestion"])
def test_supprimer_une_course_qui_a_des_pronostics_est_refuse(proprietaire, course, role):
    """Pas de cascade : DELETE sur courses ne peut pas emporter de pronostic publié."""
    _run(proprietaire, "ml")
    with pytest.raises(DBAPIError) as erreur:
        executer(proprietaire, role, "DELETE FROM courses.courses")
    assert erreur.value.orig.sqlstate == "23503"  # foreign_key_violation
    with proprietaire.connect() as connexion:
        assert connexion.execute(text("SELECT count(*) FROM courses.prediction_runs")).scalar() == 1


@pytest.mark.parametrize("role", ROLES)
def test_aucun_role_applicatif_ne_contourne_la_rls(proprietaire, role):
    """Ni super-utilisateur, ni BYPASSRLS, ni propriétaire (même par héritage)
    d'une table de `courses`, ni membre d'un autre rôle."""
    with proprietaire.connect() as connexion:
        attributs = connexion.execute(text(
            "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolcanlogin FROM pg_roles WHERE rolname = :r"
        ), {"r": role}).one()
        proprietaire_de = connexion.execute(text(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'courses' AND pg_has_role(:r, c.relowner, 'USAGE')"
        ), {"r": role}).scalar()
        groupes = connexion.execute(text(
            "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member WHERE r.rolname = :r"
        ), {"r": role}).scalar()
    assert tuple(attributs) == (False, False, False, False, False)
    assert proprietaire_de == 0
    assert groupes == 0


# -- propriétaire soumis à la RLS forcée (révision 0005, anomalie E1)

def _instantane(engine) -> int:
    with engine.begin() as connexion:
        return connexion.execute(text(
            "INSERT INTO courses.cotes_instantanees (course_id, participation_id, num_pmu, cible_minutes, pris_le, "
            "cote_direct) SELECT course_id, id, num_pmu, 60, now(), 2.5 FROM courses.participations "
            "ORDER BY id LIMIT 1 RETURNING id")).scalar_one()


REECRITURES = (
    ("UPDATE courses.prediction_runs SET variante = 'app', en_evaluation = false", "prediction_runs"),
    ("DELETE FROM courses.prediction_runs", "prediction_runs"),
    ("UPDATE courses.prediction_chevaux SET probabilite = 0.99", "prediction_chevaux"),
    ("DELETE FROM courses.prediction_chevaux", "prediction_chevaux"),
    ("UPDATE courses.cotes_instantanees SET cote_direct = 99.0", "cotes_instantanees"),
    ("DELETE FROM courses.cotes_instantanees", "cotes_instantanees"),
)


def _contenu(engine):
    with engine.connect() as connexion:
        return {table: connexion.execute(text(f"SELECT * FROM courses.{table} ORDER BY id")).all()
                for table in TABLES_JAMAIS_REECRITES}


@pytest.mark.parametrize("sql, table", REECRITURES)
def test_le_proprietaire_ne_reecrit_ni_ne_supprime_un_pronostic_publie(proprietaire, course, sql, table):
    """E1 : sous `role_proprietaire`, UPDATE et DELETE n'atteignent aucune
    ligne (RLS forcée, aucune politique UPDATE ni DELETE)."""
    _run_et_cheval(proprietaire, "role_pronostics", "ml")
    _instantane(proprietaire)
    avant = _contenu(proprietaire)
    assert all(avant[t] for t in TABLES_JAMAIS_REECRITES)

    assert executer(proprietaire, PROPRIETAIRE, sql).rowcount == 0

    assert _contenu(proprietaire) == avant


def test_le_proprietaire_copie_insere_et_lit(proprietaire, course):
    """La copie depuis SQLite (7.2-B3) écrit sous `role_proprietaire`."""
    with proprietaire.begin() as connexion:
        connexion.execute(text(f"SET LOCAL ROLE {PROPRIETAIRE}"))
        run_id = connexion.execute(text(INSERER_RUN + " RETURNING id"), {"v": "ml"}).scalar_one()
        connexion.execute(text(INSERER_CHEVAL), {"r": run_id})
        connexion.execute(text(
            "INSERT INTO courses.cotes_instantanees (course_id, participation_id, num_pmu, cible_minutes, pris_le) "
            "SELECT course_id, id, num_pmu, 60, now() FROM courses.participations ORDER BY id LIMIT 1"))
        lus = [connexion.execute(text(f"SELECT count(*) FROM courses.{t}")).scalar() for t in TABLES_JAMAIS_REECRITES]
    assert lus == [1, 1, 1]


@pytest.mark.parametrize("role", ROLES)
def test_rls_des_instantanes_de_cotes(proprietaire, course, role):
    """Lecture pour les cinq rôles, insertion pour role_cotes seul (droit et
    politique), constatées par de vraies écritures."""
    _instantane(proprietaire)
    assert executer(proprietaire, role, "SELECT count(*) FROM courses.cotes_instantanees").scalar() == 1
    inserer = ("INSERT INTO courses.cotes_instantanees (course_id, participation_id, num_pmu, cible_minutes, pris_le) "
               "SELECT course_id, id, num_pmu, 30, now() FROM courses.participations ORDER BY id LIMIT 1")
    if role == "role_cotes":
        assert executer(proprietaire, role, inserer).rowcount == 1
    else:
        refuse(proprietaire, role, inserer)
    with proprietaire.connect() as connexion:
        politiques = {nom: (cmd, sorted(roles)) for nom, cmd, roles in connexion.execute(text(
            "SELECT policyname, cmd, roles::text[] FROM pg_policies WHERE tablename = 'cotes_instantanees' "
            "AND schemaname = 'courses'"))}
    assert politiques == {
        "lecture": ("SELECT", sorted(ROLES)),
        "insertion_role_cotes": ("INSERT", ["role_cotes"]),
        "proprietaire_lecture": ("SELECT", [PROPRIETAIRE]),
        "proprietaire_insertion": ("INSERT", [PROPRIETAIRE]),
    }


def test_tout_objet_appartient_a_role_proprietaire(proprietaire):
    """Tables, séquences, vues, fonctions et schémas : `role_proprietaire`
    (SET ROLE d'alembic/env.py) ; les droits par défaut de 0002 suivent ce
    rôle (anomalie M1)."""
    with proprietaire.connect() as connexion:
        objets = connexion.execute(text(
            "SELECT n.nspname || '.' || c.relname, pg_get_userbyid(c.relowner) FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname IN ('courses', 'comptes', 'audit') AND c.relkind IN ('r', 'p', 'S', 'v', 'm', 'f') "
            "UNION ALL SELECT n.nspname || '.' || p.proname, pg_get_userbyid(p.proowner) FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname IN ('courses', 'comptes', 'audit') "
            "UNION ALL SELECT nspname, pg_get_userbyid(nspowner) FROM pg_namespace "
            "WHERE nspname IN ('courses', 'comptes', 'audit') "
            "UNION ALL SELECT 'public.alembic_version', tableowner FROM pg_tables "
            "WHERE schemaname = 'public' AND tablename = 'alembic_version' "
            "UNION ALL SELECT 'base', pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()"
        )).all()
        droits_par_defaut = connexion.execute(text(
            "SELECT DISTINCT pg_get_userbyid(defaclrole) FROM pg_default_acl")).scalars().all()
        sequences = connexion.execute(text(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'courses' AND c.relkind = 'S'")).scalar()
        attributs = connexion.execute(text(
            "SELECT rolcanlogin, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname = :r"
        ), {"r": PROPRIETAIRE}).one()
    assert len(objets) > len(TABLES) + sequences
    assert {nom: proprietaire for nom, proprietaire in objets if proprietaire != PROPRIETAIRE} == {}
    assert droits_par_defaut == [PROPRIETAIRE]
    assert tuple(attributs) == (False, False, False, False, False)


def test_0005_refusee_si_un_objet_appartient_a_un_autre_role(url, proprietaire):
    config = migration.config_alembic(url)
    command.downgrade(config, "0004_instants_timestamptz")
    with proprietaire.begin() as connexion:
        connexion.execute(text("ALTER TABLE courses.chevaux OWNER TO role_backoffice"))
    with pytest.raises(DBAPIError, match="courses.chevaux \\(role_backoffice\\)") as erreur:
        command.upgrade(config, "head")
    assert "REASSIGN OWNED BY" in str(erreur.value)
    assert migration.revision_base(proprietaire) == "0004_instants_timestamptz"


@pytest.mark.parametrize("objet", ["schéma comptes", "public.alembic_version"])
def test_0005_refusee_si_un_schema_ou_la_table_de_version_appartient_a_un_autre_role(url, proprietaire, objet):
    config = migration.config_alembic(url)
    command.downgrade(config, "0004_instants_timestamptz")
    cible = "SCHEMA comptes" if objet.startswith("schéma") else "TABLE public.alembic_version"
    with proprietaire.begin() as connexion:
        connexion.execute(text(f"ALTER {cible} OWNER TO role_backoffice"))
        if cible.startswith("TABLE"):
            # Sinon Alembic, sous role_proprietaire, ne lirait même pas la révision.
            connexion.execute(text("GRANT ALL ON public.alembic_version TO role_proprietaire"))
    with pytest.raises(DBAPIError, match=f"{objet} \\(role_backoffice\\)"):
        command.upgrade(config, "head")


def test_0005_refusee_si_des_droits_par_defaut_viennent_d_un_autre_role(url, proprietaire):
    """Base migrée sous 7.2-A par un autre utilisateur : ses ALTER DEFAULT
    PRIVILEGES ne valent pas pour les tables de role_proprietaire."""
    config = migration.config_alembic(url)
    command.downgrade(config, "0004_instants_timestamptz")
    with proprietaire.begin() as connexion:
        connexion.execute(text(
            "ALTER DEFAULT PRIVILEGES FOR ROLE role_backoffice IN SCHEMA courses GRANT SELECT ON TABLES TO role_api"))
    with pytest.raises(DBAPIError, match="Droits par défaut d'un autre rôle : role_backoffice sur courses"):
        command.upgrade(config, "head")
    assert migration.revision_base(proprietaire) == "0004_instants_timestamptz"


def test_0005_downgrade_retire_la_rls_forcee(url, proprietaire, course):
    config = migration.config_alembic(url)
    command.downgrade(config, "0004_instants_timestamptz")
    with proprietaire.connect() as connexion:
        assert connexion.execute(text(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'courses' AND (c.relforcerowsecurity OR c.relname = 'cotes_instantanees' "
            "AND c.relrowsecurity)")).scalar() == 0
        assert connexion.execute(text(
            "SELECT count(*) FROM pg_policies WHERE policyname LIKE 'proprietaire%' "
            "OR tablename = 'cotes_instantanees'")).scalar() == 0
    command.upgrade(config, "head")
    assert migration.revision_a_jour(proprietaire)


def _longueurs_incident(engine) -> dict:
    with engine.connect() as connexion:
        return dict(connexion.execute(text(
            "SELECT table_name, character_maximum_length FROM information_schema.columns "
            "WHERE table_schema = 'courses' AND column_name = 'incident' "
            "AND table_name IN ('participations', 'performances_historiques')")).all())


def test_0006_downgrade_puis_upgrade_sur_tables_sans_code_long(url, proprietaire, course):
    config = migration.config_alembic(url)
    assert _longueurs_incident(proprietaire) == {"participations": 64, "performances_historiques": 64}
    command.downgrade(config, "0005_proprietaire_force_rls")
    assert _longueurs_incident(proprietaire) == {"participations": 16, "performances_historiques": 16}
    command.upgrade(config, "head")
    assert _longueurs_incident(proprietaire) == {"participations": 64, "performances_historiques": 64}


def test_0006_downgrade_refuse_si_un_code_depasse_16_caracteres(url, proprietaire, course):
    code = "DISQUALIFIE_POUR_ALLURE_IRREGULIERE"
    with proprietaire.begin() as connexion:
        connexion.execute(text("UPDATE courses.participations SET incident = :c WHERE num_pmu = 1"), {"c": code})
    with pytest.raises(RuntimeError, match=r"courses\.participations \(1 ligne\(s\)\)") as erreur:
        command.downgrade(migration.config_alembic(url), "0005_proprietaire_force_rls")
    assert code not in str(erreur.value)
    assert "performances_historiques" not in str(erreur.value)
    assert _longueurs_incident(proprietaire) == {"participations": 64, "performances_historiques": 64}
    assert migration.revision_a_jour(proprietaire)


def test_0006_ingestion_ecrit_le_code_pmu_le_plus_long(url, course):
    """Chemin d'écriture réel de l'ingestion (sous role_ingestion) : le code
    de 35 caractères vu en production passe par save_partants,
    update_resultats et save_historique."""
    code = "DISQUALIFIE_POUR_ALLURE_IRREGULIERE"
    repository = repository_en_role(url, "role_ingestion")
    try:
        partants = [_partant(1, "ALPHA"), _partant(2, "BETA")]
        partants[0].incident = code
        repository.save_partants(course, partants)
        with repository.engine.connect() as connexion:
            assert connexion.execute(text(
                "SELECT incident FROM participations WHERE course_id = :c AND num_pmu = 1"), {"c": course}).scalar() == code
        arrivee = [_partant(1, "ALPHA"), _partant(2, "BETA")]
        arrivee[1].incident, arrivee[0].ordre_arrivee = code, 1
        repository.update_resultats(course, arrivee, arrivee_definitive=True)
        repository.save_historique(course, {1: [PerformancePassee(
            date=date(2026, 11, 1), hippodrome="CHANTILLY", discipline="plat", allocation=None, distance=1600.0,
            nb_participants=10, rang=None, incident=code)]})
        with repository.engine.connect() as connexion:
            assert connexion.execute(text(
                "SELECT num_pmu, incident FROM participations WHERE course_id = :c ORDER BY num_pmu"),
                {"c": course}).all() == [(1, None), (2, code)]
            assert connexion.execute(text("SELECT incident FROM performances_historiques")).scalars().all() == [code]
    finally:
        repository.engine.dispose()


# -- utilisateur de migration et rôles préexistants

def _base_vide() -> str:
    """Base PostgreSQL vide (sans révision), supprimée à la fin du test."""
    nom = f"{conftest.PREFIXE_BASES}vide_{next(conftest._compteur)}"
    conftest.provisionner_roles()
    conftest.creer_base_vide_postgres(nom)
    conftest._bases_postgres.append(nom)
    return nom


def test_migration_par_un_proprietaire_sans_superuser_ni_createrole():
    """Les rôles existent déjà (provisionnés une fois) : l'utilisateur de
    migration, ni super-utilisateur ni CREATEROLE, membre de
    `role_proprietaire` sans en hériter, migre jusqu'à head ; les tables
    appartiennent à `role_proprietaire`, pas à lui."""
    import secrets
    from sqlalchemy.engine import make_url

    nom = _base_vide()
    utilisateur = f"{conftest.PREFIXE_BASES}migration"
    mot_de_passe = secrets.token_hex(16)  # jetable, jamais affiché
    admin = conftest._moteur_admin()
    with admin.connect() as connexion:
        connexion.execute(text(f"DROP ROLE IF EXISTS {utilisateur}"))
        connexion.execute(text(
            f"CREATE ROLE {utilisateur} LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOBYPASSRLS PASSWORD '{mot_de_passe}'"))
        connexion.execute(text(f"GRANT {PROPRIETAIRE} TO {utilisateur} WITH INHERIT FALSE, SET TRUE"))
    url = make_url(conftest.URL_POSTGRES_TEST).set(
        database=nom, username=utilisateur, password=mot_de_passe).render_as_string(hide_password=False)
    try:
        command.upgrade(migration.config_alembic(url), "head")
        engine = creer_moteur(url)
        with engine.connect() as connexion:
            proprietaires = connexion.execute(text(
                "SELECT DISTINCT pg_get_userbyid(c.relowner) FROM pg_class c JOIN pg_namespace n "
                "ON n.oid = c.relnamespace WHERE n.nspname = 'courses' AND c.relkind = 'r'")).scalars().all()
            # Sans SET ROLE, il n'hérite de rien : pas même la révision.
            with pytest.raises(DBAPIError):
                connexion.execute(text("SELECT version_num FROM public.alembic_version"))
        engine.dispose()
        assert proprietaires == [PROPRIETAIRE]
        admin_base = creer_moteur(conftest.url_base_postgres(nom))
        assert migration.revision_a_jour(admin_base)
        admin_base.dispose()
    finally:
        conftest.supprimer_base_postgres(nom)
        conftest._bases_postgres.remove(nom)
        with admin.connect() as connexion:
            connexion.execute(text(f"DROP ROLE IF EXISTS {utilisateur}"))


def test_role_preexistant_membre_d_un_autre_role_arrete_la_migration():
    nom = _base_vide()
    admin = conftest._moteur_admin()
    with admin.connect() as connexion:
        connexion.execute(text("GRANT pg_read_all_data TO role_backoffice"))
    try:
        with pytest.raises(DBAPIError) as erreur:
            command.upgrade(migration.config_alembic(conftest.url_base_postgres(nom)), "head")
        assert "role_backoffice membre de pg_read_all_data" in str(erreur.value)
    finally:
        with admin.connect() as connexion:
            connexion.execute(text("REVOKE pg_read_all_data FROM role_backoffice"))


@pytest.mark.parametrize("role", ROLES)
def test_aucun_role_ne_fait_de_ddl(proprietaire, role):
    refuse(proprietaire, role, "CREATE TABLE courses.x (id integer)")
    refuse(proprietaire, role, "ALTER TABLE courses.courses ADD COLUMN x integer")
    refuse(proprietaire, role, "DROP TABLE courses.cotes_instantanees")


@pytest.mark.parametrize("role", ROLES)
def test_aucun_acces_a_comptes_ni_audit(proprietaire, role):
    with proprietaire.connect() as connexion:
        for schema in ("comptes", "audit"):
            for droit in ("USAGE", "CREATE"):
                assert not connexion.execute(text("SELECT has_schema_privilege(:r, :s, :d)"),
                                             {"r": role, "s": schema, "d": droit}).scalar()
    for schema in ("comptes", "audit"):
        assert "permission denied" in refuse(proprietaire, role, f"CREATE TABLE {schema}.x (id integer)")


# -- démarrage de l'api

def _urls_demarrage(monkeypatch, url: str) -> None:
    """Migration par le super-utilisateur ; api sur la même base sous un
    autre nom d'utilisateur (exigé par demarrer_api). La garde des comptes
    est désactivée (échappement de test) : l'URL de l'api n'est jamais
    ouverte ici, les vrais comptes sont dans test_postgresql_comptes.py."""
    monkeypatch.setenv("DATABASE_URL_MIGRATION", url)
    monkeypatch.setenv("DATABASE_URL", make_url(url).set(username="api_user", password="jamais-ouverte")
                       .render_as_string(hide_password=False))


def test_demarrage_sur_postgresql_en_retard_refuse_sans_sauvegarde(url, monkeypatch, caplog, roles_avec_membres):
    from test_migration import Lanceur, demarrer_api

    command.downgrade(migration.config_alembic(url), migration.REVISION_BASELINE)
    _urls_demarrage(monkeypatch, url)
    lanceur = Lanceur()

    assert demarrer_api.main([], lancer=lanceur) == 1

    assert lanceur.appels == 0
    assert "7.2-B" in caplog.text
    engine = creer_moteur(url)
    assert migration.revision_base(engine) == migration.REVISION_BASELINE
    engine.dispose()


def test_demarrage_sur_postgresql_a_jour_ne_fait_rien(url, monkeypatch):
    from test_migration import Lanceur, demarrer_api

    _urls_demarrage(monkeypatch, url)
    lanceur = Lanceur()

    assert demarrer_api.main([], lancer=lanceur) == 0
    assert lanceur.appels == 1


def test_demarrage_sur_base_d_avant_alembic_hors_sqlite_refuse_avant_sauvegarde(url, proprietaire, monkeypatch,
                                                                                 caplog):
    from test_migration import Lanceur, demarrer_api

    with proprietaire.begin() as connexion:
        connexion.execute(text("DROP TABLE public.alembic_version"))
    _urls_demarrage(monkeypatch, url)
    sauvegardes = []
    monkeypatch.setattr(demarrer_api.migration, "sauvegarder", lambda *a: sauvegardes.append(a))
    lanceur = Lanceur()

    assert demarrer_api.main([], lancer=lanceur) == 1

    assert lanceur.appels == 0 and sauvegardes == []
    assert "Base d'avant Alembic hors SQLite" in caplog.text
