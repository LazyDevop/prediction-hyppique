"""Story 7.2-B3 : copie SQLite -> PostgreSQL, reprenable et vérifiée.

Une ligne de la matrice I/O de la spec (_bmad-output/implementation-artifacts/
spec-7-2b3-migration-donnees.md) par test, sur une base SQLite synthétique :
instants naïfs (texte UTC), booléens 0/1, NULL, id non contigus, runs de
chaque variante, ids de chevaux qui ne suivent pas ceux des runs, et un lot
qui tombe entre deux runs (`taille_lot=2`).

Les refus qui précèdent toute connexion à la cible (WAL, schéma, révision,
arguments) tournent aussi sur SQLite seul. Les autres exigent un vrai
PostgreSQL (TEST_POSTGRES_URL) et un vrai `migration_user`, créé par
`scripts/provisionner_postgresql.py` ; sans lui, ils sont ignorés avec la
raison."""

import hashlib
import itertools
import logging
import os
import secrets
import sqlite3
import subprocess
from pathlib import Path
from typing import Dict

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

import conftest
from app.data import comptes_postgresql as comptes
from app.data import migration
from app.data.base_donnees import SCHEMA_JOURNAL_MIGRATION, inclure_nom
from app.jobs import migrer_vers_postgresql as outil

postgres = pytest.mark.skipif(not conftest.postgres_actif(), reason=conftest.RAISON_SANS_POSTGRES)

# Jamais contactée : les refus testés avec elle précèdent toute connexion.
URL_INJOIGNABLE = "postgresql+psycopg://migration_user:x@127.0.0.1:1/aucune"
TAILLE_LOT = 2

# -- base SQLite synthétique

