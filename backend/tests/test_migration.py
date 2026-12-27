"""Story 7.1 : migrations Alembic, démarrage de l'api, garde des services.

Voir _bmad-output/implementation-artifacts/spec-7-1-alembic.md (matrice des
cas). Chaque test travaille sur sa propre base SQLite temporaire."""

import ast
import importlib.util
import json
import os
import sqlite3
import shutil
import sys
import time
from datetime import date, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

import conftest
# Toujours SQLite ici (fichiers, sauvegardes .bak) : la contrepartie
# PostgreSQL est dans test_postgresql_droits.py.
from conftest import creer_base_sqlite_migree as creer_base_migree, repository_sqlite_migre as repository_migre
from app.data import migration
from app.data.base_donnees import metadonnees_cibles, moteur_migration, options_autogenerate
from app.data.models import Base
from app.data.repository import Repository

BACKEND = Path(__file__).resolve().parents[1]
# Head du code, lu avant qu'une révision de test (revision_suivante) ne s'y ajoute.
HEAD_DU_CODE = migration.revision_head()


def _charger_demarrer_api():
    spec = importlib.util.spec_from_file_location("demarrer_api", BACKEND / "scripts" / "demarrer_api.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


demarrer_api = _charger_demarrer_api()


class Lanceur:
    def __init__(self):
        self.appels = 0

    def __call__(self):
        self.appels += 1


def _url(chemin: Path) -> str:
    return f"sqlite:///{chemin}"


def _demarrer(monkeypatch, chemin: Path):
    monkeypatch.setenv("DATABASE_URL", _url(chemin))
    lanceur = Lanceur()
    code = demarrer_api.main([], lancer=lanceur)
    return code, lanceur.appels


def _revision(chemin: Path):
    engine = create_engine(_url(chemin))
    try:
        return migration.revision_base(engine)
    finally:
        engine.dispose()


def _compter(chemin: Path):
    engine = create_engine(_url(chemin))
    try:
        return migration.compter_lignes(engine)
    finally:
        engine.dispose()


def _bak(chemin: Path):
    return sorted(p.name for p in chemin.parent.glob(f"{chemin.name}.avant-*.bak"))


def _peupler(engine) -> None:
    """Quelques lignes dans chaque table (SQL brut : indépendant des modèles)."""
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO courses (id, date, numero_reunion, numero_course, hippodrome, discipline, finalisee, source, "
            "heure_depart) VALUES (1, '2026-11-14', 1, 1, 'DEAUVILLE', 'plat', 0, 'pmu', '2026-11-14 15:00:00'), "
            "(2, '2026-11-14', 1, 2, 'DEAUVILLE', 'plat', 0, 'pmu', NULL)"
        ))
        conn.execute(text("INSERT INTO chevaux (id, nom_normalise) VALUES (1, 'ALPHA'), (2, 'BETA')"))
        conn.execute(text(
            "INSERT INTO participations (id, course_id, cheval_id, num_pmu, inedit) VALUES (1, 1, 1, 1, 0), (2, 1, 2, 2, 0)"
        ))
        conn.execute(text(
            "INSERT INTO performances_historiques (cheval_id, participation_id, date_course, hippodrome, source) "
            "VALUES (1, 1, '2026-10-01', 'CHANTILLY', 'pmu'), (2, 2, NULL, NULL, 'pmu'), (2, 2, NULL, NULL, 'pmu')"
        ))
        conn.execute(text(
            "INSERT INTO prediction_runs (id, course_id, cree_le, variante, degradee, manques) "
            "VALUES (1, 1, '2026-11-14 07:00:00', 'live', 0, '[]')"
        ))
        conn.execute(text(
            "INSERT INTO prediction_chevaux (run_id, num_pmu, probabilite) VALUES (1, 1, 0.6), (1, 2, 0.4)"
        ))
        conn.execute(text(
            "INSERT INTO cotes_instantanees (course_id, participation_id, num_pmu, cible_minutes, pris_le) "
            "VALUES (1, 1, 1, 60, '2026-11-14 12:00:00')"
        ))


def _base_ancien_format(chemin: Path) -> None:
    """Base de production d'avant Alembic : tables créées par l'ancien
    Repository(), colonnes ajoutées depuis absentes, pas d'alembic_version."""
    repository = Repository(_url(chemin), creer_schema=True)
    with repository.engine.begin() as conn:
        conn.execute(text("ALTER TABLE participations DROP COLUMN cote_reference_le"))
        conn.execute(text("ALTER TABLE participations DROP COLUMN cote_direct_le"))
        conn.execute(text("DROP INDEX uq_prediction_runs_ml_version"))
        conn.execute(text("DROP INDEX ix_prediction_runs_installation_id"))
        conn.execute(text("ALTER TABLE prediction_runs DROP COLUMN installation_id"))
        conn.execute(text("ALTER TABLE prediction_chevaux DROP COLUMN probabilite_fondamentale"))
    _peupler(repository.engine)
    repository.engine.dispose()


# -- Repository ne touche plus au schéma -------------------------------------

def test_repository_ne_cree_pas_le_schema(tmp_path):
    repository = Repository(_url(tmp_path / "neuve.db"))
    assert inspect(repository.engine).get_table_names() == []
    assert not repository.revision_a_jour()
    repository.engine.dispose()


def test_creer_schema_reserve_a_sqlite():
    # creer_moteur ne se connecte pas : aucun serveur PostgreSQL requis.
    with pytest.raises(ValueError, match="réservé à SQLite"):
        Repository("postgresql+psycopg://u@localhost:1/base", creer_schema=True)


def test_insert_dialecte_refuse_un_autre_dialecte():
    from types import SimpleNamespace

    from app.data.base_donnees import insert_dialecte
    from app.data.models import Course

    with pytest.raises(NotImplementedError, match="mysql"):
        insert_dialecte(SimpleNamespace(dialect=SimpleNamespace(name="mysql")), Course)


def test_repository_d_une_base_migree_est_a_jour(tmp_path):
    repository = repository_migre(tmp_path / "migree.db")
    assert repository.revision_a_jour()
    repository.engine.dispose()


