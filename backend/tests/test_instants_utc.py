"""Story 7.2-C : instants UTC conscients, `timestamptz` sur PostgreSQL.

Une ligne de la matrice I/O de la spec par test (voir
_bmad-output/implementation-artifacts/spec-7-2c-timestamptz.md). Les tests
de type tournent sur le dialecte de la suite (SQLite, ou PostgreSQL avec
TEST_POSTGRES_URL) ; ceux du stockage brut et de la révision 0004 visent un
dialecte précis et sont ignorés sur l'autre, avec la raison."""

import inspect
import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import StatementError
from sqlalchemy.orm import Session

import conftest
from conftest import creer_base_sqlite_migree, repository_migre, utc
from app.data import migration
from app.api import routes_pronostics
from app.data.base_donnees import SEARCH_PATH_POSTGRESQL, InstantUTC, creer_moteur, en_utc, maintenant_utc, moteur_migration
from app.jobs import cotes_instantanees, pronostics_ml
from app.data.models import Base, CoteInstantanee, Course, PredictionRun
from app.data.repository import Repository

PARIS_HIVER = timezone(timedelta(hours=1))
QUATORZE_H_CINQ = utc(2026, 11, 23, 14, 5)
# (table, colonne) des huit instants.
INSTANTS = (
    ("courses", "heure_depart"),
    ("participations", "cote_reference_le"),
    ("participations", "cote_direct_le"),
    ("prediction_runs", "cree_le"),
    ("prediction_runs", "donnees_le"),
    ("cotes_instantanees", "pris_le"),
    ("cotes_instantanees", "cote_direct_le"),
    ("cotes_instantanees", "cote_reference_le"),
)
# Colonne d'instant créée après 0004, directement en InstantUTC (révision
# 0007, quarantaine de l'historique) : hors des tests de conversion de 0004.
INSTANTS_CREES_APRES_0004 = (("performances_historiques_quarantaine", "ecartee_le"),)
sans_postgres = pytest.mark.skipif(not conftest.postgres_actif(), reason=conftest.RAISON_SANS_POSTGRES)


def _est_utc(valeur: datetime) -> bool:
    return valeur.tzinfo is not None and valeur.utcoffset() == timedelta(0)


def _ajouter_course(repo: Repository, heure_depart, numero: int = 1) -> int:
    with Session(repo.engine) as session:
        course = Course(date=date(2026, 11, 23), numero_reunion=1, numero_course=numero, hippodrome="DEAUVILLE",
                        discipline="plat", heure_depart=heure_depart)
        session.add(course)
        session.commit()
        return course.id


def _heure_depart(repo: Repository, course_id: int):
    with Session(repo.engine) as session:
        return session.get(Course, course_id).heure_depart


# -- le type, sur le dialecte de la suite

def test_les_colonnes_d_instant_sont_instant_utc():
    colonnes = {(t.name, c.name) for t in Base.metadata.sorted_tables for c in t.columns
                if isinstance(c.type, InstantUTC)}
    assert colonnes == set(INSTANTS) | set(INSTANTS_CREES_APRES_0004)


def test_ecriture_consciente_hors_utc_relue_en_utc(tmp_path):
    repo = repository_migre(tmp_path / "base.db")
    cid = _ajouter_course(repo, datetime(2026, 11, 23, 15, 5, tzinfo=PARIS_HIVER))

    relue = _heure_depart(repo, cid)

    assert relue == QUATORZE_H_CINQ and _est_utc(relue)
    assert (relue.hour, relue.minute) == (14, 5)


def test_ecriture_naive_prise_pour_de_l_utc(tmp_path):
    repo = repository_migre(tmp_path / "base.db")
    cid = _ajouter_course(repo, datetime(2026, 11, 23, 14, 5))

    relue = _heure_depart(repo, cid)

    assert relue == QUATORZE_H_CINQ and _est_utc(relue)


def test_instants_relus_par_le_repository_toujours_utc(tmp_path):
    repo = repository_migre(tmp_path / "base.db")
    cid = _ajouter_course(repo, datetime(2026, 11, 23, 14, 5))
    repo.save_prediction_run(cid, [], "live", datetime(2026, 11, 23, 9, 0), [])
    with Session(repo.engine) as session:
        course = session.get(Course, cid)
        run = session.query(PredictionRun).filter(PredictionRun.course_id == cid).one()
        assert _est_utc(course.heure_depart) and _est_utc(run.cree_le)
    for course in repo.list_courses_for_date(date(2026, 11, 23)):
        assert _est_utc(course.heure_depart)


