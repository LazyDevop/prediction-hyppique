// Cache `hippique_cache.db` : table `course_suivie` (story 8.9), par compte
// depuis la version 3 (spec-courses-suivies-par-compte).
// Fichiers SQLite temporaires réels (sqflite_common_ffi) : une montée de
// version exige de fermer puis rouvrir la même base, ce qu'une base
// `:memory:` ne permet pas.

import 'dart:async';
import 'dart:io';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_riverpod/misc.dart' show Override;
import 'package:flutter_test/flutter_test.dart';
import 'package:path/path.dart' as p;
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

import 'package:prediction_hippique/data/local/database_helper.dart';
import 'package:prediction_hippique/models/course_suivie.dart';
import 'package:prediction_hippique/models/course_summary.dart';
import 'package:prediction_hippique/providers/auth_provider.dart';
import 'package:prediction_hippique/providers/courses_suivies_provider.dart';

const _a = 'compte-a';
const _b = 'compte-b';

Future<List<String>> _colonnes(Database db, String table) async =>
    (await db.rawQuery('PRAGMA table_info($table)')).map((r) => r['name'] as String).toList();

Future<List<String>> _tables(Database db) async =>
    (await db.rawQuery("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"))
        .map((r) => r['name'] as String)
        .toList();

/// Schéma comparable : tables, colonnes (type, non nul, défaut, rang dans la
/// clé primaire) et index, sans le texte SQL (un renommage le réécrit).
Future<Map<String, Object>> _schema(Database db) async => {
      for (final table in await _tables(db))
        table: {
          'colonnes': await db.rawQuery('PRAGMA table_info($table)'),
          'index': (await db.rawQuery('PRAGMA index_list($table)'))
              .map((r) => {'unique': r['unique'], 'origin': r['origin']})
              .toList(),
        },
    };

/// Schéma figé de la version 1 (livrée avant la story 8.9).
Future<void> _creerV1(Database db, int version) async {
  await db.execute('''
    CREATE TABLE historique_performances (
      cheval_id INTEGER NOT NULL, date_course TEXT, hippodrome TEXT, discipline TEXT,
      allocation REAL, distance REAL, nb_participants INTEGER, rang INTEGER,
      terrain TEXT, incident TEXT
    )
  ''');
  await db.execute('''
    CREATE TABLE programme_courses (
      id INTEGER PRIMARY KEY, date TEXT NOT NULL, heure_depart TEXT,
      hippodrome TEXT NOT NULL, discipline TEXT NOT NULL, distance REAL,
      allocation REAL, nb_partants INTEGER, corde TEXT, terrain TEXT,
      niveau_estime TEXT, finalisee INTEGER NOT NULL, source TEXT NOT NULL
    )
  ''');
}

const _courseSuivieV2 = 'CREATE TABLE course_suivie (cle_course TEXT PRIMARY KEY, suivie INTEGER NOT NULL, '
    'modifiee_le TEXT NOT NULL, synchronise INTEGER NOT NULL DEFAULT 0, date TEXT NOT NULL, '
    'heure_depart TEXT, hippodrome TEXT NOT NULL)';

const _courseSuivieV3Neuve = "CREATE TABLE course_suivie_v3 (compte_id TEXT NOT NULL DEFAULT '', "
    'cle_course TEXT NOT NULL, suivie INTEGER NOT NULL, modifiee_le TEXT NOT NULL, '
    'synchronise INTEGER NOT NULL DEFAULT 0, date TEXT NOT NULL, heure_depart TEXT, '
    'hippodrome TEXT NOT NULL, PRIMARY KEY (compte_id, cle_course))';

/// Schéma figé de la version 2 (story 8.9).
Future<void> _creerV2(Database db, int version) async {
  await _creerV1(db, version);
  for (final (nom, type) in const [('numero_reunion', 'INTEGER'), ('numero_course', 'INTEGER'), ('cle_course', 'TEXT')]) {
    await db.execute('ALTER TABLE programme_courses ADD COLUMN $nom $type');
  }
  await db.execute(_courseSuivieV2);
}

