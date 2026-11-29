// Pronostic publié (spec-pronostic-publie-visible) : en-têtes, indisponible,
// Réessayer, Résultats Gratuit et action « Pronostic publié » de Partants.
// Le fuseau est injecté (Africa/Douala, UTC+1) pour ne pas dépendre de la
// machine de test.

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:prediction_hippique/data/remote/api_client.dart';
import 'package:prediction_hippique/data/remote/compte_api.dart';
import 'package:prediction_hippique/data/remote/offres_api.dart';
import 'package:prediction_hippique/models/horse.dart';
import 'package:prediction_hippique/models/pronostic_publie.dart';
import 'package:prediction_hippique/providers/horses_provider.dart';
import 'package:prediction_hippique/providers/palier_provider.dart';
import 'package:prediction_hippique/providers/params_provider.dart';
import 'package:prediction_hippique/providers/pronostic_provider.dart';
import 'package:prediction_hippique/screens/horse_list_screen.dart';
import 'package:prediction_hippique/screens/pronostic_publie_screen.dart';
import 'package:prediction_hippique/screens/results_screen.dart';
import 'package:prediction_hippique/widgets/pronostic_publie_view.dart';

import '../auth/auth_test_helpers.dart';
import '../paliers/paliers_test_helpers.dart';

/// Africa/Douala : UTC+1 toute l'année.
DateTime _douala(DateTime d) => d.toUtc().add(const Duration(hours: 1));

Map<String, dynamic> _json({
  String horizon = 'h30',
  String publieLe = '2026-11-29T13:35:00+00:00',
  bool degrade = false,
}) => {
  'course_id': 9,
  'horizon': horizon,
  'publie_le': publieLe,
  'degrade': degrade,
  // Volontairement dans le désordre : l'app suit le rang du serveur.
  'chevaux': [
    {'num_pmu': 2, 'nom': 'BRAVO', 'probabilite': 0.3, 'rang': 2},
    {'num_pmu': 5, 'nom': 'ECHO', 'probabilite': 0.5, 'rang': 1},
    {'num_pmu': 1, 'nom': 'ALPHA', 'probabilite': 0.2, 'rang': 3},
  ],
};

class _FauxApi implements PronosticPublieApi {
  Object? reponse;
  final appels = <int>[];
  _FauxApi(this.reponse);

  @override
  Future<PronosticPublie?> getPronosticPublie(int courseId) async {
    appels.add(courseId);
    final r = reponse;
    if (r is Exception) throw r;
    return r as PronosticPublie?;
  }
}

Future<ProviderContainer> _pump(
  WidgetTester tester,
  Widget ecran, {
  required _FauxApi api,
  int? courseId = 9,
  String palier = palierExpert,
}) async {
  tester.view.physicalSize = const Size(800, 2400);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.reset);
  SharedPreferences.setMockInitialValues({});
  final prefs = await SharedPreferences.getInstance();
  final c = ProviderContainer(
    overrides: [
      sharedPreferencesProvider.overrideWithValue(prefs),
      palierProvider.overrideWith(() => PalierFixe(palier)),
      ...overridesAuth(store: await storeAvecSession(), web: true),
      pronosticPublieApiProvider.overrideWithValue(api),
      versHeureLocaleProvider.overrideWithValue(_douala),
    ],
  );
  addTearDown(c.dispose);
  // setAll efface la référence : le courseId vient après, comme à l'ouverture d'une course.
  c.read(horsesProvider.notifier).setAll([Horse(nom: 'CHEVAL 1')]);
  if (courseId != null) c.read(pronosticContextProvider.notifier).courseChargee(courseId);
  await tester.pumpWidget(UncontrolledProviderScope(container: c, child: MaterialApp(home: ecran)));
  await tester.pump();
  await tester.pump();
  return c;
}