def test_comparaison_sql_entre_instants_inchangee(tmp_path):
    """`cree_le <= heure_depart` (tableau de bord, évaluation), écrits naïf
    ou conscient : même résultat qu'avant."""
    repo = repository_migre(tmp_path / "base.db")
    cid = _ajouter_course(repo, datetime(2026, 11, 23, 15, 5, tzinfo=PARIS_HIVER))  # 14 h 05 UTC
    repo.save_prediction_run(cid, [], "live", datetime(2026, 11, 23, 14, 4), [])  # naïf, avant
    repo.save_prediction_run(cid, [], "live", utc(2026, 11, 23, 14, 6), [])  # conscient, après
    with Session(repo.engine) as session:
        avant = session.query(PredictionRun).join(Course, Course.id == PredictionRun.course_id).filter(
            PredictionRun.cree_le <= Course.heure_depart).all()
        filtre = session.query(PredictionRun).filter(
            PredictionRun.cree_le < datetime(2026, 11, 23, 15, 5, tzinfo=PARIS_HIVER)).all()
    assert [r.cree_le for r in avant] == [utc(2026, 11, 23, 14, 4)]
    assert [r.cree_le for r in filtre] == [utc(2026, 11, 23, 14, 4)]


def test_gel_horloge_de_production_face_a_l_heure_de_depart_relue(tmp_path):
    """Comparaison de gel (route POST /pronostics, jobs) : l'horloge de
    production face à des heures de départ relues en base, écrites naïves ou
    conscientes, sans TypeError et dans le bon sens."""
    repo = repository_migre(tmp_path / "base.db")
    maintenant = maintenant_utc()
    passee = _ajouter_course(repo, (maintenant - timedelta(hours=1)).replace(tzinfo=None), numero=1)  # naïve
    a_venir = _ajouter_course(repo, (maintenant + timedelta(hours=1)).astimezone(PARIS_HIVER), numero=2)

    depart_passe, depart_a_venir = _heure_depart(repo, passee), _heure_depart(repo, a_venir)

    assert maintenant_utc() > depart_passe
    assert not maintenant_utc() > depart_a_venir
    assert maintenant_utc() < depart_a_venir - timedelta(minutes=30)


@pytest.mark.parametrize("horloge", [
    routes_pronostics.maintenant,
    inspect.signature(cotes_instantanees.boucle).parameters["horloge"].default,
    inspect.signature(pronostics_ml.boucle).parameters["horloge"].default,
], ids=["routes_pronostics.maintenant", "cotes_instantanees.boucle", "pronostics_ml.boucle"])
def test_horloges_par_defaut_utc_conscientes(horloge):
    """Les tests injectent tous une horloge : sans ce test, revenir à
    `datetime.now` (naïf) passerait au vert et casserait la production."""
    instant = horloge()
    assert _est_utc(instant)
    assert abs(instant - datetime.now(timezone.utc)) < timedelta(minutes=1)


def test_chaine_iso_avec_decalage_stockee_en_utc(tmp_path):
    chemin = tmp_path / "base.db"
    repo = Repository(database_url=creer_base_sqlite_migree(chemin))
    cid = _ajouter_course(repo, "2026-11-23T15:05:00+01:00")

    assert _heure_depart(repo, cid) == QUATORZE_H_CINQ
    repo.engine.dispose()
    assert _texte_sqlite(chemin, "SELECT heure_depart FROM courses") == [("2026-11-23 14:05:00.000000",)]


def test_chaine_iso_avec_decalage_sur_le_dialecte_de_la_suite(tmp_path):
    repo = repository_migre(tmp_path / "base.db")
    cid = _ajouter_course(repo, "2026-11-23T15:05:00+01:00")

    relue = _heure_depart(repo, cid)

    assert relue == QUATORZE_H_CINQ and _est_utc(relue)


def test_date_seule_refusee(tmp_path):
    """Une `date` n'est pas un instant : refusée, rien d'écrit."""
    repo = repository_migre(tmp_path / "base.db")
    with pytest.raises(StatementError) as erreur:
        _ajouter_course(repo, date(2026, 11, 23))
    assert isinstance(erreur.value.orig, TypeError)
    with repo.engine.connect() as connexion:
        assert connexion.execute(text("SELECT COUNT(*) FROM courses")).scalar() == 0
    with pytest.raises(TypeError):
        InstantUTC().process_bind_param(1700000000, repo.engine.dialect)


def test_creer_moteur_fusionne_connect_args_sqlite(tmp_path):
    engine = creer_moteur(f"sqlite:///{tmp_path / 'base.db'}", connect_args={"timeout": 5})
    try:
        with engine.connect() as connexion:
            assert connexion.execute(text("SELECT 1")).scalar() == 1
    finally:
        engine.dispose()