COURSES = [
    # id, date, heure_depart (texte UTC naïf), reunion, course, libelle, hippodrome, discipline, distance,
    # allocation, nb_partants, corde, terrain, niveau, finalisee, source
    (1, "2026-12-01", "2026-12-01 13:15:00.000000", 1, 1, "Prix « Été »", "Vincennes", "attele", 2700.0,
     30000.0, 3, "GAUCHE", None, None, 1, "pmu"),
    (2, "2026-12-01", "2026-12-01 13:50:00.250000", 1, 2, 'Prix "tab\tet\\barre"', "Vincennes", "attele",
     2100.0, None, 2, None, "Bon", None, 0, "pmu"),
    (5, "2026-12-02", None, 2, 1, None, "Deauville", "plat", 1600.0, 15000.0, None, None, None, None, 0, "pmu"),
    (10, "2026-12-03", "2026-12-03 18:00:00.000000", 3, 4, "Prix\nsur deux lignes", "Pau", "haies", 3500.0,
     22000.5, 2, "DROITE", "Lourd", "B", 1, "pmu"),
]
CHEVAUX = [(3, "ALPHA", None, None, None), (7, "BÊTA", "F", "2019", "bai"), (8, "GAMMA", None, None, None)]
PARTICIPATIONS = [
    # id, course, cheval, num, age, poids, cote_ref, cote_direct, ref_le, direct_le, rang, incident, inedit,
    # driver, entraineur, brutes
    (1, 1, 3, 1, 5, None, 4.5, 3.2, "2026-12-01 12:00:00.000000", "2026-12-01 13:14:00.000000", 1, None, 0,
     "J. Doe", "X", '{"nom": "ALPHA", "é": "\\u00e9"}'),
    (2, 1, 7, 2, 4, 58.5, 2.0, None, None, None, 2, None, 1, None, None, "{}"),
    (4, 2, 8, 1, 6, None, None, 7.0, None, "2026-12-01 13:49:00.000000", None, "ARRETE", 0, "D", "E", "{}"),
    (9, 10, 3, 3, 7, 61.0, 12.0, 15.5, None, None, 3, None, 0, None, None, "{\"a\": [1, 2]}"),
    (11, 10, 7, 4, 7, None, None, None, None, None, None, "DISTANCE", 0, None, None, "{}"),
]
PERFORMANCES = [
    # id, cheval, participation, date, hippodrome, discipline, allocation, distance, nb, rang, impute,
    # terrain, incident, source
    (2, 3, 1, "2026-11-01", "Vincennes", "attele", 20000.0, 2700.0, 12, 4, 0, None, None, "pmu"),
    (6, 3, None, "2026-10-01", "Enghien", "attele", None, 2150.0, 10, 9, 1, "Bon", None, "pmu"),
    (7, 7, 2, "2026-11-15", "Pau", "haies", 18000.0, 3500.0, 8, None, 0, None, "T", "pmu"),
]
QUARANTAINE = [
    # id, id_origine, cheval, participation, date, hippodrome, discipline, allocation, distance, nb, rang,
    # impute, terrain, incident, source, id_conservee, motif, ecartee_le (révision 0007)
    (1, 5, 3, 1, "2026-10-31", "Vincennes", "attele", 20000.0, 2700.0, 12, 4, 0, None, None, "pmu", 2,
     "doublon_decale", "2026-12-27 09:28:30.123456"),
    (4, 9, 7, None, "2026-11-14", "Pau", None, None, None, None, None, 1, "Lourd", "T", "pmu", None,
     "doublon_decale", "2026-12-27 09:28:31.000000"),
]
COTES = [
    # id, course, participation, num, cible, pris_le, cote_direct, direct_le, cote_ref, ref_le, statut, brut
    (1, 1, 1, 1, 60, "2026-12-01 12:15:03.123456", 3.4, "2026-12-01 12:15:00.000000", 4.5, None, "OK", '{"x": 1}'),
    (3, 1, 1, 1, 30, "2026-12-01 12:45:00.000000", None, None, None, None, "SANS_COTE", None),
    (4, 2, 4, 1, 60, "2026-12-01 12:50:00.000000", 7.5, None, 6.0, "2026-12-01 12:00:00.000000", "OK", "{}"),
]
RUNS = [
    # id, course, cree_le, variante, degradee, manques, installation, modifiees, defaut, terrain_modifie,
    # parametres, combinaisons, horizon, modele_version, donnees_le, en_evaluation, statut, raison
    (1, 1, "2026-12-01 09:00:00.000000", "live", 0, "[]", None, None, None, None, None, "{}", None,
     "inconnue", None, 1, "publie", None),
    (2, 1, "2026-12-01 09:05:00.000000", "rejeu", 1, '["cotes"]', None, None, None, None, None, None, None,
     "inconnue", None, 0, "publie", None),
    (3, 2, "2026-12-01 10:00:00.000000", "app", 0, "[]", "inst-42", 1, 0, None, '{"shrink": 0.5}', None, None,
     "inconnue", None, 1, "publie", None),
    (5, 2, "2026-12-01 11:00:00.000000", "ml", 0, "[]", None, None, None, None, None, None, "h30", "abc123",
     "2026-12-01 12:45:00.000000", 1, "publie", None),
    (8, 5, "2026-12-02 08:00:00.000000", "ml", 0, "[]", None, None, None, None, None, None, "matin", "abc123",
     "2026-12-02 00:00:00.000000", 1, "indisponible", "partants_inconnus"),
    (9, 10, "2026-12-03 07:30:00.000000", "live", 0, "[]", None, None, None, None, None, None, None,
     "inconnue", None, 1, "publie", None),
]
# Les ids de chevaux ne suivent pas ceux des runs ; le run 8 (indisponible) n'en a aucun.
PRONOSTICS_CHEVAUX = [
    # id, run, num, probabilite, cote, top2, top3, top4, value, mise, probabilite_fondamentale
    (10, 1, 1, 0.6, 3.2, 0.8, 0.9, 1.0, 1.1, 2.0, None),
    (11, 1, 2, 0.4, None, None, None, None, None, None, None),
    (1, 2, 1, 0.55, 3.0, 0.7, 0.85, 0.95, None, None, None),
    (2, 2, 2, 0.45, 2.1, 0.6, 0.8, 0.9, 0.9, 0.0, None),
    (3, 3, 1, 1.0, 7.0, None, None, None, None, None, None),
    (4, 5, 1, 0.1 + 0.2, 7.5, None, None, None, None, None, 0.25),
    (20, 9, 3, 0.7, 15.5, None, None, None, 1.3, 1.5, None),
    (21, 9, 4, 0.3, None, None, None, None, None, None, None),
]

COLONNES = {
    "courses": "id, date, heure_depart, numero_reunion, numero_course, libelle, hippodrome, discipline, distance, "
               "allocation, nb_partants, corde, terrain, niveau_estime, finalisee, source",
    "chevaux": "id, nom_normalise, sexe, date_naissance_ou_age_connu, robe",
    "participations": "id, course_id, cheval_id, num_pmu, age_a_la_course, poids, cote_reference, cote_direct, "
                      "cote_reference_le, cote_direct_le, rang_arrivee, incident, inedit, driver, entraineur, "
                      "donnees_brutes",
    "performances_historiques": "id, cheval_id, participation_id, date_course, hippodrome, discipline, allocation, "
                                "distance, nb_participants, rang, rang_impute, terrain, incident, source",
    "performances_historiques_quarantaine": "id, id_origine, cheval_id, participation_id, date_course, hippodrome, "
                                            "discipline, allocation, distance, nb_participants, rang, rang_impute, "
                                            "terrain, incident, source, id_conservee, motif, ecartee_le",
    "cotes_instantanees": "id, course_id, participation_id, num_pmu, cible_minutes, pris_le, cote_direct, "
                          "cote_direct_le, cote_reference, cote_reference_le, statut, brut",
    "prediction_runs": "id, course_id, cree_le, variante, degradee, manques, installation_id, donnees_modifiees, "
                       "reglages_par_defaut, terrain_modifie, parametres, combinaisons, horizon, modele_version, "
                       "donnees_le, en_evaluation, statut, raison_indisponible",
    "prediction_chevaux": "id, run_id, num_pmu, probabilite, cote, top2, top3, top4, value, mise, "
                          "probabilite_fondamentale",
}
DONNEES = {
    "courses": COURSES, "chevaux": CHEVAUX, "participations": PARTICIPATIONS,
    "performances_historiques": PERFORMANCES, "performances_historiques_quarantaine": QUARANTAINE,
    "cotes_instantanees": COTES, "prediction_runs": RUNS,
    "prediction_chevaux": PRONOSTICS_CHEVAUX,
}
ATTENDU = {nom: len(lignes) for nom, lignes in DONNEES.items()}