# -- Démarrage de l'api (matrice, lignes 1 à 6) ------------------------------

def test_base_vide_migree_sans_sauvegarde(monkeypatch, tmp_path):
    chemin = tmp_path / "hippique.db"

    assert _demarrer(monkeypatch, chemin) == (0, 1)

    assert _revision(chemin) == migration.revision_head()
    assert _bak(chemin) == []


def test_base_ancien_format_sauvegardee_migree_puis_rien_au_second_demarrage(monkeypatch, tmp_path):
    chemin = tmp_path / "hippique.db"
    _base_ancien_format(chemin)
    avant = _compter(chemin)

    assert _demarrer(monkeypatch, chemin) == (0, 1)

    head = migration.revision_head()
    assert _revision(chemin) == head
    assert _bak(chemin) == [f"hippique.db.avant-{head}.bak"]
    assert _compter(chemin) == avant
    # La sauvegarde est la base d'avant, intacte et non estampillée.
    assert _revision(tmp_path / f"hippique.db.avant-{head}.bak") is None
    assert _compter(tmp_path / f"hippique.db.avant-{head}.bak") == avant
    engine = create_engine(_url(chemin))
    colonnes = {c["name"] for c in inspect(engine).get_columns("participations")}
    index = {i["name"] for i in inspect(engine).get_indexes("prediction_runs")}
    engine.dispose()
    assert {"cote_reference_le", "cote_direct_le"} <= colonnes
    assert {"uq_prediction_runs_ml_version", "ix_prediction_runs_installation_id"} <= index
    mtime = (tmp_path / f"hippique.db.avant-{head}.bak").stat().st_mtime

    # Second démarrage : rien à faire, aucune nouvelle sauvegarde.
    assert _demarrer(monkeypatch, chemin) == (0, 1)
    assert _bak(chemin) == [f"hippique.db.avant-{head}.bak"]
    assert (tmp_path / f"hippique.db.avant-{head}.bak").stat().st_mtime == mtime
    assert _compter(chemin) == avant


def test_base_a_head_ni_sauvegarde_ni_migration(monkeypatch, tmp_path):
    chemin = tmp_path / "hippique.db"
    creer_base_migree(chemin)

    appels = []
    monkeypatch.setattr(demarrer_api.command, "upgrade", lambda *a, **k: appels.append(a))
    assert _demarrer(monkeypatch, chemin) == (0, 1)

    assert appels == []
    assert _bak(chemin) == []


REVISION_TEST = '''
from alembic import op
import sqlalchemy as sa

revision = "9999_test"
down_revision = "{precedente}"
branch_labels = None
depends_on = None


def upgrade():
{corps}


def downgrade():
    pass
'''


@pytest.fixture
def revision_suivante(monkeypatch, tmp_path):
    """Copie d'alembic/ avec une révision 9999_test après le head du code ;
    `corps` est le corps de son upgrade()."""
    conftest._chemin_gabarit()  # gabarit des autres tests construit au vrai head, avant le changement
    precedente = migration.revision_head()

    def installer(corps: str) -> str:
        dossier = tmp_path / "alembic_copie"
        dossier.mkdir()
        shutil.copy(BACKEND / "alembic.ini", dossier / "alembic.ini")
        shutil.copytree(BACKEND / "alembic", dossier / "alembic", ignore=shutil.ignore_patterns("__pycache__"))
        (dossier / "alembic" / "versions" / "9999_test.py").write_text(
            REVISION_TEST.format(precedente=precedente, corps=corps), encoding="utf-8")
        monkeypatch.setattr(migration, "CHEMIN_ALEMBIC_INI", dossier / "alembic.ini")
        migration._script.cache_clear()
        return "9999_test"

    yield installer
    migration._script.cache_clear()


def test_base_en_retard_sauvegardee_puis_migree(monkeypatch, tmp_path, revision_suivante):
    chemin = tmp_path / "hippique.db"
    creer_base_migree(chemin)
    repository = Repository(_url(chemin))
    _peupler(repository.engine)
    repository.engine.dispose()
    avant = _compter(chemin)
    head = revision_suivante('    op.create_table("table_test", sa.Column("id", sa.Integer, primary_key=True))')

    assert _demarrer(monkeypatch, chemin) == (0, 1)

    assert _revision(chemin) == head
    assert _bak(chemin) == [f"hippique.db.avant-{head}.bak"]
    assert _revision(tmp_path / f"hippique.db.avant-{head}.bak") == HEAD_DU_CODE
    apres = _compter(chemin)
    assert apres.pop("table_test") == 0
    assert apres == avant


def test_migration_en_echec_sans_uvicorn_sauvegarde_gardee(monkeypatch, tmp_path, caplog, revision_suivante):
    chemin = tmp_path / "hippique.db"
    creer_base_migree(chemin)
    head = revision_suivante('    raise RuntimeError("panne de migration")')

    code, lancements = _demarrer(monkeypatch, chemin)

    assert code != 0 and lancements == 0
    assert any(r.levelname == "ERROR" and "Migration de la base en échec" in r.getMessage() for r in caplog.records)
    assert "panne de migration" in caplog.text
    assert _bak(chemin) == [f"hippique.db.avant-{head}.bak"]
    assert _revision(chemin) == HEAD_DU_CODE


def test_migration_qui_perd_des_lignes_refusee(monkeypatch, tmp_path, caplog, revision_suivante):
    chemin = tmp_path / "hippique.db"
    creer_base_migree(chemin)
    repository = Repository(_url(chemin))
    _peupler(repository.engine)
    repository.engine.dispose()
    avant = _compter(chemin)
    head = revision_suivante('    op.execute("DELETE FROM chevaux WHERE id = 2")')

    code, lancements = _demarrer(monkeypatch, chemin)

    assert (code, lancements) == (1, 0)
    assert "Lignes perdues" in caplog.text
    # Base restaurée depuis la sauvegarde : les services la voient pas à jour
    # et n'écrivent rien, l'api ne démarre pas au redémarrage suivant.
    assert _revision(chemin) == HEAD_DU_CODE
    assert _compter(chemin) == avant
    assert _bak(chemin) == [f"hippique.db.avant-{head}.bak"]
    assert any(r.levelname == "WARNING" and "restaurée" in r.getMessage() for r in caplog.records)

    assert _demarrer(monkeypatch, chemin) == (1, 0)
    assert _revision(chemin) == HEAD_DU_CODE
    assert _compter(chemin) == avant