@sans_postgres
def test_creer_moteur_complete_les_options_postgresql():
    url = conftest.creer_base_postgres()
    engine = creer_moteur(url, connect_args={"options": "-c statement_timeout=12345", "connect_timeout": 5})
    try:
        with engine.connect() as connexion:
            assert connexion.execute(text("SHOW statement_timeout")).scalar() == "12345ms"
            assert connexion.execute(text("SHOW timezone")).scalar() == "UTC"
            assert connexion.execute(text("SHOW search_path")).scalar() == SEARCH_PATH_POSTGRESQL
    finally:
        engine.dispose()


def test_en_utc():
    assert en_utc(None) is None
    assert en_utc(datetime(2026, 11, 23, 14, 5)) == QUATORZE_H_CINQ
    assert _est_utc(en_utc(datetime(2026, 11, 23, 15, 5, tzinfo=PARIS_HIVER)))


# -- SQLite : stockage texte inchangé

def _texte_sqlite(chemin, requete: str):
    connexion = sqlite3.connect(str(chemin))
    try:
        return connexion.execute(requete).fetchall()
    finally:
        connexion.close()


def test_sqlite_texte_utc_naif_identique_a_l_existant(tmp_path):
    chemin = tmp_path / "base.db"
    repo = Repository(database_url=creer_base_sqlite_migree(chemin))
    _ajouter_course(repo, datetime(2026, 11, 23, 15, 5, tzinfo=PARIS_HIVER), numero=1)
    _ajouter_course(repo, datetime(2026, 11, 23, 14, 5), numero=2)
    repo.engine.dispose()

    textes = _texte_sqlite(chemin, "SELECT heure_depart FROM courses ORDER BY numero_course")

    # Même texte que DateTime naïf avant la story 7.2-C, sans décalage.
    assert textes == [("2026-11-23 14:05:00.000000",), ("2026-11-23 14:05:00.000000",)]


def test_sqlite_ligne_ancienne_relue_en_utc(tmp_path):
    chemin = tmp_path / "base.db"
    url = creer_base_sqlite_migree(chemin)
    connexion = sqlite3.connect(str(chemin))
    with connexion:
        connexion.execute(
            "INSERT INTO courses (id, date, numero_reunion, numero_course, hippodrome, discipline, finalisee, source, "
            "heure_depart) VALUES (1, '2026-11-23', 1, 1, 'DEAUVILLE', 'plat', 0, 'pmu', '2026-11-23 14:05:00')"
        )
        connexion.execute(
            "INSERT INTO prediction_runs (course_id, cree_le, variante, degradee, manques) "
            "VALUES (1, '2026-11-23 09:00:00', 'live', 0, '[]')"
        )
    connexion.close()
    repo = Repository(database_url=url)

    relue = _heure_depart(repo, 1)

    assert relue == QUATORZE_H_CINQ and _est_utc(relue)
    with Session(repo.engine) as session:
        assert session.query(PredictionRun).one().cree_le == utc(2026, 11, 23, 9, 0)
    repo.engine.dispose()
    # Lire ne réécrit rien.
    assert _texte_sqlite(chemin, "SELECT heure_depart FROM courses") == [("2026-11-23 14:05:00",)]


# -- PostgreSQL : timestamptz

@sans_postgres
def test_postgresql_colonnes_timestamptz_et_session_en_utc(tmp_path):
    repo = repository_migre(tmp_path / "ignoree.db")
    cid = _ajouter_course(repo, datetime(2026, 11, 23, 15, 5, tzinfo=PARIS_HIVER))
    with repo.engine.connect() as connexion:
        types = {
            (t, c): connexion.execute(text(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_schema = 'courses' AND table_name = :t AND column_name = :c"
            ), {"t": t, "c": c}).scalar()
            for t, c in INSTANTS + INSTANTS_CREES_APRES_0004
        }
        assert connexion.execute(text("SHOW timezone")).scalar() == "UTC"
        brut = connexion.execute(text("SELECT heure_depart::text FROM courses WHERE id = :i"), {"i": cid}).scalar()
    assert set(types.values()) == {"timestamp with time zone"}
    assert brut == "2026-11-23 14:05:00+00"