def creer_source(chemin: Path, sans=()) -> Path:
    """Base SQLite migrée à head (gabarit des tests), remplie en SQL brut
    comme l'a été la production : instants en texte naïf, booléens 0/1."""
    conftest.creer_base_sqlite_migree(chemin)
    with sqlite3.connect(chemin) as connexion:
        for nom, lignes in DONNEES.items():
            if nom in sans:
                continue
            marques = ", ".join("?" * len(lignes[0]))
            connexion.executemany(f"INSERT INTO {nom} ({COLONNES[nom]}) VALUES ({marques})", lignes)
    connexion.close()
    return chemin


def sha256(chemin: Path) -> str:
    return hashlib.sha256(chemin.read_bytes()).hexdigest()


@pytest.fixture
def source(tmp_path) -> Path:
    return creer_source(tmp_path / "source.db")


# -- refus avant toute connexion (SQLite seul suffit)

def test_wal_non_vide_refuse_avec_la_commande_backup(tmp_path, caplog):
    chemin = creer_source(tmp_path / "vivante.db")
    ouverte = sqlite3.connect(chemin)
    try:
        ouverte.execute("PRAGMA journal_mode=WAL")
        ouverte.execute("PRAGMA wal_autocheckpoint=0")
        ouverte.execute("UPDATE chevaux SET robe = 'alezan' WHERE id = 3")
        ouverte.commit()
        assert (tmp_path / "vivante.db-wal").stat().st_size > 0
        assert outil.migrer(chemin, URL_INJOIGNABLE) == outil.CODE_REFUS
    finally:
        ouverte.close()
    assert '.backup copie.db' in caplog.text


@pytest.mark.parametrize("alteration, attendu", [
    ("ALTER TABLE chevaux DROP COLUMN robe", "chevaux.robe absente de la source"),
    ("ALTER TABLE courses ADD COLUMN bonus TEXT", "courses.bonus en trop dans la source"),
    ("UPDATE alembic_version SET version_num = '9999_inconnue'", "révision 9999_inconnue inconnue"),
    ("DROP TABLE alembic_version", "pas de table alembic_version"),
])
def test_schema_different_refuse_en_nommant_table_et_colonne(source, caplog, alteration, attendu):
    with sqlite3.connect(source) as connexion:
        connexion.execute(alteration)
    connexion.close()
    avant = sha256(source)
    assert outil.migrer(source, URL_INJOIGNABLE) == outil.CODE_REFUS
    assert attendu in caplog.text
    assert sha256(source) == avant


def test_revision_0001_acceptee(source):
    with sqlite3.connect(source) as connexion:
        connexion.execute("UPDATE alembic_version SET version_num = '0001_baseline'")
    connexion.close()
    moteur = outil.moteur_source(source)
    try:
        with moteur.connect() as cs:
            assert outil.verifier_source(cs) == "0001_baseline"
    finally:
        moteur.dispose()


def test_source_ni_ecrite_ni_accompagnee_de_fichiers(source):
    avant = sha256(source)
    moteur = outil.moteur_source(source)
    try:
        with moteur.connect() as cs:
            outil.verifier_source(cs)
            assert cs.execute(text("SELECT count(*) FROM courses")).scalar() == len(COURSES)
            with pytest.raises(Exception):
                cs.execute(text("INSERT INTO chevaux (id, nom_normalise) VALUES (99, 'X')"))
    finally:
        moteur.dispose()
    assert sha256(source) == avant
    assert sorted(p.name for p in source.parent.iterdir()) == ["source.db"]


def test_arguments(monkeypatch, source):
    monkeypatch.delenv(comptes.VARIABLE_URL_MIGRATION, raising=False)
    assert outil.main(["--source", str(source)]) == outil.CODE_REFUS
    with pytest.raises(SystemExit) as sortie:
        outil.main(["--source", str(source), "--taille-lot", str(outil.TAILLE_LOT_MAX + 1)])
    assert sortie.value.code == 2


