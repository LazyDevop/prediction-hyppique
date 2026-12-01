// spec-courses-suivies-par-compte : courses suivies rangées sous le
// `compteId` opaque de la session. Matrice I/O côté état (stockage en
// mémoire, contrôlé), puis la vraie app A, B, A sur le vrai cache SQLite.
// Le schéma, la montée de version et l'attribution des anciennes lignes :
// test/data/courses_suivies_cache_test.dart.

import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:prediction_hippique/data/local/courses_suivies_store.dart';
import 'package:prediction_hippique/data/local/database_helper.dart';
import 'package:prediction_hippique/data/local/session_store.dart';
import 'package:prediction_hippique/data/remote/api_client.dart';
import 'package:prediction_hippique/data/remote/auth_api.dart';
import 'package:prediction_hippique/main.dart';
import 'package:prediction_hippique/models/course_suivie.dart';
import 'package:prediction_hippique/models/course_summary.dart';
import 'package:prediction_hippique/models/horse.dart';
import 'package:prediction_hippique/providers/api_provider.dart';
import 'package:prediction_hippique/providers/auth_provider.dart';
import 'package:prediction_hippique/providers/courses_suivies_provider.dart';
import 'package:prediction_hippique/providers/params_provider.dart';
import 'package:prediction_hippique/repository/course_repository.dart';
import 'package:prediction_hippique/screens/horse_list_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

import '../auth/auth_test_helpers.dart';
import '../compte/compte_test_helpers.dart';
import '../paliers/paliers_test_helpers.dart';

const _a = 'compte-a';
const _b = 'compte-b';

final _maintenant = DateTime(2026, 11, 23, 10);

CourseSummary _course({int numero = 4, String hippodrome = 'VINCENNES'}) => CourseSummary(
      id: numero,
      date: DateTime(2026, 11, 23),
      heureDepart: DateTime.utc(2026, 11, 23, 14, 5),
      hippodrome: hippodrome,
      discipline: 'ATTELE',
      finalisee: false,
      source: 'pmu',
      numeroReunion: 1,
      numeroCourse: numero,
      cleCourse: '20261123-R1-C$numero',
    );

final _r1 = _course();
final _cleR1 = _r1.cleCourse!;

/// Lignes par compte ; lectures et écritures retenues à la demande, par
/// compte, et notées dans [journal].
class _Store implements CoursesSuiviesStore {
  final parCompte = <String, Map<String, CourseSuivie>>{};
  final lectures = <String, Completer<void>>{};
  final ecritures = <String, Completer<void>>{};
  final journal = <String>[];
  bool enPanne = false;

  @override
  Future<List<CourseSuivie>> lireCoursesSuivies(String compteId) async {
    journal.add('lit $compteId');
    await lectures[compteId]?.future;
    if (enPanne) throw StateError('cache indisponible');
    return [...?parCompte[compteId]?.values];
  }

  @override
  Future<void> enregistrerCourseSuivie(String compteId, CourseSuivie course) async {
    await ecritures[compteId]?.future;
    if (enPanne) throw StateError('cache indisponible');
    parCompte.putIfAbsent(compteId, () => {})[course.cleCourse] = course;
    journal.add('écrit $compteId ${course.cleCourse}');
  }
}

/// Compte de la session, piloté par le test.
class _Session extends Notifier<String?> {
  @override
  String? build() => _a;

  void ouvrir(String? compte) => state = compte;
}

final _sessionProvider = NotifierProvider<_Session, String?>(_Session.new);

Future<void> _tours() async {
  for (var i = 0; i < 5; i++) {
    await Future<void>.delayed(Duration.zero);
  }
}