void main() {
  group('modèle', () {
    test('fromJson : instant gardé en UTC, chevaux triés par rang', () {
      final p = PronosticPublie.fromJson(_json());
      expect(p.horizon, 'h30');
      expect(p.publieLe.isUtc, isTrue);
      expect(p.publieLe, DateTime.utc(2026, 11, 29, 13, 35));
      expect(p.chevaux.map((c) => c.numPmu), [5, 2, 1]);
      expect(p.degrade, isFalse);
    });

    test('en-têtes : matin et horizon de cotes', () {
      expect(enTetePronosticPublie('matin', DateTime(2026, 11, 29, 8)), 'Pronostic du matin (8 h 00)');
      expect(enTetePronosticPublie('h30', DateTime(2026, 11, 29, 14, 35)), 'Pronostic de 14 h 35 · H-30');
      expect(enTetePronosticPublie('h10', DateTime(2026, 11, 29, 9, 5)), 'Pronostic de 9 h 05 · H-10');
    });
  });

  group('vue', () {
    const ecran = PronosticPublieScreen(courseId: 9);

    testWidgets('H-30 : en-tête à l’heure de Douala, classement par rang', (tester) async {
      await _pump(tester, ecran, api: _FauxApi(PronosticPublie.fromJson(_json())));
      expect(find.text('Pronostic de 14 h 35 · H-30'), findsOneWidget);
      expect(find.text(mentionDonneesIncompletes), findsNothing);
      final y = [5, 2, 1].map((n) => tester.getTopLeft(find.byKey(ValueKey('pronostic-publie-$n'))).dy).toList();
      expect(y[0] < y[1] && y[1] < y[2], isTrue);
      expect(find.text('ECHO'), findsOneWidget);
      expect(find.text('Modèle 50.0 %'), findsOneWidget);
    });

    testWidgets('matin : « Pronostic du matin (8 h 00) »', (tester) async {
      await _pump(
        tester,
        ecran,
        api: _FauxApi(PronosticPublie.fromJson(_json(horizon: 'matin', publieLe: '2026-11-29T07:00:00Z'))),
      );
      expect(find.text('Pronostic du matin (8 h 00)'), findsOneWidget);
    });

    testWidgets('dégradé : « données incomplètes »', (tester) async {
      await _pump(tester, ecran, api: _FauxApi(PronosticPublie.fromJson(_json(degrade: true))));
      expect(find.text(mentionDonneesIncompletes), findsOneWidget);
    });

    testWidgets('aucun pronostic publié : indisponible, sans Réessayer', (tester) async {
      await _pump(tester, ecran, api: _FauxApi(null));
      expect(find.text(messagePronosticPublieIndisponible), findsOneWidget);
      expect(find.text('Réessayer'), findsNothing);
      expect(find.byType(Card), findsNothing);
    });

    testWidgets('pronostic sans partant : indisponible, ni en-tête ni Réessayer', (tester) async {
      final vide = PronosticPublie.fromJson({..._json(), 'chevaux': <Object>[]});
      await _pump(tester, ecran, api: _FauxApi(vide));
      expect(find.text(messagePronosticPublieIndisponible), findsOneWidget);
      expect(find.textContaining('Pronostic de'), findsNothing);
      expect(find.text('Réessayer'), findsNothing);
      expect(find.byType(Card), findsNothing);
    });

    testWidgets('erreur réseau : message de connexion + Réessayer, qui relit', (tester) async {
      final api = _FauxApi(Exception('réseau'));
      await _pump(tester, ecran, api: api);
      expect(find.text(messagePronosticPublieErreur), findsOneWidget);
      expect(find.text(messagePronosticPublieIndisponible), findsNothing);
      expect(find.text('Réessayer'), findsOneWidget);
      expect(api.appels, [9]);

      api.reponse = PronosticPublie.fromJson(_json());
      await tester.tap(find.text('Réessayer'));
      await tester.pump();
      await tester.pump();
      expect(api.appels, [9, 9]);
      expect(find.text('Pronostic de 14 h 35 · H-30'), findsOneWidget);
      expect(find.text('Réessayer'), findsNothing);
      expect(find.text(messagePronosticPublieErreur), findsNothing);
    });
  });

  group('Résultats Gratuit', () {
    testWidgets('course du programme : pronostic publié, verrous conservés', (tester) async {
      await _pump(tester, const ResultsScreen(),
          api: _FauxApi(PronosticPublie.fromJson(_json())), palier: palierGratuit);
      expect(find.text('Pronostic de 14 h 35 · H-30'), findsOneWidget);
      expect(find.text(messagePronosticIndisponible), findsNothing);
      expect(find.text('Voir les offres'), findsNWidgets(2));
    });

    testWidgets('course importée ou saisie : message indisponible, aucun appel', (tester) async {
      final api = _FauxApi(PronosticPublie.fromJson(_json()));
      await _pump(tester, const ResultsScreen(), api: api, courseId: null, palier: palierGratuit);
      expect(find.text(messagePronosticIndisponible), findsOneWidget);
      expect(api.appels, isEmpty);
    });
  });

  group('Partants', () {
    for (final palier in [palierGratuit, palierTurfiste, palierExpert]) {
      testWidgets('$palier : « Pronostic publié » ouvre la vue', (tester) async {
        await _pump(tester, const HorseListScreen(),
            api: _FauxApi(PronosticPublie.fromJson(_json())), palier: palier);
        await tester.tap(find.byTooltip('Pronostic publié'));
        await tester.pumpAndSettle();
        expect(find.byType(PronosticPublieScreen), findsOneWidget);
        expect(find.text('Pronostic de 14 h 35 · H-30'), findsOneWidget);
      });
    }

    testWidgets('course sans courseId : pas d’action « Pronostic publié »', (tester) async {
      await _pump(tester, const HorseListScreen(), api: _FauxApi(null), courseId: null);
      expect(find.byTooltip('Pronostic publié'), findsNothing);
    });
  });
}