def test_journal_de_retour_arriere_non_vide_refuse(source, caplog):
    (source.parent / "source.db-journal").write_bytes(b"transaction inachevee")
    assert outil.migrer(source, URL_INJOIGNABLE) == outil.CODE_REFUS
    assert "source.db-journal n'est pas vide" in caplog.text
    assert '.backup copie.db' in caplog.text


@pytest.mark.parametrize("url", [
    "postgresql://migration_user:mdp_tres_secret@127.0.0.1:1/aucune",
    "postgresql+psycopg2://migration_user:mdp_tres_secret@127.0.0.1:1/aucune",
    "sqlite:///mdp_tres_secret.db",
])
def test_pilote_autre_que_psycopg_refuse_sans_citer_l_url(source, caplog, url):
    assert outil.migrer(source, url) == outil.CODE_REFUS
    assert "postgresql+psycopg://" in caplog.text
    assert "mdp_tres_secret" not in caplog.text
    assert "Source " not in caplog.text  # refus avant même de lire la source


def test_message_des_erreurs_de_l_outil_garde_inconnues_reduites_au_type():
    assert outil._message_sans_secret(outil.ErreurOutil("courses : 1 lignes insérées sur 2")) == (
        "courses : 1 lignes insérées sur 2")
    assert outil._message_sans_secret(ValueError("valeur SECRETE")) == "ValueError"


def test_agregats_independants_de_l_ordre_sql(tmp_path):
    """Deux sources aux mêmes données, insérées dans l'ordre inverse : les
    groupes se comparent comme dictionnaires, triés en Python."""
    a = creer_source(tmp_path / "a.db")
    b = tmp_path / "b.db"
    conftest.creer_base_sqlite_migree(b)
    with sqlite3.connect(b) as connexion:
        for nom, lignes in DONNEES.items():
            marques = ", ".join("?" * len(lignes[0]))
            connexion.executemany(f"INSERT INTO {nom} ({COLONNES[nom]}) VALUES ({marques})", reversed(lignes))
    connexion.close()
    ma, mb = outil.moteur_source(a), outil.moteur_source(b)
    try:
        with ma.connect() as ca, mb.connect() as cb:
            controles = outil.agregats(ca, cb)
    finally:
        ma.dispose()
        mb.dispose()
    assert all(c.ok for c in controles), [c.ligne() for c in controles]
    assert outil._trie({(120,): 1, (None,): 2, (30,): 3, ("b",): 4}) == [
        ((None,), 2), ((30,), 3), ((120,), 1), (("b",), 4)]


def test_journal_exclu_d_alembic():
    assert not inclure_nom(SCHEMA_JOURNAL_MIGRATION, "schema", {})
    assert not inclure_nom("journal_import", "table", {"schema_name": SCHEMA_JOURNAL_MIGRATION})
    assert inclure_nom("courses", "schema", {})
    assert inclure_nom("courses", "table", {"schema_name": "courses"})


def test_normalisation_identique_des_deux_cotes():
    from datetime import date, datetime, timedelta, timezone
    from app.data.models import Participation

    table = Participation.__table__
    poids, rang = table.c.poids, table.c.rang_arrivee
    assert outil.convertir(rang, 3.0) == 3 and isinstance(outil.convertir(rang, 3.0), int)
    assert isinstance(outil.convertir(poids, 58), float)
    paris = datetime(2026, 12, 1, 14, 0, tzinfo=timezone(timedelta(hours=1)))
    assert outil.jeton(paris) == outil.jeton(datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc))
    assert outil.jeton(date(2026, 12, 1)) == "2026-12-01"
    assert outil.jeton(0.1 + 0.2) == "0.30000000000000004"
    assert outil.jeton(True) is True and outil.jeton(1) == 1


# -- PostgreSQL : vrai migration_user

def _urls(fichier: Path) -> Dict[str, str]:
    trouvees = {}
    for ligne in fichier.read_text(encoding="utf-8").splitlines():
        nom, _sep, valeur = ligne.partition("=")
        if nom.startswith(comptes.PREFIXE_VARIABLE_URL):
            trouvees[nom[len(comptes.PREFIXE_VARIABLE_URL):]] = valeur
    return trouvees


@pytest.fixture(scope="module")
def identifiants(tmp_path_factory) -> Dict[str, str]:
    """Serveur provisionné (rôles et six utilisateurs LOGIN, mots de passe
    dans un fichier ignoré par git d'un dépôt temporaire) ; rend les URL par
    clé (MIGRATION, API…). Aucune n'est jamais affichée."""
    if not conftest.postgres_actif():
        pytest.skip(conftest.RAISON_SANS_POSTGRES)
    depot = tmp_path_factory.mktemp("depot_7_2b3")
    subprocess.run(["git", "init", "-q", str(depot)], check=True)
    (depot / ".gitignore").write_text(".env.*\n", encoding="utf-8")
    fichier = depot / ".env.postgresql"
    base = f"{conftest.PREFIXE_BASES}b3_provisionnement"
    url = make_url(conftest.URL_POSTGRES_TEST)
    conftest._charger_provisionnement().provisionner(
        conftest.URL_POSTGRES_TEST, fichier, url.host, url.port or 5432, base)
    yield _urls(fichier)
    conftest.supprimer_base_postgres(base)


