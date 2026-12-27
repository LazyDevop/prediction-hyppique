"""Job `corriger_dates_historique` : simulation, application, relance.

Une ligne de la matrice I/O de la spec (_bmad-output/implementation-artifacts/
spec-fix-dates-civiles-paris.md) par test, sur SQLite et, avec
TEST_POSTGRES_URL, sur PostgreSQL (`repository_migre`). Base de départ : un
cheval, trois courses, et cinq lignes d'historique : deux correctes, un
doublon décalé (son jumeau du lendemain existe, rang différent), une ligne
décalée seule, une invérifiable. Les conflits (contenu différent, plusieurs
jumeaux, chaîne) ont leurs propres tests, en base quand le cas peut y exister,
sinon sur le classement seul (`classer`)."""

import os
from datetime import date

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

import conftest
from app.data import comptes_postgresql, migration
from app.data.base_donnees import creer_moteur, est_sqlite
from app.data.models import (
    Cheval, Course, Participation, PerformanceHistorique, PerformanceHistoriqueQuarantaine,
)
from app.jobs import corriger_dates_historique as job

postgres = pytest.mark.skipif(not conftest.postgres_actif(), reason=conftest.RAISON_SANS_POSTGRES)
sqlite_seul = pytest.mark.skipif(conftest.postgres_actif(), reason="sauvegarde de fichier propre à SQLite")

# id course: (date, hippodrome, discipline, distance)
COURSES = {
    1: (date(2026, 1, 15), "Vincennes", "attele", 2700.0),
    2: (date(2026, 1, 20), "Vincennes", "attele", 2700.0),
    3: (date(2026, 2, 10), "Pau", "haies", 3500.0),
}
# id ligne: (date, hippodrome, discipline, distance, rang)
LIGNES = {
    10: (date(2026, 1, 15), "Vincennes", "attele", 2700.0, 1),  # correcte
    11: (date(2026, 1, 19), "Vincennes", "attele", 2700.0, 2),  # décalée, jumeau 12 -> quarantaine
    12: (date(2026, 1, 20), "Vincennes", "attele", 2700.0, 3),  # correcte (gardée), rang différent
    13: (date(2026, 2, 9), "Pau", "haies", None, 4),            # décalée seule -> 2026-02-10
    14: (date(2025, 6, 1), "Enghien", "attele", 2150.0, 5),     # invérifiable
}


def ajouter(repository, courses=None, lignes=None, cheval=1):
    with Session(repository.engine) as session:
        if session.get(Cheval, cheval) is None:
            session.add(Cheval(id=cheval, nom_normalise=f"CHEVAL {cheval}"))
        for id_, (jour, hippodrome, discipline, distance) in (courses or {}).items():
            session.add(Course(id=id_, date=jour, numero_reunion=id_, numero_course=1, hippodrome=hippodrome,
                               discipline=discipline, distance=distance, finalisee=True, source="pmu"))
        session.flush()
        for id_ in (courses or {}):
            session.add(Participation(id=id_, course_id=id_, cheval_id=cheval, num_pmu=1))
        session.flush()
        for id_, (jour, hippodrome, discipline, distance, rang) in (lignes or {}).items():
            session.add(PerformanceHistorique(
                id=id_, cheval_id=cheval, participation_id=None, date_course=jour, hippodrome=hippodrome,
                discipline=discipline, distance=distance, rang=rang, nb_participants=10, rang_impute=id_ == 11,
                incident="D" if id_ == 11 else None, source="pmu"))
        session.commit()
    if not est_sqlite(repository.engine):
        # Ids posés à la main : séquences recalées, comme après une vraie ingestion.
        with repository.engine.begin() as connexion:
            for table in ("courses", "chevaux", "participations", "performances_historiques"):
                connexion.execute(text(f"SELECT setval(pg_get_serial_sequence('courses.{table}', 'id'), "
                                       f"(SELECT max(id) FROM courses.{table}))"))


@pytest.fixture
def vide(tmp_path):
    repository = conftest.repository_migre(tmp_path / "hippique.db")
    yield repository
    repository.engine.dispose()


@pytest.fixture
def repository(vide):
    ajouter(vide, COURSES, LIGNES)
    return vide