def _peupler_instants_naifs(engine) -> None:
    """Lignes écrites avant 0004 : `timestamp` sans fuseau, en UTC."""
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO courses.courses (id, date, numero_reunion, numero_course, hippodrome, discipline, finalisee, "
            "source, heure_depart) VALUES (1, '2026-11-23', 1, 1, 'DEAUVILLE', 'plat', false, 'pmu', "
            "'2026-11-23 14:05:00'), (2, '2026-11-23', 1, 2, 'DEAUVILLE', 'plat', false, 'pmu', NULL)"
        ))
        conn.execute(text("INSERT INTO courses.chevaux (id, nom_normalise) VALUES (1, 'ALPHA')"))
        conn.execute(text(
            "INSERT INTO courses.participations (id, course_id, cheval_id, num_pmu, inedit, cote_reference_le, "
            "cote_direct_le) VALUES (1, 1, 1, 1, false, '2026-11-23 13:30:00', '2026-11-23 13:40:00')"
        ))
        conn.execute(text(
            "INSERT INTO courses.prediction_runs (id, course_id, cree_le, variante, degradee, manques, donnees_le) "
            "VALUES (1, 1, '2026-11-23 07:00:00', 'live', false, '[]', '2026-11-23 00:00:00')"
        ))
        conn.execute(text(
            "INSERT INTO courses.cotes_instantanees (course_id, participation_id, num_pmu, cible_minutes, pris_le, "
            "cote_direct_le, cote_reference_le) VALUES (1, 1, 1, 60, '2026-11-23 13:05:00', "
            "'2026-11-23 13:04:00', '2026-11-23 12:30:00')"
        ))


def _valeurs_texte(engine):
    with engine.connect() as conn:
        return {
            (t, c): conn.execute(text(f"SELECT {c}::text FROM courses.{t} ORDER BY id")).scalars().all()
            for t, c in INSTANTS
        }


def _types(engine):
    with engine.connect() as conn:
        return {
            (t, c): conn.execute(text(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_schema = 'courses' AND table_name = :t AND column_name = :c"
            ), {"t": t, "c": c}).scalar()
            for t, c in INSTANTS
        }


@sans_postgres
def test_postgresql_upgrade_0004_lignes_existantes_lues_en_utc():
    url = conftest.creer_base_postgres()
    config = migration.config_alembic(url)
    command.downgrade(config, "0003_pronostics_scelles")
    engine = moteur_migration(url)
    assert set(_types(engine).values()) == {"timestamp without time zone"}
    _peupler_instants_naifs(engine)
    lignes_avant = migration.compter_lignes(engine)
    engine.dispose()

    command.upgrade(config, "head")

    engine = moteur_migration(url)
    try:
        assert set(_types(engine).values()) == {"timestamp with time zone"}
        # Seule s'ajoute la table vide de la révision 0007 (quarantaine).
        assert migration.compter_lignes(engine) == {**lignes_avant, "courses.performances_historiques_quarantaine": 0}
        valeurs = _valeurs_texte(engine)
        assert valeurs == {
            ("courses", "heure_depart"): ["2026-11-23 14:05:00+00", None],
            ("participations", "cote_reference_le"): ["2026-11-23 13:30:00+00"],
            ("participations", "cote_direct_le"): ["2026-11-23 13:40:00+00"],
            ("prediction_runs", "cree_le"): ["2026-11-23 07:00:00+00"],
            ("prediction_runs", "donnees_le"): ["2026-11-23 00:00:00+00"],
            ("cotes_instantanees", "pris_le"): ["2026-11-23 13:05:00+00"],
            ("cotes_instantanees", "cote_direct_le"): ["2026-11-23 13:04:00+00"],
            ("cotes_instantanees", "cote_reference_le"): ["2026-11-23 12:30:00+00"],
        }
        # Même instant sous un autre fuseau de session : la valeur est un instant.
        with engine.connect() as conn:
            conn.execute(text("SET timezone = 'Europe/Paris'"))
            assert conn.execute(text("SELECT heure_depart::text FROM courses.courses WHERE id = 1")).scalar() \
                == "2026-11-23 15:05:00+01"
    finally:
        engine.dispose()
    repo = Repository(database_url=url)
    assert _heure_depart(repo, 1) == QUATORZE_H_CINQ and _est_utc(_heure_depart(repo, 1))
    with Session(repo.engine) as session:
        assert session.query(CoteInstantanee).one().pris_le == utc(2026, 11, 23, 13, 5)
    repo.engine.dispose()


@sans_postgres
def test_postgresql_downgrade_0004_rend_les_heures_utc_naives():
    url = conftest.creer_base_postgres()
    config = migration.config_alembic(url)
    command.downgrade(config, "0003_pronostics_scelles")
    engine = moteur_migration(url)
    _peupler_instants_naifs(engine)
    avant = _valeurs_texte(engine)
    lignes_avant = migration.compter_lignes(engine)
    engine.dispose()

    command.upgrade(config, "head")
    command.downgrade(config, "0003_pronostics_scelles")

    engine = moteur_migration(url)
    try:
        assert set(_types(engine).values()) == {"timestamp without time zone"}
        assert _valeurs_texte(engine) == avant
        assert migration.compter_lignes(engine) == lignes_avant
    finally:
        engine.dispose()
    command.upgrade(config, "head")