def test_base_pas_a_head_apres_migration_restauree(monkeypatch, tmp_path, caplog, revision_suivante):
    chemin = tmp_path / "hippique.db"
    creer_base_migree(chemin)
    repository = Repository(_url(chemin))
    _peupler(repository.engine)
    repository.engine.dispose()
    avant = _compter(chemin)
    revision_suivante('    op.create_table("table_test", sa.Column("id", sa.Integer, primary_key=True))')
    monkeypatch.setattr(demarrer_api.migration, "revision_a_jour", lambda _engine: False)

    assert _demarrer(monkeypatch, chemin) == (1, 0)

    assert "après la migration" in caplog.text
    assert _revision(chemin) == HEAD_DU_CODE
    assert _compter(chemin) == avant


def test_ancien_format_en_echec_restaure_la_base_d_avant(monkeypatch, tmp_path, caplog):
    chemin = tmp_path / "hippique.db"
    _base_ancien_format(chemin)
    avant = _compter(chemin)

    def upgrade_en_panne(*_a, **_k):
        raise RuntimeError("panne de migration")

    monkeypatch.setattr(demarrer_api.command, "upgrade", upgrade_en_panne)

    assert _demarrer(monkeypatch, chemin) == (1, 0)

    # Ni estampille ni colonnes ajoutées par _migrate : la base d'avant.
    assert _revision(chemin) is None
    engine = create_engine(_url(chemin))
    assert "cote_reference_le" not in {c["name"] for c in inspect(engine).get_columns("participations")}
    engine.dispose()
    assert _compter(chemin) == avant


def test_echec_repris_au_redemarrage_garde_la_premiere_sauvegarde(monkeypatch, tmp_path, revision_suivante):
    chemin = tmp_path / "hippique.db"
    creer_base_migree(chemin)
    head = revision_suivante('    raise RuntimeError("panne de migration")')
    _demarrer(monkeypatch, chemin)
    sauvegarde = tmp_path / f"hippique.db.avant-{head}.bak"
    mtime = sauvegarde.stat().st_mtime

    assert _demarrer(monkeypatch, chemin)[0] != 0

    assert _bak(chemin) == [sauvegarde.name]
    assert sauvegarde.stat().st_mtime == mtime


def test_quatrieme_sauvegarde_supprime_la_plus_ancienne(tmp_path):
    chemin = tmp_path / "hippique.db"
    creer_base_migree(chemin)
    maintenant = time.time()
    for i, revision in enumerate(("r1", "r2", "r3")):
        ancienne = tmp_path / f"hippique.db.avant-{revision}.bak"
        ancienne.write_bytes(b"x")
        os.utime(ancienne, (maintenant - 300 + i, maintenant - 300 + i))

    nouvelle = migration.sauvegarder(_url(chemin), "r4")

    assert _bak(chemin) == ["hippique.db.avant-r2.bak", "hippique.db.avant-r3.bak", "hippique.db.avant-r4.bak"]
    assert nouvelle.read_bytes() and _revision(nouvelle) == migration.revision_head()
    assert not list(tmp_path.glob("*.tmp"))


def test_rotation_garde_la_sauvegarde_du_jour_meme_si_une_ancienne_est_datee_du_futur(tmp_path):
    chemin = tmp_path / "hippique.db"
    creer_base_migree(chemin)
    futur = time.time() + 3600
    for i, revision in enumerate(("r1", "r2", "r3")):
        ancienne = tmp_path / f"hippique.db.avant-{revision}.bak"
        ancienne.write_bytes(b"x")
        os.utime(ancienne, (futur + i, futur + i))

    nouvelle = migration.sauvegarder(_url(chemin), "r4")

    assert nouvelle.exists()
    assert len(_bak(chemin)) == migration.NB_SAUVEGARDES


def test_temporaire_laisse_par_une_sauvegarde_tuee_remplace(tmp_path):
    chemin = tmp_path / "hippique.db"
    creer_base_migree(chemin)
    (tmp_path / "hippique.db.avant-r1.bak.tmp").write_bytes(b"copie interrompue")

    nouvelle = migration.sauvegarder(_url(chemin), "r1")

    assert _revision(nouvelle) == migration.revision_head()
    assert not list(tmp_path.glob("*.tmp"))


def test_sauvegarde_refusee_hors_sqlite():
    with pytest.raises(RuntimeError):
        migration.sauvegarder("mysql://u@h/base", "r1")


def test_sauvegarde_sur_postgresql_refusee_en_nommant_7_2_b():
    with pytest.raises(RuntimeError, match="7.2-B"):
        migration.sauvegarder("postgresql+psycopg://u@h/base", "r1")


def test_sauvegarde_refusee_sans_place_libre(monkeypatch, tmp_path):
    chemin = tmp_path / "hippique.db"
    creer_base_migree(chemin)
    taille = chemin.stat().st_size
    monkeypatch.setattr(migration.shutil, "disk_usage",
                        lambda _p: shutil._ntuple_diskusage(10 ** 12, 10 ** 12, int(1.1 * taille)))

    with pytest.raises(RuntimeError, match="Place insuffisante"):
        migration.sauvegarder(_url(chemin), "r1")

    assert _bak(chemin) == [] and not list(tmp_path.glob("*.tmp"))


def test_sauvegarde_en_echec_supprime_le_temporaire(monkeypatch, tmp_path):
    chemin = tmp_path / "hippique.db"
    creer_base_migree(chemin)

    def replace_en_panne(_src, _dst):
        assert list(tmp_path.glob("*.tmp"))  # la copie a bien commencé
        raise OSError("disque en panne")

    monkeypatch.setattr(migration.os, "replace", replace_en_panne)

    with pytest.raises(OSError, match="disque en panne"):
        migration.sauvegarder(_url(chemin), "r1")

    assert _bak(chemin) == [] and not list(tmp_path.glob("*.tmp"))