CourseSuivie _suivie(String cle, DateTime date, {bool suivie = true, bool synchronise = false}) => CourseSuivie(
      cleCourse: cle,
      suivie: suivie,
      modifieeLe: DateTime.utc(2026, 11, 23, 9),
      synchronise: synchronise,
      date: date,
      heureDepart: DateTime.utc(2026, 11, 23, 14, 5),
      hippodrome: 'VINCENNES',
    );

Map<String, Object?> _sansCompteId(Map<String, Object?> r) => {...r}..remove('compte_id');

/// Base version 2 avec des lignes de suivi (sans compte), fermée.
Future<void> _baseV2(String chemin, List<CourseSuivie> lignes) async {
  final v2 = await databaseFactory.openDatabase(chemin, options: OpenDatabaseOptions(version: 2, onCreate: _creerV2));
  for (final l in lignes) {
    await v2.insert('course_suivie', l.toCacheMap());
  }
  await v2.insert('historique_performances', {'cheval_id': 42, 'hippodrome': 'CABOURG', 'rang': 3});
  await v2.close();
}

Future<Database> _ouvrir(String chemin, {DateTime Function()? horloge}) => databaseFactory.openDatabase(
      chemin,
      options: DatabaseHelper.optionsOuverture(horloge: horloge ?? () => DateTime(2026, 11, 23, 12)),
    );

final _helper = DatabaseHelper.instance;

Future<List<String>> _cles(String compteId) async =>
    (await _helper.lireCoursesSuivies(compteId)).map((c) => c.cleCourse).toList()..sort();

Future<List<Map<String, Object?>>> _lignesSansCompte(Database db) =>
    db.query('course_suivie', where: 'compte_id = ?', whereArgs: [''], orderBy: 'cle_course');

/// Attend la fin de la lecture du cache : SQLite (ffi) répond depuis un
/// autre isolat, après un délai réel qu'aucun nombre fixe de tours de la
/// file d'événements ne garantit.
Future<void> _cacheLu(ProviderContainer container) async {
  final lu = Completer<void>();
  final abonnement = container.listen(coursesSuiviesProvider, (_, etat) {
    if (etat.charge && !lu.isCompleted) lu.complete();
  }, fireImmediately: true);
  await lu.future.timeout(const Duration(seconds: 20));
  abonnement.close();
}