def etat(repository):
    with Session(repository.engine) as session:
        lignes = {p.id: (p.date_course, p.hippodrome) for p in session.query(PerformanceHistorique)}
        quarantaine = [(q.id_origine, q.id_conservee, q.motif, q.date_course, q.hippodrome, q.rang, q.rang_impute,
                        q.incident, q.distance, q.discipline, q.ecartee_le.tzinfo is not None)
                       for q in session.query(PerformanceHistoriqueQuarantaine)]
    return lignes, quarantaine


def sauvegardes(repository):
    if not est_sqlite(repository.engine):
        return []
    base = migration.chemin_base_sqlite(str(repository.engine.url))
    return sorted(p.name for p in base.parent.glob(f"{base.name}.*.bak"))


# -- simulation, application, relance

def test_simulation_compte_sans_rien_ecrire(repository):
    avant = etat(repository)
    bilan = job.corriger(repository)
    assert (bilan.lignes, bilan.correctes, bilan.a_corriger, bilan.doublons, bilan.redatees, len(bilan.conflits),
            bilan.inverifiables, bilan.doublons_ecarts) == (5, 2, 2, 1, 1, 0, 1, 1)
    assert [(d.id, d.jumeau_id, d.doublon) for d in bilan.decalages] == [(11, 12, True), (13, None, False)]
    assert bilan.par_annee[2026]["doublons"] == 1 and bilan.par_annee[2026]["a_redater"] == 1
    assert bilan.par_annee[2025]["inverifiables"] == 1 and bilan.par_annee[2026]["lignes"] == 4
    assert not bilan.applique
    assert etat(repository) == avant
    assert sauvegardes(repository) == []
    texte = job.rapport(bilan)
    assert "simulation, rien n'est écrit" in texte
    assert ("id 11, cheval 1, Vincennes, 2026-01-19 -> quarantaine (ligne gardée 12), rang ou partants différents"
            in texte)
    assert "id 13, cheval 1, Pau, 2026-02-09 -> redatée au 2026-02-10" in texte
    assert "dont rang ou nombre de partants différents du jumeau (information) : 1" in texte
    assert "2026 : 4 / 2 / 1 / 1 / 0 / 0" in texte


def test_appliquer_redate_met_en_quarantaine_et_garde_toutes_les_lignes(repository):
    bilan = job.corriger(repository, appliquer_correction=True)
    assert bilan.applique and (bilan.doublons, bilan.redatees) == (1, 1)
    lignes, quarantaine = etat(repository)
    assert lignes == {10: LIGNES[10][:2], 12: LIGNES[12][:2], 13: (date(2026, 2, 10), "Pau"), 14: LIGNES[14][:2]}
    # Copie fidèle de la ligne 11, avec la ligne gardée et l'instant (UTC conscient).
    assert quarantaine == [(11, 12, "doublon_decale", date(2026, 1, 19), "Vincennes", 2, True, "D", 2700.0,
                            "attele", True)]
    assert len(lignes) + len(quarantaine) == len(LIGNES)
    if est_sqlite(repository.engine):
        assert len(sauvegardes(repository)) == 1
        assert bilan.sauvegarde and "avant-correction-dates-" in bilan.sauvegarde
    else:
        assert bilan.sauvegarde is None


def test_relance_ne_trouve_rien_et_n_ecrit_rien(repository):
    job.corriger(repository, appliquer_correction=True)
    apres = etat(repository)
    nb_sauvegardes = len(sauvegardes(repository))
    bilan = job.corriger(repository, appliquer_correction=True)
    assert (bilan.a_corriger, bilan.inverifiables, len(bilan.conflits)) == (0, 1, 0)
    assert "rien à corriger, rien n'est écrit" in job.rapport(bilan)
    assert etat(repository) == apres
    assert len(sauvegardes(repository)) == nb_sauvegardes


def test_doublon_jamais_redate_en_violation_d_unicite(repository):
    """Le jumeau du lendemain existe : la ligne décalée part en quarantaine,
    elle n'est jamais mise à jour vers (cheval, J+1, hippodrome) déjà pris."""
    job.corriger(repository, appliquer_correction=True)
    lignes, _ = etat(repository)
    assert sorted(v for v in lignes.values() if v[1] == "Vincennes") == [LIGNES[10][:2], LIGNES[12][:2]]