def test_ancienne_sauvegarde_non_supprimable_n_arrete_pas_la_migration(monkeypatch, tmp_path, caplog):
    chemin = tmp_path / "hippique.db"
    creer_base_migree(chemin)
    maintenant = time.time()
    for i, revision in enumerate(("r1", "r2", "r3")):
        ancienne = tmp_path / f"hippique.db.avant-{revision}.bak"
        ancienne.write_bytes(b"x")
        os.utime(ancienne, (maintenant - 300 + i, maintenant - 300 + i))
    unlink = Path.unlink

    def unlink_verrouille(self, *args, **kwargs):
        if self.name == "hippique.db.avant-r1.bak":
            raise PermissionError("fichier verrouillé")
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink_verrouille)

    nouvelle = migration.sauvegarder(_url(chemin), "r4")

    assert nouvelle.exists()
    assert "hippique.db.avant-r1.bak" in _bak(chemin)
    assert any(r.levelname == "WARNING" and "impossible à supprimer" in r.getMessage() for r in caplog.records)


def test_downgrade_de_la_baseline_interdit(tmp_path):
    chemin = tmp_path / "hippique.db"
    creer_base_migree(chemin)

    with pytest.raises(RuntimeError, match="downgrade de la baseline interdit"):
        command.downgrade(migration.config_alembic(_url(chemin)), "base")

    assert _revision(chemin) == migration.REVISION_BASELINE
    assert "courses" in _compter(chemin)


def test_revision_inconnue_du_code_refuse_le_demarrage(monkeypatch, tmp_path, caplog):
    chemin = tmp_path / "hippique.db"
    creer_base_migree(chemin)
    engine = create_engine(_url(chemin))
    with engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = '9999_futur'"))
    engine.dispose()

    assert _demarrer(monkeypatch, chemin) == (1, 0)

    attendu = (f"Base à la révision 9999_futur, inconnue du code (code à {migration.revision_head()}) : "
               "redéployer une image à jour ou restaurer une sauvegarde")
    assert attendu in caplog.text
    assert _bak(chemin) == [] and _revision(chemin) == "9999_futur"

    # Les services disent la même chose.
    caplog.clear()
    repository = Repository(_url(chemin))
    assert not migration.base_a_jour_sinon_signaler(repository)
    repository.engine.dispose()
    assert any(r.levelname == "ERROR" and attendu in r.getMessage() for r in caplog.records)


def test_table_alembic_version_vide_refuse_le_demarrage(monkeypatch, tmp_path, caplog):
    chemin = tmp_path / "hippique.db"
    _base_ancien_format(chemin)
    engine = create_engine(_url(chemin))
    with engine.begin() as conn:
        conn.execute(text(f"CREATE TABLE {migration.TABLE_VERSION} (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"))
    engine.dispose()

    assert _demarrer(monkeypatch, chemin) == (1, 0)

    assert "présente mais vide" in caplog.text
    assert _bak(chemin) == []
    engine = create_engine(_url(chemin))
    with engine.connect() as conn:
        assert conn.execute(text(f"SELECT COUNT(*) FROM {migration.TABLE_VERSION}")).scalar() == 0
    # Ni _migrate (colonne toujours absente) ni estampille.
    assert "cote_reference_le" not in {c["name"] for c in inspect(engine).get_columns("participations")}
    engine.dispose()


# -- Services et jobs : rien d'écrit tant que la base n'est pas à head --------

@pytest.fixture
def base_pas_a_jour(tmp_path):
    """Base au schéma complet mais non estampillée (jamais migrée par l'api)."""
    chemin = tmp_path / "pas_a_jour.db"
    _base_ancien_format(chemin)
    repository = Repository(_url(chemin))
    yield repository
    repository.engine.dispose()


def test_boucle_des_cotes_n_ecrit_rien_et_reessaie(base_pas_a_jour, caplog, monkeypatch):
    from app.jobs import cotes_instantanees

    def interdit(*_a, **_k):
        raise AssertionError("aucune lecture ni écriture attendue")

    monkeypatch.setattr(cotes_instantanees, "prendre_instantanes", interdit)
    attentes = []
    avant = migration.compter_lignes(base_pas_a_jour.engine)

    cotes_instantanees.boucle(base_pas_a_jour, passages=2, horloge=lambda: datetime(2026, 11, 14, 12, 0),
                              attendre=attentes.append)

    assert len(attentes) == 2
    assert migration.compter_lignes(base_pas_a_jour.engine) == avant
    assert sum(r.levelname == "ERROR" and "aucune écriture" in r.getMessage() for r in caplog.records) == 2


def test_boucle_des_pronostics_n_ecrit_rien_et_reessaie(base_pas_a_jour, caplog):
    from app.jobs import pronostics_ml

    def interdit(*_a, **_k):
        raise AssertionError("aucune passe attendue")

    attentes = []
    pronostics_ml.boucle(base_pas_a_jour, None, passages=3, horloge=lambda: datetime(2026, 11, 14, 7, 0),
                         attendre=attentes.append, construire=interdit, bilan=interdit)

    assert len(attentes) == 3
    assert sum(r.levelname == "ERROR" and "aucune écriture" in r.getMessage() for r in caplog.records) == 3


def test_attente_jusqu_a_la_migration(base_pas_a_jour, caplog):
    url = base_pas_a_jour.engine.url.render_as_string(hide_password=False)
    attentes = []

    def attendre(delai):
        attentes.append(delai)
        # L'api a migré la base entre-temps : estampillée à head.
        command.stamp(migration.config_alembic(url), "head")

    migration.attendre_base_a_jour(base_pas_a_jour, attendre=attendre, delai=5)

    assert attentes == [5]
    assert base_pas_a_jour.revision_a_jour()


class FinDeTest(Exception):
    pass