def _url_pour(identifiants: Dict[str, str], cle: str, base: str) -> str:
    return make_url(identifiants[cle]).set(database=base).render_as_string(hide_password=False)


class Cible(tuple):
    """(nom, URL de migration_user) ; repr sans mot de passe (rapport pytest)."""

    def __repr__(self):
        return f"Cible({self[0]!r}, <url masquée>)"


@pytest.fixture
def cible(identifiants):
    """Base neuve à head (propriétaire role_proprietaire) : (nom, URL de
    migration_user)."""
    nom = make_url(conftest.creer_base_postgres()).database
    return Cible((nom, _url_pour(identifiants, "MIGRATION", nom)))


def admin(nom: str):
    return create_engine(conftest.url_base_postgres(nom))


def compter(nom: str) -> Dict[str, int]:
    moteur = admin(nom)
    try:
        with moteur.connect() as connexion:
            return {t: connexion.execute(text(f"SELECT count(*) FROM courses.{t}")).scalar() for t in outil.ORDRE}
    finally:
        moteur.dispose()


def journal(nom: str):
    moteur = admin(nom)
    try:
        with moteur.connect() as connexion:
            if not connexion.execute(text("SELECT to_regclass(:j) IS NOT NULL"), {"j": outil.JOURNAL}).scalar():
                return None
            return {r[0]: (r[1], r[2], r[3]) for r in connexion.execute(text(
                f"SELECT nom_table, dernier_id, lignes_copiees, statut FROM {outil.JOURNAL}"))}
    finally:
        moteur.dispose()


def executer_admin(nom: str, requete: str, **parametres) -> None:
    moteur = admin(nom)
    try:
        with moteur.begin() as connexion:
            connexion.execute(text(requete), parametres)
    finally:
        moteur.dispose()


@postgres
def test_copie_complete_puis_controles(source, cible, capsys):
    nom, url = cible
    avant = sha256(source)
    assert outil.migrer(source, url, taille_lot=TAILLE_LOT) == outil.CODE_OK
    rapport = capsys.readouterr().out
    assert "ECHEC" not in rapport
    for controle in ("courses.empreinte", "agregat.somme_probabilite_par_variante", "prediction_runs.structure",
                     "structure.contraintes_validees", "prediction_chevaux.sequence", "source.empreinte_inchangee",
                     "performances_historiques_quarantaine.empreinte",
                     "performances_historiques_quarantaine.structure"):
        assert f"OK    {controle}" in rapport
    assert compter(nom) == ATTENDU
    assert all(statut == outil.TERMINE for _d, _n, statut in journal(nom).values())
    assert journal(nom)["prediction_runs"][:2] == (9, len(RUNS))
    assert sha256(source) == avant
    assert sorted(p.name for p in source.parent.iterdir()) == ["source.db"]
    # Valeurs relues : instants UTC conscients, booléens, dates.
    moteur = admin(nom)
    try:
        with moteur.connect() as connexion:
            heure, finalisee = connexion.execute(text(
                "SELECT heure_depart AT TIME ZONE 'UTC', finalisee FROM courses.courses WHERE id = 2")).one()
            assert (heure.isoformat(), finalisee) == ("2026-12-01T13:50:00.250000", False)
            assert connexion.execute(text(
                "SELECT donnees_modifiees FROM courses.prediction_runs WHERE id = 1")).scalar() is None
    finally:
        moteur.dispose()


@postgres
@pytest.mark.parametrize("table_coupee, apres_n_lots, attendu_journal", [
    ("participations", 1, ("participations", 2, 2)),
    ("prediction_runs", 2, ("prediction_runs", 5, 4)),
])
def test_interruption_puis_reprise_sans_doublon(source, cible, table_coupee, apres_n_lots, attendu_journal):
    nom, url = cible
    lots = itertools.count(1)

    def panne(table, _dernier):
        if table == table_coupee and next(lots) == apres_n_lots:
            raise RuntimeError("panne injectée")

    assert outil.migrer(source, url, taille_lot=TAILLE_LOT, apres_lot=panne) == outil.CODE_ECHEC
    etat = journal(nom)
    table, dernier_id, lignes = attendu_journal
    assert etat[table][:2] == (dernier_id, lignes)
    assert compter(nom)[table] == lignes
    if table == "prediction_runs":
        # Les chevaux des runs 1 à 5, tous, et rien d'autre.
        assert compter(nom)["prediction_chevaux"] == sum(1 for c in PRONOSTICS_CHEVAUX if c[1] <= 5)
    assert outil.migrer(source, url, taille_lot=TAILLE_LOT) == outil.CODE_OK
    assert compter(nom) == ATTENDU