def test_incoherence_annule_tout(repository, monkeypatch):
    """Une ligne modifiée entre l'analyse et l'écriture : erreur, transaction
    annulée, rien d'écrit (même pas la quarantaine)."""
    avant = etat(repository)
    analyser = job.analyser

    def analyser_perime(connexion):
        bilan = analyser(connexion)
        for d in bilan.decalages:
            if not d.doublon:
                d.date_course = date(2020, 1, 1)
        return bilan

    monkeypatch.setattr(job, "analyser", analyser_perime)
    with pytest.raises(job.CorrectionRefusee, match="Ligne 13"):
        job.corriger(repository, appliquer_correction=True)
    assert etat(repository) == avant


def test_verification_avant_validation_annule_tout(repository, monkeypatch):
    """Si la nouvelle analyse avant validation ne donne pas l'état attendu
    (ici : une ligne encore à corriger), tout est annulé."""
    avant = etat(repository)
    analyser = job.analyser
    appels = []

    def analyser_trompeur(connexion):
        appels.append(1)
        bilan = analyser(connexion)
        if len(appels) == 1:
            bilan.correctes -= 1  # l'état final ne concordera pas
        return bilan

    monkeypatch.setattr(job, "analyser", analyser_trompeur)
    with pytest.raises(job.CorrectionRefusee, match="correctes"):
        job.corriger(repository, appliquer_correction=True)
    assert etat(repository) == avant