def test_scheduler_n_ecrit_rien_tant_que_la_base_n_est_pas_a_jour(base_pas_a_jour, monkeypatch, caplog):
    from app.jobs import scheduler

    for nom in ("run", "rafraichir_terrains_du_jour", "predire_courses_a_venir"):
        monkeypatch.setattr(scheduler, nom, _interdit)
    monkeypatch.setattr(scheduler, "Repository", lambda: base_pas_a_jour)
    attentes = []

    def attendre(delai):
        attentes.append(delai)
        if len(attentes) >= 3:
            raise FinDeTest
    avant = migration.compter_lignes(base_pas_a_jour.engine)

    with pytest.raises(FinDeTest):
        scheduler.main(attendre=attendre)

    assert len(attentes) == 3
    assert migration.compter_lignes(base_pas_a_jour.engine) == avant
    assert sum(r.levelname == "ERROR" and "aucune écriture" in r.getMessage() for r in caplog.records) == 3


def test_scheduler_reverifie_la_base_a_chaque_tour(tmp_path, monkeypatch, caplog):
    from app.jobs import scheduler

    repository = repository_migre(tmp_path / "hippique.db")
    travaux = []

    def ingestion_au_demarrage(repo, _jour):
        travaux.append("run")
        # Entre deux tours, la base cesse d'être à head (sauvegarde restaurée,
        # image plus récente...) : le tour suivant ne doit rien écrire.
        with repo.engine.begin() as conn:
            conn.execute(text("UPDATE alembic_version SET version_num = '9999_futur'"))

    monkeypatch.setattr(scheduler, "run", ingestion_au_demarrage)
    monkeypatch.setattr(scheduler, "rafraichir_terrains_du_jour", lambda *a: travaux.append("terrains"))
    monkeypatch.setattr(scheduler, "predire_courses_a_venir", lambda *a: travaux.append("pronostics"))
    monkeypatch.setattr(scheduler, "Repository", lambda: repository)

    def fin(_delai):
        raise FinDeTest

    monkeypatch.setattr(scheduler.time, "sleep", fin)

    with pytest.raises(FinDeTest):
        scheduler.main(attendre=fin)

    repository.engine.dispose()
    assert travaux == ["run"]
    assert any(r.levelname == "ERROR" and "aucune écriture" in r.getMessage() for r in caplog.records)


def test_revision_illisible_signalee_sans_arreter_la_boucle(tmp_path, caplog, monkeypatch):
    from app.jobs import cotes_instantanees

    repository = repository_migre(tmp_path / "hippique.db")
    with repository.engine.begin() as conn:
        conn.execute(text("ALTER TABLE alembic_version RENAME TO alembic_version_ancienne"))
        conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32))"))
        conn.execute(text(f"INSERT INTO alembic_version VALUES ('{migration.REVISION_BASELINE}'), ('9999_futur')"))
    monkeypatch.setattr(cotes_instantanees, "prendre_instantanes", _interdit)
    attentes = []

    assert not migration.base_a_jour_sinon_signaler(repository)
    cotes_instantanees.boucle(repository, passages=2, horloge=lambda: datetime(2026, 11, 14, 12, 0),
                              attendre=attentes.append)

    repository.engine.dispose()
    assert len(attentes) == 2
    assert any(r.levelname == "ERROR" and "illisible" in r.getMessage() for r in caplog.records)


def test_rebuild_attend_au_lieu_de_sortir_en_erreur(base_pas_a_jour, monkeypatch):
    from app.jobs import rebuild_historique

    ordre = []
    monkeypatch.setattr(rebuild_historique, "Repository", lambda: base_pas_a_jour)
    monkeypatch.setattr(rebuild_historique, "attendre_base_a_jour", lambda repository: ordre.append("attente"))
    monkeypatch.setattr(rebuild_historique, "rebuild_plage",
                        lambda *a, **k: ordre.append("rebuild") or rebuild_historique.Bilan())
    monkeypatch.setattr(rebuild_historique, "parse_args", lambda argv: type(
        "A", (), {"date_debut": date(2026, 1, 1), "date_fin": date(2026, 1, 1), "sans_rejeu": True})())

    assert rebuild_historique.main([]) == 0
    assert ordre == ["attente", "rebuild"]


def _job_build_features(module, monkeypatch, tmp_path):
    monkeypatch.setattr(module, "construire", _interdit)
    return lambda: module.main(["--date-debut", "2026-01-01", "--date-fin", "2026-01-02",
                                "--sortie", str(tmp_path / "f.csv.gz")])


def _job_purge(module, monkeypatch, tmp_path):
    monkeypatch.setattr(module, "purger", _interdit)
    monkeypatch.setattr(sys, "argv", ["purge_open_pmu", "--executer"])
    return module.main


def _job_bilan(module, monkeypatch, tmp_path):
    monkeypatch.setattr(module, "calculer", _interdit)
    return lambda: module.main(["--fin", "2026-11-15", "--jours", "1", "--sortie", str(tmp_path)])


def _job_ingest(module, monkeypatch, tmp_path):
    monkeypatch.setattr(module, "run", _interdit)
    monkeypatch.setattr(sys, "argv", ["ingest_daily", "--date", "2026-11-14"])
    return module.main


def _job_predict(module, monkeypatch, tmp_path):
    monkeypatch.setattr(module, "predire_courses_a_venir", _interdit)
    monkeypatch.setattr(sys, "argv", ["predict"])
    return module.main


def _interdit(*_a, **_k):
    raise AssertionError("aucun travail attendu sur une base pas à jour")


@pytest.mark.parametrize("nom, preparer", [
    ("build_features", _job_build_features),
    ("purge_open_pmu", _job_purge),
    ("bilan_pronostics", _job_bilan),
    ("ingest_daily", _job_ingest),
    ("predict", _job_predict),
])
def test_job_ponctuel_sort_en_erreur_sans_rien_ecrire(nom, preparer, base_pas_a_jour, monkeypatch, tmp_path, caplog):
    module = importlib.import_module(f"app.jobs.{nom}")
    monkeypatch.setattr(module, "Repository", lambda: base_pas_a_jour)
    lancer = preparer(module, monkeypatch, tmp_path)
    avant = migration.compter_lignes(base_pas_a_jour.engine)

    with pytest.raises(SystemExit) as sortie:
        lancer()

    assert sortie.value.code not in (0, None)
    assert migration.compter_lignes(base_pas_a_jour.engine) == avant
    assert any(r.levelname == "ERROR" and "aucune écriture" in r.getMessage() for r in caplog.records)
    assert not list(tmp_path.glob("*.csv.gz")) and not list(tmp_path.glob("bilan_*.md"))