void main() {
  group('état par compte', () {
    late _Store store;
    late ProviderContainer c;

    EtatCoursesSuivies etat() => c.read(coursesSuiviesProvider);
    CoursesSuiviesNotifier suivies() => c.read(coursesSuiviesProvider.notifier);
    void ouvrir(String? compte) => c.read(_sessionProvider.notifier).ouvrir(compte);

    setUp(() async {
      store = _Store();
      c = ProviderContainer(overrides: [
        coursesSuiviesStoreProvider.overrideWithValue(store),
        estWebProvider.overrideWithValue(false),
        horlogeMuraleProvider.overrideWithValue(() => _maintenant),
        compteIdProvider.overrideWith((ref) => ref.watch(_sessionProvider)),
      ]);
      addTearDown(c.dispose);
      c.listen(coursesSuiviesProvider, (_, _) {});
      await _tours();
    });

    test("deux comptes : B ne voit rien, étoile inactive jusqu'à sa lecture ; A retrouve sa course", () async {
      suivies().basculerCourse(_r1);
      await suivies().ecrituresTerminees();
      expect(etat()[_cleR1]?.suivie, isTrue);

      store.lectures[_b] = Completer();
      ouvrir(_b);
      c.read(coursesSuiviesProvider); // reconstruit
      // Les lignes de A quittent l'écran aussitôt ; étoile inactive.
      expect(etat().lignes, isEmpty);
      expect(etat().charge, isFalse);
      suivies().basculerCourse(_r1);
      expect(etat().lignes, isEmpty);
      store.lectures[_b]!.complete();
      await _tours();
      expect(etat().charge, isTrue);
      expect(suivies().estSuivie(_cleR1), isFalse);

      ouvrir(_a);
      c.read(coursesSuiviesProvider);
      await _tours();
      expect(suivies().estSuivie(_cleR1), isTrue);
      expect(store.parCompte.keys, [_a]);
    });

    test('même course : B ne la suit plus, A la suit toujours', () async {
      suivies().basculerCourse(_r1);
      ouvrir(_b);
      c.read(coursesSuiviesProvider);
      await _tours();
      suivies().basculerCourse(_r1);
      suivies().basculerCourse(_r1);
      await suivies().ecrituresTerminees();
      expect(store.parCompte[_b]![_cleR1]!.suivie, isFalse);
      expect(store.parCompte[_a]![_cleR1]!.suivie, isTrue);

      ouvrir(_a);
      c.read(coursesSuiviesProvider);
      await _tours();
      expect(suivies().estSuivie(_cleR1), isTrue);
    });

    test("changement rapide : l'écriture de A en cours reste sous A", () async {
      store.ecritures[_a] = Completer();
      suivies().basculerCourse(_r1);
      ouvrir(_b);
      c.read(coursesSuiviesProvider);
      await _tours();
      expect(etat().charge, isTrue);
      store.ecritures[_a]!.complete();
      await suivies().ecrituresTerminees();
      expect(store.parCompte[_a]![_cleR1]!.suivie, isTrue);
      expect(store.parCompte[_b], isNull);
      expect(etat().lignes, isEmpty);
    });

    test('changement rapide : la lecture tardive de A est ignorée', () async {
      ouvrir(null);
      c.read(coursesSuiviesProvider);
      store.parCompte[_a] = {_cleR1: CourseSuivie.depuisCourse(_r1, suivie: true, maintenant: _maintenant)!};
      store.lectures[_a] = Completer();
      ouvrir(_a);
      c.read(coursesSuiviesProvider);
      await _tours();
      ouvrir(_b);
      c.read(coursesSuiviesProvider);
      await _tours();
      expect(etat().charge, isTrue);
      store.lectures[_a]!.complete();
      await _tours();
      expect(etat().lignes, isEmpty);
      expect(suivies().estSuivie(_cleR1), isFalse);
    });

    test('instantanés en attente de A abandonnés au changement de compte', () async {
      ouvrir(null);
      c.read(coursesSuiviesProvider);
      final ligneDeB = CourseSuivie.depuisCourse(_r1, suivie: true, maintenant: _maintenant)!;
      store.parCompte[_b] = {_cleR1: ligneDeB};
      store.lectures[_a] = Completer();
      ouvrir(_a);
      c.read(coursesSuiviesProvider);
      await _tours();
      // Programme chargé pendant la lecture de A : instantané en attente.
      suivies().actualiserInstantanes([_course(hippodrome: 'PARIS-VINCENNES')]);
      ouvrir(_b);
      c.read(coursesSuiviesProvider);
      await _tours();
      store.lectures[_a]!.complete();
      await _tours();
      await suivies().ecrituresTerminees();
      expect(store.journal.where((e) => e.startsWith('écrit')), isEmpty);
      expect(etat()[_cleR1]!.hippodrome, 'VINCENNES');
      expect(store.parCompte[_b]![_cleR1], same(ligneDeB));
    });

    test('une lecture attend les écritures déjà parties du même compte', () async {
      store.ecritures[_a] = Completer();
      suivies().basculerCourse(_r1);
      ouvrir(_b);
      c.read(coursesSuiviesProvider);
      await _tours();
      ouvrir(_a);
      c.read(coursesSuiviesProvider);
      await _tours();
      expect(etat().charge, isFalse, reason: "la lecture de A attend l'écriture");
      expect(store.journal, ['lit $_a', 'lit $_b']);
      store.ecritures[_a]!.complete();
      await _tours();
      expect(store.journal, ['lit $_a', 'lit $_b', 'écrit $_a $_cleR1', 'lit $_a']);
      expect(suivies().estSuivie(_cleR1), isTrue);
    });

    test('sans session : aucune ligne, étoile inactive, rien écrit ni lu', () async {
      suivies().basculerCourse(_r1);
      await suivies().ecrituresTerminees();
      store.journal.clear();
      ouvrir(null);
      c.read(coursesSuiviesProvider);
      await _tours();
      expect(etat().lignes, isEmpty);
      expect(etat().charge, isFalse);
      suivies().basculerCourse(_course(numero: 5));
      suivies().nePlusSuivre(_cleR1);
      suivies().actualiserInstantanes([_course(hippodrome: 'PARIS-VINCENNES')]);
      await _tours();
      await suivies().ecrituresTerminees();
      expect(store.journal, isEmpty);
      expect(etat().lignes, isEmpty);
      // Session rouverte : les instantanés d'avant ne sont pas appliqués.
      ouvrir(_a);
      c.read(coursesSuiviesProvider);
      await _tours();
      expect(etat()[_cleR1]!.hippodrome, 'VINCENNES');
    });

    test('identifiant vide : comme sans session, rien lu ni écrit', () async {
      store.journal.clear();
      ouvrir('');
      c.read(coursesSuiviesProvider);
      await _tours();
      expect(etat().charge, isFalse);
      suivies().basculerCourse(_r1);
      await suivies().ecrituresTerminees();
      expect(store.journal, isEmpty);
      expect(etat().lignes, isEmpty);
    });

    test("file d'écritures d'un compte retirée une fois vide", () async {
      store.ecritures[_a] = Completer();
      suivies().basculerCourse(_r1);
      suivies().basculerCourse(_r1);
      expect(suivies().comptesEnEcriture, [_a]);
      store.ecritures[_a]!.complete();
      await suivies().ecrituresTerminees();
      await _tours();
      expect(suivies().comptesEnEcriture, isEmpty);
      expect(store.parCompte[_a]![_cleR1]!.suivie, isFalse);
    });

    test('cache indisponible : étoile utilisable pendant la session, par compte', () async {
      store.enPanne = true;
      ouvrir(_b);
      c.read(coursesSuiviesProvider);
      await _tours();
      ouvrir(_a);
      c.read(coursesSuiviesProvider);
      await _tours();
      expect(etat().charge, isTrue);
      suivies().basculerCourse(_r1);
      await suivies().ecrituresTerminees();
      expect(suivies().estSuivie(_cleR1), isTrue);
      ouvrir(_b);
      c.read(coursesSuiviesProvider);
      await _tours();
      expect(etat().charge, isTrue);
      expect(suivies().estSuivie(_cleR1), isFalse);
    });
  });

  group('session réelle', () {
    const numeroA = '+237677123456';
    const numeroB = '+237677000000';

    Future<(ProviderContainer, _Store)> lancer(Horloge horloge) async {
      SharedPreferences.setMockInitialValues({});
      final store = _Store();
      final c = ProviderContainer(overrides: [
        sharedPreferencesProvider.overrideWithValue(await SharedPreferences.getInstance()),
        palierFixe(),
        coursesSuiviesStoreProvider.overrideWithValue(store),
        ...overridesAuth(store: MemorySessionStore(), horloge: horloge),
      ]);
      addTearDown(c.dispose);
      c.listen(coursesSuiviesProvider, (_, _) {});
      await c.read(authProvider.future);
      await _tours();
      return (c, store);
    }

    Future<void> connecter(ProviderContainer c, String numero) async {
      final n = c.read(authProvider.notifier);
      await n.demanderCode(numero);
      expect(await n.verifierCode(numero, '123456'), isA<SessionOuverte>());
      await _tours();
    }

    test('verrouillage par PIN : même liste, aucune relecture', () async {
      final horloge = Horloge();
      final (c, store) = await lancer(horloge);
      await connecter(c, numeroA);
      final n = c.read(authProvider.notifier);
      await n.definirPin('4821');
      await _tours();
      c.read(coursesSuiviesProvider.notifier).basculerCourse(_r1);
      final avant = c.read(coursesSuiviesProvider);
      final lectures = store.journal.where((e) => e.startsWith('lit')).length;

      n.passerEnArrierePlan();
      horloge.avancer(DELAI_VERROUILLAGE);
      n.revenirAuPremierPlan();
      expect(c.read(authProvider).value!.porte, Porte.verrouillee);
      await _tours();
      expect(c.read(coursesSuiviesProvider), same(avant));
      await n.deverrouiller('4821');
      await _tours();
      expect(c.read(coursesSuiviesProvider), same(avant));
      expect(store.journal.where((e) => e.startsWith('lit')).length, lectures);
    });

    test('déconnexion et « Code oublié ? » gardent les lignes ; B ne les voit pas', () async {
      final (c, store) = await lancer(Horloge());
      final idA = compteIdDemo(numeroA);
      await connecter(c, numeroA);
      c.read(coursesSuiviesProvider.notifier).basculerCourse(_r1);
      await c.read(coursesSuiviesProvider.notifier).ecrituresTerminees();

      await c.read(authProvider.notifier).seDeconnecter();
      await _tours();
      expect(c.read(coursesSuiviesProvider).lignes, isEmpty);
      expect(c.read(coursesSuiviesProvider).charge, isFalse);
      expect(store.parCompte[idA]![_cleR1]!.suivie, isTrue);

      await connecter(c, numeroB);
      expect(c.read(coursesSuiviesProvider).charge, isTrue);
      expect(c.read(coursesSuiviesProvider).lignes, isEmpty);
      await c.read(authProvider.notifier).seReconnecter();
      await _tours();
      expect(c.read(coursesSuiviesProvider).lignes, isEmpty);

      await connecter(c, numeroA);
      expect(c.read(coursesSuiviesProvider.notifier).estSuivie(_cleR1), isTrue);
      expect(store.parCompte.keys, [idA]);
    });
  });

  group('vraie app', () {
    final etoile = find.byKey(const Key('etoile-suivi-course'));
    final section = find.byKey(const Key('section-courses-suivies'));
    final ligneSuivie = find.text('R1 C4 · VINCENNES');
    final course = CourseSummary(
      id: 9,
      date: DateTime(2026, 11, 17),
      heureDepart: DateTime(2026, 11, 17, 14, 5).toUtc(),
      hippodrome: 'VINCENNES',
      discipline: 'ATTELE',
      distance: 2700,
      nbPartants: 5,
      finalisee: false,
      source: 'pmu',
      numeroReunion: 1,
      numeroCourse: 4,
      cleCourse: '20261117-R1-C4',
    );

    Future<void> toucher(WidgetTester tester, Finder f) async {
      await tester.ensureVisible(f);
      await tester.pump();
      await tester.tap(f);
      await attendre(tester);
    }

    Future<void> pumpVraieApp(WidgetTester tester, SessionStore sessions, Horloge horloge) async {
      tester.view.physicalSize = const Size(390, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.reset);
      SharedPreferences.setMockInitialValues({});
      final prefs = await SharedPreferences.getInstance();
      // Nouvelle portée à chaque lancement : un redémarrage de l'app.
      await tester.pumpWidget(const SizedBox());
      await tester.pumpWidget(
        ProviderScope(
          key: UniqueKey(),
          retry: (_, _) => null,
          overrides: [
            sharedPreferencesProvider.overrideWithValue(prefs),
            ...overridesAuth(store: sessions, horloge: horloge),
            courseRepositoryProvider.overrideWithValue(_Repo([course])),
          ],
          child: const PredictionHippiqueApp(),
        ),
      );
      await attendre(tester);
    }

    Future<void> entrer(WidgetTester tester, String numero) async {
      await connexion(tester, numero.substring(4));
      await taperPin(tester, '4821');
      await tester.tap(find.text('CONTINUER'));
      await tester.pump();
      await taperPin(tester, '4821');
      await attendre(tester);
    }

    Future<void> sortir(WidgetTester tester) async {
      await ouvrirProfil(tester);
      await toucher(tester, find.text('Se déconnecter'));
      await tester.tap(find.text('Se déconnecter').last);
      await attendre(tester);
      expect(find.text('Votre numéro de téléphone'), findsOneWidget);
    }

    testWidgets('A suit une course, se déconnecte ; B ne la voit pas ; A la retrouve, même après un redémarrage',
        (tester) async {
      sqfliteFfiInit();
      // Sans isolat : les tests widget simulent le temps.
      final db = await databaseFactoryFfiNoIsolate.openDatabase(
        inMemoryDatabasePath,
        options: DatabaseHelper.optionsOuverture(horloge: () => DateTime(2026, 11, 17, 10)),
      );
      addTearDown(db.close);
      DatabaseHelper.instance.setDatabaseForTesting(db);
      addTearDown(DatabaseHelper.instance.reinitialiserPourTests);
      final sessions = MemorySessionStore();
      final horloge = Horloge();
      await pumpVraieApp(tester, sessions, horloge);

      // A (Expert) : programme -> Configuration -> Liste des partants.
      await entrer(tester, '+237677123456');
      expect(section, findsNothing);
      await toucher(tester, find.byKey(const ValueKey('course-9')));
      await toucher(tester, find.text('Voir les partants'));
      expect(find.byType(HorseListScreen), findsOneWidget);
      await toucher(tester, etoile);
      expect(find.text('Suivie'), findsOneWidget);
      await tester.pageBack();
      await attendre(tester);
      await tester.pageBack();
      await attendre(tester);
      expect(ligneSuivie, findsOneWidget);
      await sortir(tester);

      // B (Gratuit) : aucune section ; la course ouverte n'est pas suivie.
      await entrer(tester, '+237677000000');
      expect(section, findsNothing);
      await toucher(tester, find.byKey(const ValueKey('course-9')));
      expect(find.byType(HorseListScreen), findsOneWidget);
      expect(find.text('Suivre'), findsOneWidget);
      await tester.pageBack();
      await attendre(tester);
      await sortir(tester);

      // Retour de A.
      await entrer(tester, '+237677123456');
      expect(section, findsOneWidget);
      expect(ligneSuivie, findsOneWidget);

      // Redémarrage : session de A gardée, PIN demandé.
      await pumpVraieApp(tester, sessions, horloge);
      await taperPin(tester, '4821');
      await attendre(tester);
      expect(ligneSuivie, findsOneWidget);

      final lignes = await db.query('course_suivie');
      expect(lignes.map((r) => (r['compte_id'], r['cle_course'], r['suivie'])), [
        (compteIdDemo('+237677123456'), '20261117-R1-C4', 1),
      ]);
    });
  });
}

class _Repo extends CourseRepository {
  final List<CourseSummary> programme;
  _Repo(this.programme) : super(ApiClient());

  @override
  Future<ProgrammeResult> programmeDuJour(DateTime date) async =>
      ProgrammeResult(courses: programme, fromCache: true);

  @override
  Future<ProgrammeResult> rafraichirProgramme(DateTime date) async =>
      ProgrammeResult(courses: programme, fromCache: false);

  @override
  Future<List<Horse>> partants(int courseId) async => [
        for (var i = 1; i <= 5; i++) Horse(nom: 'CHEVAL $i', numPmu: i, age: 5, cote: 3.0 + i),
      ];
}