@postgres
def test_relance_apres_succes_controles_seulement(source, cible, caplog):
    nom, url = cible
    assert outil.migrer(source, url, taille_lot=TAILLE_LOT) == outil.CODE_OK
    etat = journal(nom)
    caplog.set_level(logging.INFO, logger="migrer_vers_postgresql")
    caplog.clear()
    assert outil.migrer(source, url, taille_lot=TAILLE_LOT) == outil.CODE_OK
    assert "déjà copiées : contrôles seulement" in caplog.text
    assert "ids " not in caplog.text
    assert compter(nom) == ATTENDU
    assert {t: e[:2] for t, e in journal(nom).items()} == {t: e[:2] for t, e in etat.items()}


@postgres
def test_cible_non_vide_sans_journal_refusee(source, cible):
    nom, url = cible
    executer_admin(nom, "INSERT INTO courses.courses (id, date, hippodrome, discipline, finalisee, source) "
                        "VALUES (500, '2026-01-01', 'X', 'plat', false, 'pmu')")
    assert outil.migrer(source, url) == outil.CODE_REFUS
    assert journal(nom) is None
    assert compter(nom)["courses"] == 1


@postgres
def test_autre_source_refusee(source, cible, tmp_path):
    nom, url = cible
    assert outil.migrer(source, url, taille_lot=TAILLE_LOT, apres_lot=_panne_au_premier_lot) == outil.CODE_ECHEC
    avant = compter(nom)
    (tmp_path / "autre").mkdir()
    autre = creer_source(tmp_path / "autre" / "source.db")
    with sqlite3.connect(autre) as connexion:
        connexion.execute("UPDATE chevaux SET robe = 'gris' WHERE id = 3")
    connexion.close()
    assert outil.migrer(autre, url) == outil.CODE_REFUS
    assert outil.migrer(autre, url, verifier_seulement=True) == outil.CODE_REFUS
    assert compter(nom) == avant


def _panne_au_premier_lot(_table, _dernier):
    raise RuntimeError("panne injectée")


@postgres
def test_compte_super_utilisateur_refuse(source, cible):
    nom, _url = cible
    assert outil.migrer(source, conftest.url_base_postgres(nom)) == outil.CODE_REFUS
    assert journal(nom) is None


@postgres
def test_compte_de_service_refuse(source, cible, identifiants):
    nom, _url = cible
    assert outil.migrer(source, _url_pour(identifiants, "API", nom)) == outil.CODE_REFUS
    assert journal(nom) is None


@postgres
def test_cible_pas_a_head_refusee(source, identifiants, caplog):
    nom = f"{conftest.PREFIXE_BASES}b3_retard"
    conftest.supprimer_base_postgres(nom)
    conftest.creer_base_vide_postgres(nom)
    conftest._bases_postgres.append(nom)
    url = _url_pour(identifiants, "MIGRATION", nom)
    command.upgrade(migration.config_alembic(url), "0004_instants_timestamptz")
    assert outil.migrer(source, url) == outil.CODE_REFUS
    assert migration.revision_head() in caplog.text
    assert journal(nom) is None


@postgres
def test_ecrivain_actif_refuse(source, cible, identifiants, caplog):
    nom, url = cible
    service = create_engine(_url_pour(identifiants, "COTES", nom))
    try:
        with service.connect() as connexion:
            connexion.execute(text("SELECT 1"))
            assert outil.migrer(source, url) == outil.CODE_REFUS
    finally:
        service.dispose()
    assert "cotes_user" in caplog.text
    assert journal(nom) is None


@postgres
def test_valeur_trop_longue_refusee_avant_copie(source, cible, caplog):
    nom, url = cible
    with sqlite3.connect(source) as connexion:
        connexion.execute("UPDATE participations SET incident = ? WHERE id = 4", ("SECRET_" + "X" * 58,))
    connexion.close()
    assert outil.migrer(source, url) == outil.CODE_REFUS
    assert "participations.incident : 1 ligne(s) plus longues que varchar(64)" in caplog.text
    assert "SECRET_" not in caplog.text
    assert journal(nom) is None


@postgres
def test_code_incident_pmu_le_plus_long_copie(source, cible):
    """Révision 0006 : les codes PMU de 35 caractères vus en production passent."""
    nom, url = cible
    code = "DISQUALIFIE_POUR_ALLURE_IRREGULIERE"
    with sqlite3.connect(source) as connexion:
        connexion.execute("UPDATE participations SET incident = ? WHERE id = 4", (code,))
        connexion.execute("UPDATE performances_historiques SET incident = ? WHERE id = (SELECT min(id) FROM performances_historiques)", (code,))
    connexion.close()
    assert outil.migrer(source, url) == outil.CODE_OK
    moteur = admin(nom)
    try:
        with moteur.connect() as connexion:
            assert connexion.execute(text("SELECT incident FROM courses.participations WHERE id = 4")).scalar() == code
            assert connexion.execute(text("SELECT count(*) FROM courses.performances_historiques "
                                          "WHERE incident = :c"), {"c": code}).scalar() == 1
    finally:
        moteur.dispose()