# -- Schéma : modèles, migrations et ancienne mise au format concordent -------

def _differences_autogenerate(url: str):
    engine = moteur_migration(url)
    try:
        with engine.connect() as connexion:
            contexte = MigrationContext.configure(connexion, opts=options_autogenerate(engine))
            return compare_metadata(contexte, metadonnees_cibles(Base.metadata, engine))
    finally:
        engine.dispose()


def test_modeles_et_migrations_concordent(tmp_path):
    """Un changement de models.py sans révision Alembic fait échouer ce test
    (SQLite, toujours)."""
    command.upgrade(migration.config_alembic(_url(tmp_path / "head.db")), "head")
    assert _differences_autogenerate(_url(tmp_path / "head.db")) == []


@pytest.mark.skipif(not conftest.postgres_actif(), reason=conftest.RAISON_SANS_POSTGRES)
def test_modeles_et_migrations_concordent_sur_postgresql(tmp_path):
    """Même garde sur PostgreSQL : schéma `courses`, include_schemas."""
    url = conftest.creer_base_postgres()
    assert _differences_autogenerate(url) == []
    # La comparaison porte bien sur les tables du schéma `courses`.
    engine = moteur_migration(url)
    with engine.begin() as connexion:
        connexion.execute(text("ALTER TABLE courses.courses DROP COLUMN libelle"))
    engine.dispose()
    assert [d[0] for d in _differences_autogenerate(url)] == ["add_column"]


# -- SQLite : la story 7.2-A ne change rien au schéma -------------------------

SNAPSHOT_SQLITE_MASTER = BACKEND / "tests" / "fixtures" / "sqlite_master_baseline.json"


def _sqlite_master(chemin: Path):
    connexion = sqlite3.connect(str(chemin))
    try:
        return [list(ligne) for ligne in connexion.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        )]
    finally:
        connexion.close()


# Tables ajoutées sur SQLite après l'instantané, par une révision qui le dit
# (0007 : quarantaine de l'historique, correctif des dates de Paris).
TABLES_AJOUTEES_SQLITE = {"performances_historiques_quarantaine"}


def _hors_tables_ajoutees(master):
    return [ligne for ligne in master if ligne[2] not in TABLES_AJOUTEES_SQLITE]


def test_sqlite_master_identique_a_la_baseline_d_avant_les_schemas(tmp_path):
    """`upgrade head` sur SQLite produit, octet pour octet, le sqlite_master
    de la baseline d'avant la story 7.2-A (instantané pris au commit
    766731054919), plus les seules tables ajoutées depuis par une révision."""
    chemin = tmp_path / "head.db"
    command.upgrade(migration.config_alembic(_url(chemin)), "head")

    attendu = json.loads(SNAPSHOT_SQLITE_MASTER.read_text(encoding="utf-8"))
    master = _sqlite_master(chemin)
    assert _hors_tables_ajoutees(master) == attendu
    assert {ligne[2] for ligne in master} - {ligne[2] for ligne in attendu} == TABLES_AJOUTEES_SQLITE


def test_upgrade_d_une_base_baseline_peuplee_ne_change_ni_schema_ni_lignes(tmp_path):
    """Base de production (estampillée à la baseline, avec des lignes) :
    0002 à 0006 ne font rien sur SQLite (instants : texte inchangé), 0007 ajoute
    une table vide."""
    chemin = tmp_path / "production.db"
    config = migration.config_alembic(_url(chemin))
    command.upgrade(config, migration.REVISION_BASELINE)
    engine = create_engine(_url(chemin))
    _peupler(engine)
    engine.dispose()
    schema_avant, lignes_avant = _sqlite_master(chemin), _compter(chemin)
    instants_avant = _instants_texte(chemin)

    command.upgrade(config, "head")

    assert _revision(chemin) == migration.revision_head() != migration.REVISION_BASELINE
    # Tables existantes inchangées ; seules s'ajoutent celles des révisions qui en créent (0007).
    assert _hors_tables_ajoutees(_sqlite_master(chemin)) == schema_avant
    assert {ligne[2] for ligne in _sqlite_master(chemin)} - {ligne[2] for ligne in schema_avant} == TABLES_AJOUTEES_SQLITE
    assert _compter(chemin) == {**lignes_avant, **{t: 0 for t in TABLES_AJOUTEES_SQLITE}}
    assert sum(lignes_avant.values()) > 0
    assert _instants_texte(chemin) == instants_avant
    assert instants_avant["prediction_runs.cree_le"] == [("2026-11-14 07:00:00", "text")]
    assert instants_avant["courses.heure_depart"] == [("2026-11-14 15:00:00", "text"), (None, "null")]


def _instants_texte(chemin: Path):
    """Valeurs stockées des colonnes d'instant, avec leur type SQLite."""
    colonnes = ("courses.heure_depart", "participations.cote_reference_le", "participations.cote_direct_le",
                "prediction_runs.cree_le", "prediction_runs.donnees_le", "cotes_instantanees.pris_le",
                "cotes_instantanees.cote_direct_le", "cotes_instantanees.cote_reference_le")
    connexion = sqlite3.connect(str(chemin))
    try:
        return {
            nom: connexion.execute(
                f"SELECT {nom.split('.')[1]}, typeof({nom.split('.')[1]}) FROM {nom.split('.')[0]} ORDER BY id"
            ).fetchall()
            for nom in colonnes
        }
    finally:
        connexion.close()


def _where(index) -> str:
    clause = (index.get("dialect_options") or {}).get("sqlite_where")
    return "" if clause is None else " ".join(str(clause).split())