void main() {
  sqfliteFfiInit();
  databaseFactory = databaseFactoryFfi;

  late Directory dossier;
  late String chemin;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    dossier = Directory.systemTemp.createTempSync('cache_v3_');
    chemin = p.join(dossier.path, 'hippique_cache.db');
  });

  tearDown(() {
    // Rien ne fuit d'un test à l'autre : ni la base, ni l'héritier en mémoire.
    _helper.reinitialiserPourTests();
    try {
      dossier.deleteSync(recursive: true);
    } catch (_) {}
  });

  /// Schéma d'une installation neuve (référence des montées de version).
  Future<Map<String, Object>> schemaNeuf() async {
    final neuf = await databaseFactory.openDatabase(
      p.join(dossier.path, 'neuf.db'),
      options: DatabaseHelper.optionsOuverture(),
    );
    final schema = await _schema(neuf);
    await neuf.close();
    return schema;
  }

  test('onCreate v3 direct : toutes les tables, course_suivie par compte', () async {
    final db = await _ouvrir(chemin);
    addTearDown(db.close);

    expect(await db.getVersion(), 3);
    expect(await _tables(db), ['course_suivie', 'historique_performances', 'programme_courses']);
    expect(
      await _colonnes(db, 'course_suivie'),
      ['compte_id', 'cle_course', 'suivie', 'modifiee_le', 'synchronise', 'date', 'heure_depart', 'hippodrome'],
    );
    final pk = {
      for (final r in await db.rawQuery('PRAGMA table_info(course_suivie)')) r['name']: r['pk'],
    };
    expect((pk['compte_id'], pk['cle_course']), (1, 2));
    expect(await _colonnes(db, 'programme_courses'), containsAll(['numero_reunion', 'numero_course', 'cle_course']));
  });

  test("onUpgrade 1 -> 3 : programme et historique gardés, même schéma qu'une installation neuve", () async {
    final v1 = await databaseFactory.openDatabase(
      chemin,
      options: OpenDatabaseOptions(version: 1, onCreate: _creerV1),
    );
    await v1.insert('historique_performances', {'cheval_id': 42, 'hippodrome': 'CABOURG', 'rang': 3});
    await v1.insert('programme_courses', {
      'id': 7,
      'date': '2026-11-23',
      'hippodrome': 'VINCENNES',
      'discipline': 'ATTELE',
      'finalisee': 0,
      'source': 'pmu',
    });
    await v1.close();

    final v3 = await _ouvrir(chemin);
    addTearDown(v3.close);

    expect(await v3.getVersion(), 3);
    expect(await _schema(v3), await schemaNeuf());
    final histo = await v3.query('historique_performances');
    expect(histo.single['cheval_id'], 42);
    expect(histo.single['rang'], 3);
    final programme = await v3.query('programme_courses');
    expect(programme.single['id'], 7);
    expect(programme.single['hippodrome'], 'VINCENNES');
    expect(programme.single['cle_course'], isNull);

    // Le programme se relit (anciennes lignes : pas de clé PMU).
    _helper.setDatabaseForTesting(v3);
    final relu = await _helper.getProgramme(DateTime(2026, 11, 23));
    expect(relu.single.cleCourse, isNull);
    await _helper.enregistrerCourseSuivie(_a, _suivie('20261123-R1-C4', DateTime(2026, 11, 23)));
    expect(await _cles(_a), ['20261123-R1-C4']);
  });

  test('onUpgrade 2 -> 3 : lignes gardées sans compte, champs intacts, autres tables intactes', () async {
    final r1 = _suivie('20261123-R1-C4', DateTime(2026, 11, 23));
    final r2 = _suivie('20261124-R2-C1', DateTime(2026, 11, 24), suivie: false, synchronise: true);
    await _baseV2(chemin, [r1, r2]);

    final v3 = await _ouvrir(chemin);
    addTearDown(v3.close);
    expect(await v3.getVersion(), 3);
    expect(await _schema(v3), await schemaNeuf());
    final lignes = await v3.query('course_suivie', orderBy: 'cle_course');
    expect(lignes.map((r) => r['compte_id']), ['', '']);
    expect(lignes.map(_sansCompteId), [r1.toCacheMap(), r2.toCacheMap()]);
    expect((await v3.query('historique_performances')).single['cheval_id'], 42);
  });

  group('montée 2 -> 3 interrompue, rejouée : même schéma, toutes les lignes', () {
    final r1 = _suivie('20261123-R1-C4', DateTime(2026, 11, 23));
    final r2 = _suivie('20261124-R2-C1', DateTime(2026, 11, 24));

    Future<void> verifier(Database db) async {
      expect(await _schema(db), await schemaNeuf());
      final lignes = await db.query('course_suivie', orderBy: 'cle_course');
      expect(lignes.map(_sansCompteId), [r1.toCacheMap(), r2.toCacheMap()]);
    }

    final etats = <String, Future<void> Function(Database)>{
      'table neuve créée, partiellement remplie': (db) async {
        await db.execute(_courseSuivieV3Neuve);
        await db.insert('course_suivie_v3', {...r1.toCacheMap(), 'compte_id': ''});
      },
      'ancienne table supprimée, neuve pas encore renommée': (db) async {
        await db.execute(_courseSuivieV3Neuve);
        await db.execute("INSERT INTO course_suivie_v3 SELECT '', * FROM course_suivie");
        await db.execute('DROP TABLE course_suivie');
      },
    };

    for (final MapEntry(key: nom, value: interrompre) in etats.entries) {
      test(nom, () async {
        await _baseV2(chemin, [r1, r2]);
        final v2 = await databaseFactory.openDatabase(chemin);
        await interrompre(v2);
        await v2.close();

        final v3 = await _ouvrir(chemin);
        addTearDown(v3.close);
        await verifier(v3);
      });
    }

    test('table au format 3 et table neuve restée à côté : reversée puis supprimée', () async {
      await _baseV2(chemin, [r1]);
      (await _ouvrir(chemin)).close();
      final v3 = await databaseFactory.openDatabase(chemin);
      addTearDown(v3.close);
      await v3.execute(_courseSuivieV3Neuve);
      await v3.insert('course_suivie_v3', {...r2.toCacheMap(), 'compte_id': ''});
      await DatabaseHelper.migrerSchemaPourTests(v3, 2, 3);
      expect(await _tables(v3), isNot(contains('course_suivie_v3')));
      await verifier(v3);
    });

    test('rejouée sur une base déjà migrée : sans effet, sans erreur', () async {
      await _baseV2(chemin, [r1, r2]);
      final v3 = await _ouvrir(chemin);
      addTearDown(v3.close);
      await DatabaseHelper.migrerSchemaPourTests(v3, 2, 3);
      await DatabaseHelper.migrerSchemaPourTests(v3, 1, 3);
      await verifier(v3);
    });
  });

  test('montée 1 -> 2 interrompue puis 3 : colonnes et table reprises', () async {
    final v1 = await databaseFactory.openDatabase(
      chemin,
      options: OpenDatabaseOptions(version: 1, onCreate: _creerV1),
    );
    await v1.insert('programme_courses', {
      'id': 3,
      'date': '2026-11-23',
      'hippodrome': 'CABOURG',
      'discipline': 'ATTELE',
      'finalisee': 0,
      'source': 'pmu',
    });
    // Première tentative arrêtée après une colonne et la table v2.
    await v1.execute('ALTER TABLE programme_courses ADD COLUMN numero_reunion INTEGER');
    await v1.execute(_courseSuivieV2);
    await v1.insert('course_suivie', _suivie('20261123-R1-C4', DateTime(2026, 11, 23)).toCacheMap());
    await v1.close();

    final v3 = await _ouvrir(chemin);
    addTearDown(v3.close);
    expect(await v3.getVersion(), 3);
    expect(await _schema(v3), await schemaNeuf());
    expect((await v3.query('programme_courses')).single['hippodrome'], 'CABOURG');
    expect((await v3.query('course_suivie')).single['cle_course'], '20261123-R1-C4');
  });

  test('programme en cache : les champs PMU sont conservés', () async {
    final db = await _ouvrir(chemin);
    addTearDown(db.close);
    _helper.setDatabaseForTesting(db);
    final jour = DateTime(2026, 11, 23);
    await _helper.saveProgramme(jour, [
      CourseSummary(
        id: 1,
        date: jour,
        hippodrome: 'VINCENNES',
        discipline: 'ATTELE',
        finalisee: false,
        source: 'pmu',
        numeroReunion: 1,
        numeroCourse: 4,
        cleCourse: '20261123-R1-C4',
      ),
    ]);
    final relu = (await _helper.getProgramme(jour)).single;
    expect(relu.numeroReunion, 1);
    expect(relu.numeroCourse, 4);
    expect(relu.cleCourse, '20261123-R1-C4');
  });

  test('suivre puis ne plus suivre : la ligne reste (suivie = 0, synchronise = 0), dates en UTC', () async {
    final db = await _ouvrir(chemin);
    addTearDown(db.close);
    _helper.setDatabaseForTesting(db);

    final suivie = _suivie('20261123-R1-C4', DateTime(2026, 11, 23));
    await _helper.enregistrerCourseSuivie(_a, suivie);
    await _helper.enregistrerCourseSuivie(_a, suivie.basculee(suivie: false, maintenant: DateTime.utc(2026, 11, 23, 10)));

    final rows = await db.query('course_suivie');
    expect(rows, hasLength(1));
    expect(rows.single['compte_id'], _a);
    expect(rows.single['suivie'], 0);
    expect(rows.single['synchronise'], 0);
    expect(rows.single['date'], '2026-11-23');
    expect(rows.single['modifiee_le'], '2026-11-23T10:00:00.000Z');
    expect(rows.single['heure_depart'], '2026-11-23T14:05:00.000Z');
  });

  group('par compte', () {
    test('lecture et écriture nomment un compte ; même course chez A et B, indépendantes', () async {
      final db = await _ouvrir(chemin);
      addTearDown(db.close);
      _helper.setDatabaseForTesting(db);
      final r1 = _suivie('20261123-R1-C4', DateTime(2026, 11, 23));

      await _helper.enregistrerCourseSuivie(_a, r1);
      expect(await _cles(_a), [r1.cleCourse]);
      expect(await _cles(_b), isEmpty);

      await _helper.enregistrerCourseSuivie(_b, r1);
      await _helper.enregistrerCourseSuivie(_b, r1.basculee(suivie: false, maintenant: DateTime.utc(2026, 11, 23, 11)));
      expect((await _helper.lireCoursesSuivies(_a)).single.suivie, isTrue);
      expect((await _helper.lireCoursesSuivies(_b)).single.suivie, isFalse);
      expect(await db.query('course_suivie'), hasLength(2));
    });

    test('compte vide : rien lu, rien écrit', () async {
      final db = await _ouvrir(chemin);
      addTearDown(db.close);
      _helper.setDatabaseForTesting(db);
      await db.insert('course_suivie', _suivie('20261123-R1-C4', DateTime(2026, 11, 23)).toCacheMap());
      await _helper.enregistrerCourseSuivie(DatabaseHelper.sansCompte, _suivie('20261124-R1-C1', DateTime(2026, 11, 24)));
      expect(await _helper.lireCoursesSuivies(DatabaseHelper.sansCompte), isEmpty);
      expect((await db.query('course_suivie')).single['cle_course'], '20261123-R1-C4');
    });

    test('montée de version : A ouvert le premier reçoit les lignes, B aucune, champs intacts', () async {
      final r1 = _suivie('20261123-R1-C4', DateTime(2026, 11, 23));
      final r2 = _suivie('20261124-R2-C1', DateTime(2026, 11, 24), suivie: false, synchronise: true);
      await _baseV2(chemin, [r1, r2]);
      final db = await _ouvrir(chemin);
      addTearDown(db.close);
      _helper.setDatabaseForTesting(db);

      final deA = await _helper.lireCoursesSuivies(_a);
      deA.sort((x, y) => x.cleCourse.compareTo(y.cleCourse));
      expect(deA.map((c) => c.toCacheMap()), [r1.toCacheMap(), r2.toCacheMap()]);
      expect(await _cles(_b), isEmpty);
      expect((await db.query('course_suivie')).map((r) => r['compte_id']).toSet(), {_a});

      // Redémarrage : B d'abord, toujours rien ; A les garde.
      _helper.setDatabaseForTesting(db);
      expect(await _cles(_b), isEmpty);
      expect(await _cles(_a), [r1.cleCourse, r2.cleCourse]);
    });

    test("montée de version, conflit : la ligne propre de A l'emporte", () async {
      final ancienne = _suivie('20261123-R1-C4', DateTime(2026, 11, 23));
      await _baseV2(chemin, [ancienne, _suivie('20261124-R2-C1', DateTime(2026, 11, 24))]);
      final db = await _ouvrir(chemin);
      addTearDown(db.close);
      _helper.setDatabaseForTesting(db);
      // Ligne propre de A, écrite avant l'attribution (aucune lecture encore).
      final propre = ancienne.basculee(suivie: false, maintenant: DateTime.utc(2026, 11, 23, 12));
      await _helper.enregistrerCourseSuivie(_a, propre);

      final deA = {for (final c in await _helper.lireCoursesSuivies(_a)) c.cleCourse: c};
      expect(deA.keys, unorderedEquals(['20261123-R1-C4', '20261124-R2-C1']));
      expect(deA['20261123-R1-C4']!.toCacheMap(), propre.toCacheMap());
      expect(await _lignesSansCompte(db), isEmpty);
    });

    test('attribution en échec : lignes laissées sans compte, ni lues ni écrites, retentée ensuite', () async {
      final r1 = _suivie('20261123-R1-C4', DateTime(2026, 11, 23));
      final r2 = _suivie('20261124-R2-C1', DateTime(2026, 11, 24));
      await _baseV2(chemin, [r1, r2]);
      final db = await _ouvrir(chemin);
      addTearDown(db.close);
      _helper.setDatabaseForTesting(db);
      // Ligne propre de A pour r1 : la suppression du doublon sans compte
      // doit être annulée avec le reste de la transaction.
      final propre = r1.basculee(suivie: false, maintenant: DateTime.utc(2026, 11, 23, 12));
      await _helper.enregistrerCourseSuivie(_a, propre);
      await db.execute("CREATE TRIGGER panne BEFORE UPDATE ON course_suivie BEGIN SELECT RAISE(ABORT, 'panne'); END");

      final deA = await _helper.lireCoursesSuivies(_a);
      expect(deA.single.toCacheMap(), propre.toCacheMap());
      expect(await _lignesSansCompte(db), hasLength(2));
      // Jamais données à un autre compte.
      expect(await _cles(_b), isEmpty);
      // Une écriture de A ne touche pas les lignes sans compte.
      await _helper.enregistrerCourseSuivie(_a, r2.basculee(suivie: true, maintenant: DateTime.utc(2026, 11, 23, 13)));
      expect((await _lignesSansCompte(db)).map(_sansCompteId), [r1.toCacheMap(), r2.toCacheMap()]);

      await db.execute('DROP TRIGGER panne');
      expect(await _cles(_b), isEmpty, reason: 'réservées à A');
      final apres = {for (final c in await _helper.lireCoursesSuivies(_a)) c.cleCourse: c};
      expect(apres['20261123-R1-C4']!.toCacheMap(), propre.toCacheMap());
      expect(apres['20261124-R2-C1']!.modifieeLe, DateTime.utc(2026, 11, 23, 13));
      expect(await _lignesSansCompte(db), isEmpty);
      expect(await _cles(_b), isEmpty);
    });
  });

  group('héritier des lignes sans compte', () {
    final r1 = _suivie('20261123-R1-C4', DateTime(2026, 11, 23));
    final r2 = _suivie('20261124-R2-C1', DateTime(2026, 11, 24));

    test('attribution en échec puis redémarrage : B lu le premier ne reçoit rien, A les reçoit', () async {
      await _baseV2(chemin, [r1, r2]);
      final db = await _ouvrir(chemin);
      addTearDown(db.close);
      _helper.setDatabaseForTesting(db);
      await db.execute("CREATE TRIGGER panne BEFORE UPDATE ON course_suivie BEGIN SELECT RAISE(ABORT, 'panne'); END");
      expect(await _cles(_a), isEmpty);
      final prefs = await SharedPreferences.getInstance();
      expect(prefs.getString(DatabaseHelper.cleHeritierSansCompte), _a);
      await db.execute('DROP TRIGGER panne');

      // Redémarrage : plus rien en mémoire, l'héritier enregistré l'emporte.
      _helper.setDatabaseForTesting(db);
      expect(await _cles(_b), isEmpty);
      expect(await _lignesSansCompte(db), hasLength(2));
      expect(await _cles(_a), [r1.cleCourse, r2.cleCourse]);
      expect(await _lignesSansCompte(db), isEmpty);
      expect(prefs.containsKey(DatabaseHelper.cleHeritierSansCompte), isFalse);
      expect(await _cles(_b), isEmpty);
    });

    test('deux premières lectures en même temps : un seul héritier', () async {
      await _baseV2(chemin, [r1, r2]);
      final db = await _ouvrir(chemin);
      addTearDown(db.close);
      _helper.setDatabaseForTesting(db);
      final (deA, deB) = await (_helper.lireCoursesSuivies(_a), _helper.lireCoursesSuivies(_b)).wait;
      expect(deA.map((c) => c.cleCourse), unorderedEquals([r1.cleCourse, r2.cleCourse]));
      expect(deB, isEmpty);
      expect((await db.query('course_suivie')).map((r) => r['compte_id']).toSet(), {_a});
    });

    test('sans ligne sans compte : un héritier resté enregistré est effacé', () async {
      SharedPreferences.setMockInitialValues({DatabaseHelper.cleHeritierSansCompte: _b});
      final db = await _ouvrir(chemin);
      addTearDown(db.close);
      _helper.setDatabaseForTesting(db);
      await _helper.enregistrerCourseSuivie(_a, r1);
      expect(await _cles(_a), [r1.cleCourse]);
      final prefs = await SharedPreferences.getInstance();
      expect(prefs.containsKey(DatabaseHelper.cleHeritierSansCompte), isFalse);
    });
  });

  test("purge à l'ouverture : plus de 90 jours supprimés, tous comptes et lignes sans compte", () async {
    final maintenant = DateTime(2026, 11, 23, 12);
    final db = await _ouvrir(chemin, horloge: () => maintenant);
    for (final (compte, cle, date) in [
      ('', '20260801-R1-C1', DateTime(2026, 8, 1)), // 114 jours
      (_a, '20260801-R1-C2', DateTime(2026, 8, 1)),
      (_b, '20260802-R1-C1', DateTime(2026, 8, 2)),
      ('', '20260825-R1-C1', DateTime(2026, 8, 25)), // exactement 90 jours
      (_a, '20261120-R1-C1', DateTime(2026, 11, 20)),
      (_b, '20261120-R1-C1', DateTime(2026, 11, 20)),
    ]) {
      await db.insert('course_suivie', {..._suivie(cle, date).toCacheMap(), 'compte_id': compte});
    }
    await db.close();

    final rouverte = await _ouvrir(chemin, horloge: () => maintenant);
    addTearDown(rouverte.close);
    final restantes = (await rouverte.query('course_suivie')).map((r) => (r['compte_id'], r['cle_course'])).toList();
    expect(restantes, unorderedEquals([('', '20260825-R1-C1'), (_a, '20261120-R1-C1'), (_b, '20261120-R1-C1')]));
  });

  test("une course suivie survit au redémarrage de l'app, pour son compte seulement", () async {
    final course = CourseSummary(
      id: 9,
      date: DateTime(2026, 11, 23),
      heureDepart: DateTime.utc(2026, 11, 23, 14, 5),
      hippodrome: 'VINCENNES',
      discipline: 'ATTELE',
      finalisee: false,
      source: 'pmu',
      numeroReunion: 1,
      numeroCourse: 4,
      cleCourse: '20261123-R1-C4',
    );
    List<Override> overrides(String compte) => [
          estWebProvider.overrideWithValue(false),
          horlogeMuraleProvider.overrideWithValue(() => DateTime(2026, 11, 23, 9)),
          compteIdProvider.overrideWithValue(compte),
        ];

    final db = await _ouvrir(chemin);
    _helper.setDatabaseForTesting(db);
    final avant = ProviderContainer(overrides: overrides(_a));
    await _cacheLu(avant); // l'étoile est active
    avant.read(coursesSuiviesProvider.notifier).basculerCourse(course);
    await avant.read(coursesSuiviesProvider.notifier).ecrituresTerminees();
    avant.dispose();
    await db.close();

    final rouverte = await _ouvrir(chemin);
    addTearDown(rouverte.close);
    _helper.setDatabaseForTesting(rouverte);
    final deB = ProviderContainer(overrides: overrides(_b));
    addTearDown(deB.dispose);
    await _cacheLu(deB);
    expect(deB.read(coursesSuiviesProvider).lignes, isEmpty);

    final apres = ProviderContainer(overrides: overrides(_a));
    addTearDown(apres.dispose);
    await _cacheLu(apres);
    final etat = apres.read(coursesSuiviesProvider);
    expect(etat['20261123-R1-C4']?.suivie, isTrue);
    expect(coursesSuiviesAVenir(etat.lignes.values, DateTime(2026, 11, 23, 9)).single.hippodrome, 'VINCENNES');
  });
}