@postgres
def test_cible_alteree_detectee_par_verifier(source, cible, capsys):
    nom, url = cible
    assert outil.migrer(source, url) == outil.CODE_OK
    executer_admin(nom, "UPDATE courses.courses SET libelle = 'modifié' WHERE id = 5")
    capsys.readouterr()
    assert outil.migrer(source, url, verifier_seulement=True) == outil.CODE_ECHEC
    rapport = capsys.readouterr().out
    assert "ECHEC courses.empreinte" in rapport and "premier écart à l'id 5" in rapport
    assert "OK    courses.lignes" in rapport
    assert "modifié" not in rapport


@postgres
def test_apres_copie_un_service_insere_a_max_plus_un(source, cible, identifiants):
    nom, url = cible
    assert outil.migrer(source, url) == outil.CODE_OK
    ingestion = create_engine(_url_pour(identifiants, "INGESTION", nom))
    try:
        with ingestion.begin() as connexion:
            nouvel_id = connexion.execute(text(
                "INSERT INTO courses.courses (date, hippodrome, discipline, finalisee, source) "
                "VALUES ('2026-12-27', 'Cagnes', 'plat', false, 'pmu') RETURNING id")).scalar()
            cheval = connexion.execute(text(
                "INSERT INTO courses.chevaux (nom_normalise) VALUES ('DELTA') RETURNING id")).scalar()
    finally:
        ingestion.dispose()
    assert (nouvel_id, cheval) == (max(c[0] for c in COURSES) + 1, max(c[0] for c in CHEVAUX) + 1)


@postgres
def test_table_vide_sequence_non_appelee(tmp_path, cible):
    nom, url = cible
    source = creer_source(tmp_path / "sans_cotes.db", sans=("cotes_instantanees",))
    assert outil.migrer(source, url) == outil.CODE_OK
    moteur = admin(nom)
    try:
        with moteur.connect() as connexion:
            assert connexion.execute(text(
                "SELECT last_value, is_called FROM courses.cotes_instantanees_id_seq")).one() == (1, False)
    finally:
        moteur.dispose()


# -- refus et échecs supplémentaires (revue de 7.2-B3)

@postgres
def test_caractere_nul_refuse_avant_copie(source, cible, caplog):
    nom, url = cible
    with sqlite3.connect(source) as connexion:
        connexion.execute("UPDATE chevaux SET robe = ? WHERE id = 7", ("SECRET\x00bai",))
    connexion.close()
    assert outil.migrer(source, url) == outil.CODE_REFUS
    assert "chevaux.robe : 1 ligne(s) avec un caractère NUL" in caplog.text
    assert "SECRET" not in caplog.text
    assert journal(nom) is None


@postgres
def test_lignes_ecrites_hors_de_l_outil_refusees_a_la_relance(source, cible, caplog):
    nom, url = cible
    assert outil.migrer(source, url, taille_lot=TAILLE_LOT, apres_lot=_panne_au_premier_lot) == outil.CODE_ECHEC
    executer_admin(nom, "INSERT INTO courses.courses (id, date, hippodrome, discipline, finalisee, source) "
                        "VALUES (500, '2026-01-01', 'X', 'plat', false, 'pmu')")
    avant, etat = compter(nom), journal(nom)
    assert outil.migrer(source, url, taille_lot=TAILLE_LOT) == outil.CODE_REFUS
    assert "lignes écrites hors de l'outil : courses (journal 2, table 3)" in caplog.text
    assert compter(nom) == avant and journal(nom) == etat


@postgres
def test_journal_sans_ligne_pour_une_table_refuse(source, cible, caplog):
    nom, url = cible
    assert outil.migrer(source, url, taille_lot=TAILLE_LOT, apres_lot=_panne_au_premier_lot) == outil.CODE_ECHEC
    executer_admin(nom, f"DELETE FROM {outil.JOURNAL} WHERE nom_table = 'cotes_instantanees'")
    avant = compter(nom)
    assert outil.migrer(source, url, taille_lot=TAILLE_LOT) == outil.CODE_REFUS
    assert "incomplet, aucune ligne pour cotes_instantanees" in caplog.text
    assert "KeyError" not in caplog.text
    assert compter(nom) == avant


@postgres
def test_verrou_pris_par_une_autre_session_refuse(source, cible, caplog):
    nom, url = cible
    moteur = admin(nom)
    try:
        with moteur.connect() as autre:
            assert autre.execute(text("SELECT pg_try_advisory_lock(:v)"), {"v": outil.VERROU}).scalar()
            assert outil.migrer(source, url) == outil.CODE_REFUS
    finally:
        moteur.dispose()
    assert "verrou consultatif" in caplog.text
    assert journal(nom) is None