def test_main_simulation_puis_application(repository, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", repository.engine.url.render_as_string(hide_password=False))
    assert job.main([]) == job.CODE_OK
    assert "doublons (un jumeau le lendemain) -> quarantaine : 1" in capsys.readouterr().out
    assert job.main(["--appliquer"]) == job.CODE_OK
    assert "correction appliquée" in capsys.readouterr().out
    assert job.main(["--appliquer"]) == job.CODE_OK
    assert "décalage prouvé à corriger (même course le lendemain) : 0" in capsys.readouterr().out


def test_main_refus_code_1_base_inchangee(repository, monkeypatch, caplog, capsys):
    monkeypatch.setenv("DATABASE_URL", repository.engine.url.render_as_string(hide_password=False))
    avant = etat(repository)

    def refus(_connexion, _bilan):
        raise job.CorrectionRefusee("refus injecté")

    monkeypatch.setattr(job, "appliquer", refus)
    assert job.main(["--appliquer"]) == job.CODE_ECHEC
    assert "refus injecté" in caplog.text and "base inchangée (transaction annulée)" in caplog.text
    if est_sqlite(repository.engine):
        # La sauvegarde a été écrite : jamais « rien n'a été écrit ».
        (nom,) = sauvegardes(repository)
        assert "sauvegarde conservée" in caplog.text and nom in caplog.text
        assert "rien n'a été écrit" not in caplog.text
    else:
        assert "rien n'a été écrit" in caplog.text
    # Le rapport de l'analyse est affiché, marqué comme non appliqué.
    sortie = capsys.readouterr().out
    assert "correction refusée ou en échec, base inchangée" in sortie
    assert "doublons (un jumeau le lendemain) -> quarantaine : 1" in sortie
    assert etat(repository) == avant


# -- conflits : contenu différent, plusieurs jumeaux, chaîne

def test_course_du_lendemain_d_une_autre_distance_conflit(vide):
    ajouter(vide, {1: (date(2026, 3, 2), "Pau", "plat", 1600.0)},
            {20: (date(2026, 3, 1), "Pau", "plat", 2400.0, 1)})
    avant = etat(vide)
    bilan = job.corriger(vide, appliquer_correction=True)
    assert [(c.id, c.motif_conflit) for c in bilan.conflits] == [(20, job.COURSE_DIFFERENTE)]
    assert bilan.a_corriger == 0
    assert "id 20, cheval 1, Pau, 2026-03-01 -> conflit course_du_lendemain_differente" in job.rapport(bilan)
    assert etat(vide) == avant


def test_course_du_lendemain_d_une_autre_discipline_conflit(vide):
    ajouter(vide, {1: (date(2026, 3, 2), "Pau", "haies", 3500.0)},
            {20: (date(2026, 3, 1), "Pau", "steeple", 3500.0, 1)})
    bilan = job.corriger(vide)
    assert [(c.id, c.motif_conflit) for c in bilan.conflits] == [(20, job.COURSE_DIFFERENTE)]


def test_distance_inconnue_d_un_cote_seulement_ne_bloque_pas(vide):
    ajouter(vide, {1: (date(2026, 3, 2), "Pau", "plat", None)},
            {20: (date(2026, 3, 1), "Pau", "plat", 2400.0, 1)})
    bilan = job.corriger(vide)
    assert (bilan.redatees, len(bilan.conflits)) == (1, 0)


@pytest.mark.parametrize("discipline, distance", [("plat", 2400.0), ("haies", 1600.0)],
                         ids=["autre_discipline", "autre_distance"])
def test_jumeau_d_un_autre_contenu_conflit(vide, discipline, distance):
    ajouter(vide, {1: (date(2026, 3, 2), "Pau", "plat", 1600.0)},
            {20: (date(2026, 3, 1), "Pau", "plat", 1600.0, 1),
             21: (date(2026, 3, 2), "Pau", discipline, distance, 1)})
    avant = etat(vide)
    bilan = job.corriger(vide, appliquer_correction=True)
    assert [(c.id, c.motif_conflit, c.jumeau_id) for c in bilan.conflits] == [(20, job.JUMEAU_DIFFERENT, 21)]
    assert etat(vide) == avant


def test_rang_et_partants_differents_toujours_en_quarantaine(vide):
    ajouter(vide, {1: (date(2026, 3, 2), "Pau", "plat", 1600.0)},
            {20: (date(2026, 3, 1), "Pau", "plat", 1600.0, 7),
             21: (date(2026, 3, 2), "Pau", "plat", 1600.0, 2)})
    with vide.engine.begin() as connexion:
        connexion.execute(text("UPDATE performances_historiques SET nb_participants = 14 WHERE id = 21"))
    bilan = job.corriger(vide, appliquer_correction=True)
    assert (bilan.doublons, bilan.doublons_ecarts, len(bilan.conflits)) == (1, 1, 0)
    assert [q[0] for q in etat(vide)[1]] == [20]


def _contenu(discipline="plat", distance=1600.0, rang=1):
    return job.Contenu(discipline, distance, rang, 10)


def test_classer_plusieurs_jumeaux_conflit():
    """Impossible en base (unicité cheval, date, hippodrome) : vérifié sur le
    classement seul, par précaution."""
    candidat = job.Candidat(20, 1, "Pau", date(2026, 3, 1), _contenu())
    bilan = job.classer(1, [candidat], {20: [_contenu()]}, {20: [job.Jumeau(21, _contenu()), job.Jumeau(22, _contenu())]})
    assert [(c.id, c.motif_conflit) for c in bilan.conflits] == [(20, job.PLUSIEURS_JUMEAUX)]
    assert bilan.a_corriger == 0


def test_classer_chaine_conflit():
    """Chaîne J/J+1/J+2 : le jumeau du lendemain est lui-même un décalage
    prouvé. La règle de preuve l'exclut en base (une course le lendemain rend
    le jumeau correct) ; vérifié sur le classement seul, par précaution."""
    j = job.Candidat(20, 1, "Pau", date(2026, 3, 1), _contenu())
    j1 = job.Candidat(21, 1, "Pau", date(2026, 3, 2), _contenu())
    bilan = job.classer(2, [j, j1], {20: [_contenu()], 21: [_contenu()]}, {20: [job.Jumeau(21, _contenu())]})
    # Toutes les lignes de la chaîne sont des conflits : aucune n'est touchée.
    assert [(c.id, c.motif_conflit) for c in bilan.conflits] == [(20, job.CHAINE), (21, job.CHAINE)]
    assert bilan.decalages == []


# -- sauvegarde dédiée (SQLite)

@sqlite_seul
def test_sauvegardes_existantes_toutes_gardees(repository):
    base = migration.chemin_base_sqlite(str(repository.engine.url))
    anciennes = [base.with_name(f"{base.name}.avant-{n}.bak") for n in
                 ("0001_baseline", "0006_incident_elargi", "0007_quarantaine_historique", "correction-dates-20200101T000000Z")]
    for i, chemin in enumerate(anciennes):
        chemin.write_bytes(b"ancienne")
        os.utime(chemin, (1_000_000 + i, 1_000_000 + i))
    bilan = job.corriger(repository, appliquer_correction=True)
    assert all(chemin.read_bytes() == b"ancienne" for chemin in anciennes)
    nouvelle = [n for n in sauvegardes(repository) if n not in {c.name for c in anciennes}]
    assert len(nouvelle) == 1 and bilan.sauvegarde.endswith(nouvelle[0])
    # La sauvegarde est la base d'avant : la ligne 11 y est encore.
    import sqlite3
    copie = sqlite3.connect(bilan.sauvegarde)
    try:
        assert copie.execute("SELECT count(*) FROM performances_historiques").fetchone() == (5,)
    finally:
        copie.close()


@sqlite_seul
def test_place_insuffisante_refus_avant_toute_ecriture(repository, monkeypatch):
    avant = etat(repository)

    class Usage:
        free = 10

    monkeypatch.setattr(job.shutil, "disk_usage", lambda _chemin: Usage())
    with pytest.raises(job.CorrectionRefusee, match="Place insuffisante"):
        job.corriger(repository, appliquer_correction=True)
    assert etat(repository) == avant
    assert sauvegardes(repository) == []


@sqlite_seul
def test_chemin_de_sauvegarde_journalise_meme_en_echec(repository, monkeypatch, caplog):
    def refus(_connexion, _bilan):
        raise job.CorrectionRefusee("refus injecté")

    monkeypatch.setattr(job, "appliquer", refus)
    with pytest.raises(job.CorrectionRefusee):
        job.corriger(repository, appliquer_correction=True)
    (nom,) = sauvegardes(repository)
    assert "sauvegarde conservée" in caplog.text and nom in caplog.text


# -- PostgreSQL : droits de la quarantaine (révision 0007) et comptes

ROLES = ("role_ingestion", "role_cotes", "role_pronostics", "role_api", "role_backoffice")
QUARANTAINE = "courses.performances_historiques_quarantaine"
# Sans id : la séquence fournit la clé (USAGE accordé à role_ingestion).
INSERER = (f"INSERT INTO {QUARANTAINE} (id_origine, cheval_id, rang_impute, source, "
           "motif, ecartee_le) VALUES (:i, 1, false, 'pmu', 'doublon_decale', now())")


def _sous_role(engine, role, sql, **parametres):
    with engine.begin() as connexion:
        connexion.execute(text(f"SET LOCAL ROLE {role}"))
        return connexion.execute(text(sql), parametres)


def _refuse(engine, role, sql, **parametres):
    with pytest.raises(DBAPIError) as erreur:
        _sous_role(engine, role, sql, **parametres)
    assert erreur.value.orig.sqlstate == "42501", erreur.value


@postgres
def test_quarantaine_postgresql_proprietaire_et_droits(repository):
    engine = repository.engine
    with engine.connect() as connexion:
        assert connexion.execute(text(
            "SELECT tableowner FROM pg_tables WHERE schemaname = 'courses' "
            "AND tablename = 'performances_historiques_quarantaine'")).scalar() == "role_proprietaire"
        # PUBLIC : aucun droit, ni sur la table ni sur sa séquence.
        assert connexion.execute(text(
            "SELECT count(*) FROM pg_class c, aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) a "
            "WHERE c.oid IN (CAST(CAST(:t AS text) AS regclass), CAST(pg_get_serial_sequence(CAST(:t AS text), 'id') AS regclass)) "
            "AND a.grantee = 0"),
            {"t": QUARANTAINE}).scalar() == 0
    identifiant = _sous_role(engine, "role_ingestion", INSERER + " RETURNING id", i=101).scalar()
    assert identifiant is not None
    # Le propriétaire (copie 7.2-B3) insère et lit, sans réécrire ni supprimer.
    _sous_role(engine, "role_proprietaire", INSERER, i=102)
    for sql in (f"UPDATE {QUARANTAINE} SET motif = 'x'", f"DELETE FROM {QUARANTAINE}", f"TRUNCATE {QUARANTAINE}"):
        _refuse(engine, "role_proprietaire", sql)
    for role in ROLES:
        assert _sous_role(engine, role, f"SELECT count(*) FROM {QUARANTAINE}").scalar() == 2
        if role != "role_ingestion":
            _refuse(engine, role, INSERER, i=200)
        for sql in (f"UPDATE {QUARANTAINE} SET motif = 'x'", f"DELETE FROM {QUARANTAINE}",
                    f"TRUNCATE {QUARANTAINE}"):
            _refuse(engine, role, sql)


class DepotEnRole:
    """Moteur dont chaque connexion endosse `role` (validé tout de suite :
    un ROLLBACK du pool n'annule pas le SET ROLE)."""

    def __init__(self, url: str, role: str):
        self.engine = creer_moteur(url)

        @event.listens_for(self.engine, "connect")
        def _endosser(dbapi_connection, _record):
            with dbapi_connection.cursor() as curseur:
                curseur.execute(f"SET ROLE {role}")
            dbapi_connection.commit()


@postgres
def test_application_sous_role_ingestion(repository):
    """Le compte de l'ingestion suffit : quarantaine (INSERT), suppression et
    redatation de l'historique, en transaction SERIALIZABLE."""
    depot = DepotEnRole(repository.engine.url.render_as_string(hide_password=False), "role_ingestion")
    try:
        bilan = job.corriger(depot, appliquer_correction=True)
    finally:
        depot.engine.dispose()
    assert (bilan.doublons, bilan.redatees) == (1, 1)
    lignes, quarantaine = etat(repository)
    assert 11 not in lignes and lignes[13] == (date(2026, 2, 10), "Pau")
    assert [q[0] for q in quarantaine] == [11]


@postgres
def test_compte_qui_n_est_pas_l_ingestion_refuse(repository):
    depot = DepotEnRole(repository.engine.url.render_as_string(hide_password=False), "role_api")
    avant = etat(repository)
    try:
        with pytest.raises(comptes_postgresql.CompteRefuse, match="role_ingestion"):
            job.corriger(depot, appliquer_correction=True)
    finally:
        depot.engine.dispose()
    assert etat(repository) == avant


@postgres
def test_super_utilisateur_refuse_meme_en_appel_direct(repository, monkeypatch):
    """Garde des comptes active (pas d'échappement des tests) : le
    super-utilisateur de TEST_POSTGRES_URL est refusé par corriger() lui-même."""
    monkeypatch.delenv(comptes_postgresql.VARIABLE_ECHAPPEMENT, raising=False)
    avant = etat(repository)
    with pytest.raises(comptes_postgresql.CompteRefuse, match="super-utilisateur"):
        job.corriger(repository, appliquer_correction=True)
    assert etat(repository) == avant


def test_downgrade_0007_refuse_si_la_quarantaine_n_est_pas_vide(repository):
    from alembic import command
    job.corriger(repository, appliquer_correction=True)
    url = repository.engine.url.render_as_string(hide_password=False)
    with pytest.raises(RuntimeError, match="1 ligne\\(s\\) en quarantaine"):
        command.downgrade(migration.config_alembic(url), "0006_incident_elargi")
    assert migration.revision_a_jour(repository.engine)


def test_downgrade_0007_puis_upgrade_sur_quarantaine_vide(repository):
    from alembic import command
    url = repository.engine.url.render_as_string(hide_password=False)
    repository.engine.dispose()
    command.downgrade(migration.config_alembic(url), "0006_incident_elargi")
    command.upgrade(migration.config_alembic(url), "head")
    assert migration.revision_a_jour(repository.engine)


# -- revue, boucle 2

def test_discipline_absente_conflit(vide):
    """Une ligne sans discipline ne prouve rien (la course en a toujours une,
    NOT NULL) : conflit, ligne intacte, même si la distance concorde."""
    ajouter(vide, {2: (date(2026, 4, 2), "Pau", "plat", 1600.0)},
            {30: (date(2026, 4, 1), "Pau", None, 1600.0, 1)})
    avant = etat(vide)
    bilan = job.corriger(vide, appliquer_correction=True)
    assert [(c.id, c.motif_conflit) for c in bilan.conflits] == [(30, job.COURSE_DIFFERENTE)]
    assert not job.meme_course(job.Contenu(None, 1600.0), job.Contenu(None, 1600.0))
    assert bilan.a_corriger == 0
    assert etat(vide) == avant


def test_jumeau_sans_discipline_conflit(vide):
    ajouter(vide, {1: (date(2026, 3, 2), "Pau", "plat", 1600.0)},
            {20: (date(2026, 3, 1), "Pau", "plat", 1600.0, 1),
             21: (date(2026, 3, 2), "Pau", None, 1600.0, 1)})
    bilan = job.corriger(vide)
    assert [(c.id, c.motif_conflit) for c in bilan.conflits] == [(20, job.JUMEAU_DIFFERENT)]


def test_chaine_bout_a_bout_rien_n_est_touche_et_l_application_reussit(repository, monkeypatch):
    """Chaîne J/J+1/J+2 de bout en bout, par `corriger` et `appliquer` : la
    base ne peut pas la produire (la course du lendemain qui prouve la ligne
    J rend la ligne J+1 correcte), on l'injecte donc dans l'analyse : la
    ligne 30 (J) est « prouvée » par une course fictive le lendemain, la ligne
    31 (J+1) par la course réelle de J+2, où est la ligne 32. Les deux sont
    des conflits ; les autres corrections passent, la vérification avant
    validation (nouvelle analyse) retrouve le même classement."""
    ajouter(repository, {5: (date(2026, 5, 3), "Caen", "plat", 1600.0)},
            {30: (date(2026, 5, 1), "Caen", "plat", 1600.0, 1),
             31: (date(2026, 5, 2), "Caen", "plat", 1600.0, 1),
             32: (date(2026, 5, 3), "Caen", "plat", 1600.0, 1)})
    classer = job.classer

    def classer_avec_chaine(lignes, candidats, courses, jumeaux, total_par_annee=None):
        courses = dict(courses)
        courses[30] = [job.Contenu("plat", 1600.0)]
        return classer(lignes, candidats, courses, jumeaux, total_par_annee)

    monkeypatch.setattr(job, "classer", classer_avec_chaine)
    bilan = job.corriger(repository, appliquer_correction=True)
    assert bilan.applique
    assert [(c.id, c.motif_conflit) for c in bilan.conflits] == [(30, job.CHAINE), (31, job.CHAINE)]
    assert (bilan.doublons, bilan.redatees) == (1, 1)
    lignes, quarantaine = etat(repository)
    assert {i: lignes[i] for i in (30, 31, 32)} == {30: (date(2026, 5, 1), "Caen"), 31: (date(2026, 5, 2), "Caen"),
                                                    32: (date(2026, 5, 3), "Caen")}
    assert [q[0] for q in quarantaine] == [11]
    relance = job.corriger(repository, appliquer_correction=True)
    assert (relance.a_corriger, len(relance.conflits)) == (0, 2)


def test_ancienne_quarantaine_sans_ligne_gardee_ne_bloque_pas(repository):
    """Une entrée de quarantaine plus ancienne dont la ligne gardée a disparu
    depuis : la vérification ne porte que sur les doublons de cette correction."""
    from datetime import datetime, timezone

    with Session(repository.engine) as session:
        session.add(PerformanceHistoriqueQuarantaine(
            id_origine=900, cheval_id=1, date_course=date(2024, 1, 1), hippodrome="Pau", rang_impute=False,
            source="pmu", id_conservee=999_999, motif="doublon_decale",
            ecartee_le=datetime(2026, 1, 1, tzinfo=timezone.utc)))
        session.commit()
    bilan = job.corriger(repository, appliquer_correction=True)
    assert bilan.applique and (bilan.doublons, bilan.redatees) == (1, 1)
    assert sorted(q[0] for q in etat(repository)[1]) == [11, 900]


def test_main_compte_refuse_code_3(repository, monkeypatch, caplog):
    monkeypatch.setenv("DATABASE_URL", repository.engine.url.render_as_string(hide_password=False))

    def refus(_repository, _appliquer=False):
        raise comptes_postgresql.CompteRefuse("compte refusé injecté")

    monkeypatch.setattr(job, "corriger", refus)
    assert job.main(["--appliquer"]) == job.CODE_REFUS_COMPTE == 3
    assert "compte refusé injecté" in caplog.text


def test_main_correction_refusee_code_1(repository, monkeypatch, caplog):
    monkeypatch.setenv("DATABASE_URL", repository.engine.url.render_as_string(hide_password=False))

    def refus(_repository, _appliquer=False):
        raise job.CorrectionRefusee("refus injecté")

    monkeypatch.setattr(job, "corriger", refus)
    assert job.main([]) == job.CODE_ECHEC == 1
    assert "refus injecté" in caplog.text and "rien n'a été écrit" in caplog.text


def test_detail_erreur_garde_le_message_principal_et_conseille():
    import sqlite3

    from sqlalchemy.exc import IntegrityError, OperationalError

    verrou = OperationalError("UPDATE ...", {}, sqlite3.OperationalError("database is locked"))
    assert job.detail_erreur(verrou) == "database is locked (arrêter les écrivains SQLite puis relancer)"

    class Serialisation(Exception):
        sqlstate = "40001"

        class diag:
            message_primary = "could not serialize access due to concurrent update"

    serialisation = OperationalError("UPDATE ...", {}, Serialisation())
    assert job.detail_erreur(serialisation) == ("could not serialize access due to concurrent update "
                                                "(échec de sérialisation, un autre écrivain : relancer)")
    # Autre erreur du pilote : le type seul (son détail pourrait citer une valeur).
    assert job.detail_erreur(IntegrityError("INSERT", {}, Exception("Key (id)=(42)"))) == "IntegrityError"


@sqlite_seul
def test_verrou_d_ecriture_sqlite_pendant_la_correction(repository, monkeypatch):
    """Pendant la correction, un autre écrivain (seconde connexion, sans
    attente) est refusé : « database is locked » ; les lectures passent."""
    import sqlite3

    base = migration.chemin_base_sqlite(str(repository.engine.url))
    analyser = job.analyser
    constats = []

    def analyser_et_tenter_d_ecrire(connexion):
        autre = sqlite3.connect(str(base), timeout=0)
        try:
            constats.append(autre.execute("SELECT count(*) FROM performances_historiques").fetchone()[0])
            with pytest.raises(sqlite3.OperationalError, match="database is locked"):
                autre.execute("UPDATE performances_historiques SET rang = rang WHERE id = 10")
            constats.append("verrou")
        finally:
            autre.close()
        return analyser(connexion)

    monkeypatch.setattr(job, "analyser", analyser_et_tenter_d_ecrire)
    bilan = job.corriger(repository, appliquer_correction=True)
    assert bilan.applique and constats[:2] == [5, "verrou"]


def test_exemples_par_categorie_repartis_sur_les_annees():
    candidats = [job.Candidat(i, 1, "Pau", date(2020 + i % 3, 1, 1 + i), _contenu()) for i in range(1, 13)]
    choisis = job.echantillon(candidats, 5)
    assert [(c.id, c.date_course.year) for c in choisis] == [(3, 2020), (1, 2021), (2, 2022), (6, 2020), (4, 2021)]
    bilan = job.classer(12, candidats, {}, {})
    texte = job.rapport(bilan)
    assert "Exemples, invérifiables (au plus 5, répartis sur les années) :" in texte
    assert texte.count("-> laissée telle quelle") == 5


@postgres
def test_application_postgresql_avertit_sans_sauvegarde(repository, caplog):
    depot = DepotEnRole(repository.engine.url.render_as_string(hide_password=False), "role_ingestion")
    try:
        bilan = job.corriger(depot, appliquer_correction=True)
    finally:
        depot.engine.dispose()
    assert "pg_dump" in caplog.text and any(r.levelname == "WARNING" for r in caplog.records)
    assert "ATTENTION : Correction sur PostgreSQL : ce chemin ne fait aucune sauvegarde" in job.rapport(bilan)