def _schema(engine):
    """Tables, colonnes (type, nullabilité, défaut), index (y compris
    uniques), contraintes d'unicité, clés étrangères et CHECK, par nom."""
    inspecteur = inspect(engine)
    schema = {}
    for table in sorted(set(inspecteur.get_table_names()) - {migration.TABLE_VERSION}):
        schema[table] = {
            "colonnes": {
                c["name"]: (str(c["type"]), c["nullable"], (c["default"] or "").strip("'\"() ") or None)
                for c in inspecteur.get_columns(table)
            },
            "cle_primaire": tuple(inspecteur.get_pk_constraint(table)["constrained_columns"]),
            "index": {
                i["name"]: (tuple(i["column_names"]), bool(i["unique"]),
                            _where(i))
                for i in inspecteur.get_indexes(table)
            },
            "uniques": {tuple(u["column_names"]): u["name"] for u in inspecteur.get_unique_constraints(table)},
            "cles_etrangeres": sorted(
                (tuple(f["constrained_columns"]), f["referred_table"], tuple(f["referred_columns"]))
                for f in inspecteur.get_foreign_keys(table)
            ),
            "checks": sorted(" ".join(c["sqltext"].split()) for c in inspecteur.get_check_constraints(table)),
        }
    return schema


# Différences de pure représentation sur SQLite, tolérées une à une :
# 1. _migrate() crée l'index unique uq_perf_hist_cheval_date_hippo même là où
#    create_all a déjà posé la contrainte UNIQUE du même nom et des mêmes
#    colonnes (les anciennes bases n'ont que l'index) ; head n'a que la contrainte.
INDEX_TOLERES = {("performances_historiques", "uq_perf_hist_cheval_date_hippo"):
                 (("cheval_id", "date_course", "hippodrome"), True, "")}
# 2. Une base d'avant Alembic reçoit la contrainte CHECK du statut par
#    ALTER TABLE ADD COLUMN : placée sur la colonne, sans nom, mais même
#    expression que la contrainte de table ck_prediction_runs_statut.
# 3. Les colonnes ajoutées par ALTER TABLE le sont en fin de table : l'ordre
#    des colonnes n'est pas comparé (dictionnaire par nom).


def _sans_tolerances(schema):
    for (table, nom), definition in INDEX_TOLERES.items():
        assert schema[table]["index"].pop(nom, definition) == definition
    return schema


def test_ancienne_mise_au_format_egale_head_base_neuve(tmp_path):
    ancienne = Repository(_url(tmp_path / "ancienne.db"), creer_schema=True)
    head = repository_migre(tmp_path / "head.db")

    assert _sans_tolerances(_schema(ancienne.engine)) == _schema(head.engine)
    ancienne.engine.dispose()
    head.engine.dispose()


def test_ancienne_mise_au_format_egale_head_base_d_avant_les_ajouts(tmp_path):
    chemin = tmp_path / "ancienne.db"
    _base_ancien_format(chemin)
    # Avant la story 11.1 (tel qu'en production) : prediction_runs sans ses
    # colonnes de publication, ancien index unique par (course, horizon).
    engine = create_engine(_url(chemin))
    with engine.begin() as conn:
        # DDL de production (create_all d'alors, colonnes ajoutées par ALTER).
        conn.execute(text("""CREATE TABLE prediction_runs_ancienne (
            id INTEGER NOT NULL, course_id INTEGER NOT NULL, cree_le DATETIME NOT NULL,
            variante VARCHAR(16) NOT NULL, degradee BOOLEAN NOT NULL, manques TEXT NOT NULL,
            installation_id VARCHAR(64), donnees_modifiees BOOLEAN, reglages_par_defaut BOOLEAN,
            terrain_modifie BOOLEAN, parametres TEXT, combinaisons TEXT, horizon VARCHAR(8),
            PRIMARY KEY (id), FOREIGN KEY(course_id) REFERENCES courses (id))"""))
        conn.execute(text(
            "INSERT INTO prediction_runs_ancienne (id, course_id, cree_le, variante, degradee, manques) "
            "SELECT id, course_id, cree_le, variante, degradee, manques FROM prediction_runs"
        ))
        conn.execute(text("DROP TABLE prediction_runs"))
        conn.execute(text("ALTER TABLE prediction_runs_ancienne RENAME TO prediction_runs"))
        conn.execute(text("CREATE INDEX ix_prediction_runs_course_id ON prediction_runs (course_id)"))
        conn.execute(text(
            "CREATE UNIQUE INDEX uq_prediction_runs_ml_horizon ON prediction_runs (course_id, horizon) "
            "WHERE variante = 'ml'"
        ))
    engine.dispose()
    ancienne = Repository(_url(chemin), creer_schema=True)
    head = repository_migre(tmp_path / "head.db")
    with ancienne.engine.connect() as conn:
        ddl = conn.execute(text("SELECT sql FROM sqlite_master WHERE name = 'prediction_runs'")).scalar()
    assert "ck_prediction_runs_statut" not in ddl and "CHECK (statut IN" in ddl  # tolérance 2 en jeu

    assert _sans_tolerances(_schema(ancienne.engine)) == _schema(head.engine)
    ancienne.engine.dispose()
    head.engine.dispose()


# -- Démarrage de l'api sur PostgreSQL : URL de migration et garde (7.2-B1) ----

URL_PG_API = "postgresql+psycopg://api_user:x@127.0.0.1:1/hippique"
URL_PG_MIGRATION = "postgresql+psycopg://migration_user:y@127.0.0.1:1/hippique"