@postgres
def test_autre_session_de_migration_user_refusee(source, cible, caplog):
    """L'api migre avec migration_user à son démarrage : une autre session
    de ce compte est un écrivain actif."""
    nom, url = cible
    api = create_engine(url)
    try:
        with api.connect() as connexion:
            connexion.execute(text("SELECT 1"))
            assert outil.migrer(source, url) == outil.CODE_REFUS
    finally:
        api.dispose()
    assert "autre(s) session(s) ouverte(s) par migration_user" in caplog.text
    assert journal(nom) is None


@postgres
def test_compte_bypassrls_refuse(source, cible, caplog):
    nom, _url = cible
    role = f"test72b3_bypass_{os.getpid()}"
    mot_de_passe = secrets.token_hex(16)
    moteur = create_engine(conftest.URL_POSTGRES_TEST, isolation_level="AUTOCOMMIT")
    try:
        with moteur.connect() as connexion:
            connexion.execute(text(f'DROP ROLE IF EXISTS "{role}"'))
            connexion.execute(text(f"CREATE ROLE \"{role}\" LOGIN BYPASSRLS PASSWORD '{mot_de_passe}'"))
            connexion.execute(text(f'GRANT CONNECT ON DATABASE "{nom}" TO "{role}"'))
        url = make_url(conftest.url_base_postgres(nom)).set(username=role, password=mot_de_passe)
        assert outil.migrer(source, url.render_as_string(hide_password=False)) == outil.CODE_REFUS
    finally:
        with moteur.connect() as connexion:
            connexion.execute(text(f'REVOKE CONNECT ON DATABASE "{nom}" FROM "{role}"'))
            connexion.execute(text(f'DROP ROLE IF EXISTS "{role}"'))
        moteur.dispose()
    assert f"{role} a l'attribut BYPASSRLS" in caplog.text
    assert mot_de_passe not in caplog.text
    assert journal(nom) is None


@postgres
def test_orphelins_de_la_source_refuses_avant_copie(source, cible, caplog):
    nom, url = cible
    with sqlite3.connect(source) as connexion:
        connexion.execute("INSERT INTO prediction_chevaux (id, run_id, num_pmu, probabilite) VALUES (99, 999, 1, 0.5)")
        connexion.execute("UPDATE performances_historiques SET participation_id = 555 WHERE id = 6")
    connexion.close()
    assert outil.migrer(source, url) == outil.CODE_REFUS
    assert "performances_historiques -> participations : 1 ligne(s) sans parent" in caplog.text
    assert "prediction_chevaux -> prediction_runs : 1 ligne(s) sans parent" in caplog.text
    assert journal(nom) is None
    assert sorted(p.name for p in source.parent.iterdir()) == ["source.db"]


@postgres
def test_erreur_postgresql_pendant_un_lot_sans_la_valeur(source, cible, caplog):
    """Valeur refusée par une contrainte CHECK de la cible (SQLite l'ignore
    ici) : code 1, SQLSTATE journalisé, jamais la valeur."""
    nom, url = cible
    with sqlite3.connect(source) as connexion:
        connexion.execute("PRAGMA ignore_check_constraints = ON")
        connexion.execute("UPDATE prediction_runs SET statut = 'SECRETSTATUT' WHERE id = 3")
    connexion.close()
    assert outil.migrer(source, url, taille_lot=TAILLE_LOT) == outil.CODE_ECHEC
    assert "SQLSTATE 23514" in caplog.text
    assert "contrainte ck_prediction_runs_statut" in caplog.text
    assert "SECRETSTATUT" not in caplog.text
    etat = journal(nom)
    assert etat["cotes_instantanees"][2] == outil.TERMINE
    assert etat["prediction_runs"][:2] == (2, 2)  # le lot des runs 3 et 5 annulé en entier
    assert compter(nom)["prediction_runs"] == 2


@postgres
@pytest.mark.parametrize("alteration, ligne", [
    ("DROP INDEX courses.uq_prediction_runs_ml_version",
     "ECHEC prediction_runs.structure : manque index uq_prediction_runs_ml_version"),
    ("SELECT setval('courses.courses_id_seq', 1)", "ECHEC courses.sequence"),
])
def test_verifier_detecte_structure_et_sequence(source, cible, capsys, alteration, ligne):
    nom, url = cible
    assert outil.migrer(source, url) == outil.CODE_OK
    executer_admin(nom, alteration)
    capsys.readouterr()
    assert outil.migrer(source, url, verifier_seulement=True) == outil.CODE_ECHEC
    rapport = capsys.readouterr().out
    assert ligne in rapport
    assert sum(l.startswith("ECHEC") for l in rapport.splitlines()) == 1