@pytest.mark.parametrize("url_migration, raison", [
    (None, "DATABASE_URL_MIGRATION absente"),
    ("", "DATABASE_URL_MIGRATION absente"),
    (URL_PG_API, "même utilisateur (api_user)"),
    ("postgresql+psycopg://api_user:autre@127.0.0.1:1/hippique?application_name=m", "même utilisateur (api_user)"),
    ("postgresql+psycopg://migration_user:y@10.0.0.2:1/hippique", "hôte 10.0.0.2 / 127.0.0.1"),
    ("postgresql+psycopg://migration_user:y@127.0.0.1:2/hippique", "port 2 / 1"),
    ("postgresql+psycopg://migration_user:y@127.0.0.1:1/autre", "base autre / hippique"),
    ("pas une url", "illisible"),
])
def test_api_postgresql_url_de_migration_refusee(monkeypatch, caplog, url_migration, raison):
    monkeypatch.setenv("DATABASE_URL", URL_PG_API)
    if url_migration is None:
        monkeypatch.delenv("DATABASE_URL_MIGRATION", raising=False)
    else:
        monkeypatch.setenv("DATABASE_URL_MIGRATION", url_migration)
    preparees = []
    monkeypatch.setattr(demarrer_api, "preparer_base", preparees.append)
    lanceur = Lanceur()

    assert demarrer_api.main([], lancer=lanceur) == 1

    assert preparees == [] and lanceur.appels == 0
    assert raison in caplog.text
    # Jamais de mot de passe dans le journal.
    assert ":x@" not in caplog.text and ":y@" not in caplog.text and "autre@" not in caplog.text


def test_api_postgresql_migre_avec_l_url_de_migration_puis_garde_avant_uvicorn(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", URL_PG_API)
    monkeypatch.setenv("DATABASE_URL_MIGRATION", URL_PG_MIGRATION)
    ordre = []
    monkeypatch.setattr(demarrer_api, "preparer_base", lambda url: ordre.append(("migration", url)))
    monkeypatch.setattr(demarrer_api, "verifier_compte_api", lambda url: ordre.append(("garde", url)))

    assert demarrer_api.main([], lancer=lambda: ordre.append(("uvicorn", None))) == 0

    assert ordre == [("migration", URL_PG_MIGRATION), ("garde", URL_PG_API), ("uvicorn", None)]


def _refuser(engine):
    from app.data.comptes_postgresql import CompteRefuse

    raise CompteRefuse("Compte PostgreSQL refusé pour un service : api_user est super-utilisateur")


def test_api_compte_refuse_par_la_garde_sans_uvicorn(monkeypatch, tmp_path, caplog):
    """Le site d'appel de la garde dans demarrer_api (sur SQLite, la garde
    réelle ne refuse rien : elle est remplacée)."""
    from app.data import comptes_postgresql

    monkeypatch.setattr(comptes_postgresql, "verifier_compte_service", _refuser)
    monkeypatch.setenv("DATABASE_URL", creer_base_migree(tmp_path / "hippique.db"))
    lanceur = Lanceur()

    assert demarrer_api.main([], lancer=lanceur) == 1

    assert lanceur.appels == 0
    assert "api_user est super-utilisateur ; api non démarrée" in caplog.text


def test_base_a_jour_sinon_signaler_appelle_la_garde(monkeypatch, tmp_path, caplog):
    """Site d'appel de la garde pour tous les services et jobs, sans PostgreSQL."""
    from app.data import comptes_postgresql

    repository = repository_migre(tmp_path / "hippique.db")
    monkeypatch.setattr(comptes_postgresql, "verifier_compte_service", _refuser)
    try:
        assert not migration.base_a_jour_sinon_signaler(repository)
        with pytest.raises(SystemExit):
            migration.exiger_base_a_jour(repository)
    finally:
        repository.engine.dispose()
    assert "api_user est super-utilisateur ; aucune écriture" in caplog.text


def test_garde_des_comptes_sans_effet_sur_sqlite(tmp_path, monkeypatch):
    from app.data.comptes_postgresql import VARIABLE_ECHAPPEMENT

    monkeypatch.delenv(VARIABLE_ECHAPPEMENT, raising=False)
    monkeypatch.setenv("APP_ENV", "production")
    repository = repository_migre(tmp_path / "hippique.db")
    assert migration.base_a_jour_sinon_signaler(repository)
    repository.engine.dispose()


# -- Sites d'appel de Repository() --------------------------------------------

# Chaque Repository() de l'application, par fichier. Un nouveau site doit
# être ajouté ici sciemment : un service qui écrit doit d'abord vérifier
# que la base est à head (app/data/migration.py).
SITES_REPOSITORY = {
    "app/api/routes_analyse.py": 1,
    "app/api/routes_chevaux.py": 1,
    "app/api/routes_courses.py": 1,
    "app/api/routes_dashboard.py": 1,
    "app/api/routes_pronostics.py": 1,
    "app/jobs/scheduler.py": 1,
    "app/jobs/cotes_instantanees.py": 1,
    "app/jobs/pronostics_ml.py": 1,
    "app/jobs/rebuild_historique.py": 1,
    "app/jobs/build_features.py": 1,
    "app/jobs/purge_open_pmu.py": 1,
    "app/jobs/bilan_pronostics.py": 1,
    "app/jobs/corriger_dates_historique.py": 1,
    "app/jobs/ingest_daily.py": 1,
    "app/jobs/predict.py": 1,
    "scripts/demarrer_api.py": 1,
}


def test_sites_d_appel_de_repository_enumeres():
    trouves = {}
    for dossier in ("app", "scripts"):
        for fichier in sorted((BACKEND / dossier).rglob("*.py")):
            arbre = ast.parse(fichier.read_text(encoding="utf-8"))
            n = sum(
                1 for noeud in ast.walk(arbre)
                if isinstance(noeud, ast.Call) and (
                    (isinstance(noeud.func, ast.Name) and noeud.func.id == "Repository")
                    or (isinstance(noeud.func, ast.Attribute) and noeud.func.attr == "Repository")
                )
            )
            if n:
                trouves[fichier.relative_to(BACKEND).as_posix()] = n
    assert trouves == SITES_REPOSITORY


def test_l_image_contient_alembic_et_le_script_de_demarrage():
    dockerfile = (BACKEND / "Dockerfile").read_text(encoding="utf-8")
    for ligne in ("COPY alembic.ini .", "COPY alembic ./alembic", "COPY scripts ./scripts"):
        assert ligne in dockerfile
    assert 'CMD ["python", "scripts/demarrer_api.py"]' in dockerfile
    assert demarrer_api.COMMANDE_UVICORN == ["-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
