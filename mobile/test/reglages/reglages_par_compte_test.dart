// spec-reglages-par-compte : réglages du moteur par compte sur l'appareil,
// reprise de l'ancienne clé commune, ligne « Paramètres du moteur » de Profil.

import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:prediction_hippique/data/local/courses_suivies_store.dart';
import 'package:prediction_hippique/data/local/database_helper.dart';
import 'package:prediction_hippique/data/local/session_store.dart';
import 'package:prediction_hippique/data/remote/api_client.dart';
import 'package:prediction_hippique/data/remote/appairage_api.dart';
import 'package:prediction_hippique/data/remote/auth_api.dart';
import 'package:prediction_hippique/data/remote/compte_api.dart';
import 'package:prediction_hippique/main.dart';
import 'package:prediction_hippique/models/course_suivie.dart';
import 'package:prediction_hippique/models/engine_params.dart';
import 'package:prediction_hippique/models/horse.dart';
import 'package:prediction_hippique/providers/api_provider.dart';
import 'package:prediction_hippique/providers/auth_provider.dart';
import 'package:prediction_hippique/providers/courses_suivies_provider.dart';
import 'package:prediction_hippique/providers/horses_provider.dart';
import 'package:prediction_hippique/providers/palier_provider.dart';
import 'package:prediction_hippique/providers/params_provider.dart';
import 'package:prediction_hippique/providers/pronostic_provider.dart';
import 'package:prediction_hippique/providers/results_provider.dart';
import 'package:prediction_hippique/repository/course_repository.dart';
import 'package:prediction_hippique/screens/profil_screen.dart';
import 'package:prediction_hippique/screens/settings_screen.dart';
import 'package:prediction_hippique/screens/web_shell.dart';
import 'package:prediction_hippique/widgets/locked_feature.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

import '../auth/auth_test_helpers.dart';
import '../compte/compte_test_helpers.dart';
import '../paliers/paliers_test_helpers.dart';

const _a = '+237677123456';
const _b = '+237677000000';

/// Même forme masquée que [_b].
const _b2 = '+237611111100';

const _heritier = 'reglages_heritier';

String _cle(String numero) => 'engine_params.${compteIdDemo(numero)}';
String _json(double bankroll) => jsonEncode(EngineParams(bankroll: bankroll).toJson());

/// Comme le plugin : le cache est modifié même si l'écriture échoue.
class _Prefs extends Fake implements SharedPreferences {
  final Map<String, Object> cache;
  final Map<String, Object> disque;
  bool ecritureEnPanne = false;
  bool leve = false;
  final Set<String> clesEnPanne = {};
  bool suppressionEnPanne = false;

  /// Ordre des écritures et suppressions réussies.
  final List<String> journal = [];
  Completer<void>? attente;

  _Prefs(Map<String, Object> valeurs) : cache = {...valeurs}, disque = {...valeurs};

  /// Redémarrage : seul le disque reste.
  _Prefs redemarrer() => _Prefs(disque);

  @override
  Object? get(String key) => cache[key];
  @override
  String? getString(String key) => cache[key] as String?;
  @override
  bool containsKey(String key) => cache.containsKey(key);
  @override
  Set<String> getKeys() => cache.keys.toSet();

  @override
  Future<bool> setString(String key, String value) async {
    cache[key] = value;
    await attente?.future;
    if (leve) throw Exception('disque plein');
    if (ecritureEnPanne || clesEnPanne.contains(key)) return false;
    disque[key] = value;
    journal.add('écrit $key');
    return true;
  }

  @override
  Future<bool> remove(String key) async {
    cache.remove(key);
    if (suppressionEnPanne) return false;
    disque.remove(key);
    journal.add('supprimé $key');
    return true;
  }
}

class _Pronostics implements PronosticsApi {
  final List<Map<String, Object?>> envoyes = [];

  @override
  Future<void> envoyerPronostic(Map<String, Object?> pronostic) async => envoyes.add(pronostic);
}

class _ProfilEnPanne extends FauxCompteApi {
  _ProfilEnPanne() : super(web: true);

  @override
  Future<ProfilCompte> lireProfil() async => throw Exception('réseau');
}

class _ProfilSansReponse extends FauxCompteApi {
  _ProfilSansReponse() : super(web: true);

  @override
  Future<ProfilCompte> lireProfil() => Completer<ProfilCompte>().future;
}

class _Repo extends CourseRepository {
  _Repo() : super(ApiClient());

  @override
  Future<ProgrammeResult> programmeDuJour(DateTime date) async => ProgrammeResult(courses: [], fromCache: true);
}

class _Suivies implements CoursesSuiviesStore {
  @override
  Future<List<CourseSuivie>> lireCoursesSuivies(String compteId) async => [];

  @override
  Future<void> enregistrerCourseSuivie(String compteId, CourseSuivie course) async {}
}

Future<void> _tours() => Future<void>.delayed(Duration.zero);

void main() {
  Future<ProviderContainer> lancer(
    SharedPreferences prefs, {
    MemorySessionStore? store,
    PronosticsApi? pronostics,
    Horloge? horloge,
  }) async {
    final c = ProviderContainer(
      overrides: [
        sharedPreferencesProvider.overrideWithValue(prefs),
        palierFixe(),
        if (pronostics != null) pronosticsApiProvider.overrideWithValue(pronostics),
        ...overridesAuth(store: store ?? MemorySessionStore(), horloge: horloge),
      ],
    );
    addTearDown(c.dispose);
    c.listen(engineParamsProvider, (_, _) {});
    await c.read(authProvider.future);
    await _tours();
    return c;
  }

  Future<void> connecter(ProviderContainer c, String numero) async {
    final n = c.read(authProvider.notifier);
    await n.demanderCode(numero);
    expect(await n.verifierCode(numero, '123456'), isA<SessionOuverte>());
    await _tours();
  }

  Future<void> changerPour(ProviderContainer c, String numero) async {
    await c.read(authProvider.notifier).seDeconnecter();
    await _tours();
    await connecter(c, numero);
  }

  double bankroll(ProviderContainer c) => c.read(engineParamsProvider).bankroll;
  void regler(ProviderContainer c, double v) =>
      c.read(engineParamsProvider.notifier).update(c.read(engineParamsProvider).copyWith(bankroll: v));

  group('compteId', () {
    Future<String> parSms(String numero) async {
      final api = FauxAuthApi();
      await api.demanderCode(numero, CGU_VERSION_PROVISOIRE);
      return (await api.verifierCode(numero, '123456') as SessionOuverte).compteId;
    }

    Future<String> parQr(String numero) async {
      final api = FauxAppairageApi(numero: numero);
      final a = await api.creer();
      api.approuverDemo(a.id);
      return (await api.statut(a.id) as AppairageApprouve).session.compteId;
    }

    test('SMS et QR : même identifiant, stable, sans le numéro', () async {
      expect(await parSms(_a), await parQr(_a));
      expect(await parSms(_a), await parSms(_a));
      // Valeur figée : la changer ferait perdre les réglages au redémarrage.
      expect(compteIdDemo(_a), '40eebae2ce03f37d4da298c41849ab0f');
      expect(await parSms(_a), compteIdDemo(_a));
      expect(await parSms(_a), matches(RegExp(r'^[0-9a-f]{32}$')));
      expect(await parSms(_a), isNot(contains('677123456')));
    });

    test('même masque : identifiants différents', () async {
      expect(masquerNumero(_b), masquerNumero(_b2));
      expect(await parSms(_b), isNot(await parSms(_b2)));
    });

    test('porté par toutes les portes avec session, nul sans session', () async {
      final horloge = Horloge();
      final store = MemorySessionStore();
      final c = await lancer(_Prefs({}), store: store, horloge: horloge);
      final id = compteIdDemo(_a);
      EtatAuth etat() => c.read(authProvider).value!;
      expect(etat().compteId, isNull);
      await connecter(c, _a);
      expect((etat().porte, etat().compteId), (Porte.choixPin, id));
      final n = c.read(authProvider.notifier);
      await n.definirPin('4821');
      expect((etat().porte, etat().compteId), (Porte.ouverte, id));
      n.passerEnArrierePlan();
      horloge.avancer(DELAI_VERROUILLAGE);
      n.revenirAuPremierPlan();
      expect((etat().porte, etat().compteId), (Porte.verrouillee, id));
      await n.deverrouiller('0000');
      expect((etat().porte, etat().compteId), (Porte.verrouillee, id));
      await n.deverrouiller('4821');
      expect((etat().porte, etat().compteId), (Porte.ouverte, id));

      final c2 = await lancer(_Prefs({}), store: store);
      expect(c2.read(authProvider).value!.porte, Porte.verrouillee);
      expect(c2.read(compteIdProvider), id);

      await n.seReconnecter();
      expect(etat().compteId, isNull);
    });
  });

  group('réglages par compte', () {
    test('deux comptes, puis retour, même après un redémarrage', () async {
      final prefs = _Prefs({});
      final c = await lancer(prefs);
      await connecter(c, _a);
      c.read(engineParamsProvider.notifier).update(
        const EngineParams(bankroll: 500, fractionKelly: .5, contraste: 9),
      );
      await changerPour(c, _b);
      expect(bankroll(c), 100);
      expect(c.read(engineParamsProvider).fractionKelly, .25);
      regler(c, 70);
      await changerPour(c, _a);
      expect(bankroll(c), 500);
      expect(c.read(engineParamsProvider).fractionKelly, .5);
      expect(c.read(engineParamsProvider).contraste, 9);
      await _tours();

      final c2 = await lancer(prefs.redemarrer());
      expect(bankroll(c2), 100);
      await connecter(c2, _a);
      expect(bankroll(c2), 500);
      await changerPour(c2, _b);
      expect(bankroll(c2), 70);
    });

    test('même masque : réglages séparés', () async {
      final c = await lancer(_Prefs({}));
      await connecter(c, _b);
      regler(c, 500);
      await changerPour(c, _b2);
      expect(bankroll(c), 100);
      await changerPour(c, _b);
      expect(bankroll(c), 500);
    });

    test('SMS puis QR : mêmes réglages', () async {
      final c = await lancer(_Prefs({}));
      await connecter(c, _a);
      regler(c, 500);
      final n = c.read(authProvider.notifier);
      await n.seDeconnecter();
      final qr = FauxAppairageApi();
      final a = await qr.creer();
      qr.approuverDemo(a.id);
      await n.ouvrirSessionAppairee((await qr.statut(a.id) as AppairageApprouve).session);
      expect(bankroll(c), 500);
    });

    test('« Code oublié ? » garde les valeurs enregistrées', () async {
      final c = await lancer(_Prefs({}));
      await connecter(c, _a);
      regler(c, 500);
      await c.read(authProvider.notifier).seReconnecter();
      expect(bankroll(c), 100);
      await connecter(c, _a);
      expect(bankroll(c), 500);
    });

    test('valeur illisible : défauts pour ce compte, les autres intacts', () async {
      for (final corrompu in <Object>['pas du json', '[1]', 12]) {
        final c = await lancer(_Prefs({_cle(_a): corrompu, _cle(_b): _json(70)}));
        await connecter(c, _a);
        expect(bankroll(c), 100);
        await changerPour(c, _b);
        expect(bankroll(c), 70);
      }
    });

    test('sans session : défauts, rien écrit, résultat non périmé', () async {
      final prefs = _Prefs({'engine_params': _json(500)});
      final c = await lancer(prefs);
      c.read(horsesProvider.notifier).setAll([Horse(nom: 'C1', numPmu: 1, cote: 3)]);
      c.read(resultsProvider.notifier).calculer();
      expect(c.read(resultsProvider), isNotNull);
      regler(c, 300);
      c.read(engineParamsProvider.notifier).reset();
      await _tours();
      expect(bankroll(c), 100);
      expect(c.read(resultsProvider)!.isStale, isFalse);
      expect(prefs.journal, isEmpty);
      expect(prefs.disque, {'engine_params': _json(500)});
    });

    for (final v in [double.infinity, double.nan]) {
      test('valeur non finie ($v) : rien écrit, aucune exception, résultat périmé', () async {
        final prefs = _Prefs({_cle(_a): _json(70)});
        final c = await lancer(prefs);
        await connecter(c, _a);
        c.read(horsesProvider.notifier).setAll([Horse(nom: 'C1', numPmu: 1, cote: 3)]);
        c.read(resultsProvider.notifier).calculer();
        regler(c, v);
        await _tours();
        expect(c.read(resultsProvider)!.isStale, isTrue);
        expect(prefs.disque, {_cle(_a): _json(70)});
      });
    }

    test('session en cours de lecture : défauts, rien écrit', () async {
      final prefs = _Prefs({_cle(_a): _json(500)});
      final c = ProviderContainer(
        overrides: [
          sharedPreferencesProvider.overrideWithValue(prefs),
          palierFixe(),
          ...overridesAuth(store: await storeAvecSession(compteId: compteIdDemo(_a)), web: true),
        ],
      );
      addTearDown(c.dispose);
      c.listen(engineParamsProvider, (_, _) {});
      expect(c.read(authProvider).isLoading, isTrue);
      regler(c, 300);
      expect(bankroll(c), 100);
      expect(prefs.journal, isEmpty);
      await c.read(authProvider.future);
      expect(bankroll(c), 500);
    });

    test('verrouillage par PIN : rien ne change ni ne se relit', () async {
      final horloge = Horloge();
      final c = await lancer(_Prefs({}), horloge: horloge);
      await connecter(c, _a);
      final n = c.read(authProvider.notifier);
      await n.definirPin('4821');
      regler(c, 500);
      final avant = c.read(engineParamsProvider);
      n.passerEnArrierePlan();
      horloge.avancer(DELAI_VERROUILLAGE);
      n.revenirAuPremierPlan();
      expect(c.read(authProvider).value!.porte, Porte.verrouillee);
      expect(c.read(engineParamsProvider), same(avant));
      await n.deverrouiller('4821');
      expect(c.read(engineParamsProvider), same(avant));
    });

    test('enregistrer périme ; charger un autre compte n\'envoie aucun pronostic', () async {
      final api = _Pronostics();
      final c = await lancer(_Prefs({_cle(_b): _json(70)}), pronostics: api);
      await connecter(c, _a);
      c.read(horsesProvider.notifier).setAll([for (var i = 1; i <= 3; i++) Horse(nom: 'C$i', numPmu: i, cote: 3.0 + i)]);
      c.read(pronosticContextProvider.notifier).courseChargee(42);
      c.read(resultsProvider.notifier).calculer();
      expect(api.envoyes, hasLength(1));
      expect(c.read(resultsProvider)!.isStale, isFalse);
      regler(c, 500);
      expect(c.read(resultsProvider)!.isStale, isTrue);
      await changerPour(c, _b);
      expect(bankroll(c), 70);
      expect(api.envoyes, hasLength(1));
    });
  });

  test('changement de compte : le résultat de A est effacé', () async {
    final c = ProviderContainer(
      overrides: [
        sharedPreferencesProvider.overrideWithValue(_Prefs({})),
        pronosticsApiProvider.overrideWithValue(_Pronostics()),
        ...overridesAuth(store: MemorySessionStore(), web: true),
      ],
    );
    addTearDown(c.dispose);
    c.listen(palierProvider, (_, _) {});
    c.listen(resultsProvider, (_, _) {});
    c.listen(engineParamsProvider, (_, _) {});
    await c.read(authProvider.future);
    await connecter(c, _a);
    await _tours();
    c.read(horsesProvider.notifier).setAll([Horse(nom: 'C1', numPmu: 1, cote: 3)]);
    c.read(resultsProvider.notifier).calculer();
    expect(c.read(resultsProvider), isNotNull);
    await changerPour(c, _b);
    expect(c.read(resultsProvider), isNull);
  });

  test('session sans compteId fermée : cache de courses intact', () async {
    TestWidgetsFlutterBinding.ensureInitialized();
    sqfliteFfiInit();
    final db = await databaseFactoryFfi.openDatabase(
      inMemoryDatabasePath,
      options: DatabaseHelper.optionsOuverture(horloge: () => DateTime(2026, 11, 25)),
    );
    addTearDown(db.close);
    DatabaseHelper.instance.setDatabaseForTesting(db);
    addTearDown(DatabaseHelper.instance.reinitialiserPourTests);
    await db.insert('historique_performances', {'cheval_id': 42, 'hippodrome': 'CABOURG', 'rang': 3});
    await db.insert('programme_courses', {
      'id': 7,
      'date': '2026-11-25',
      'hippodrome': 'VINCENNES',
      'discipline': 'ATTELE',
      'finalisee': 0,
      'source': 'pmu',
    });
    await db.insert('course_suivie', {
      'cle_course': 'cle',
      'suivie': 1,
      'modifiee_le': '2026-11-25T09:00:00Z',
      'date': '2026-11-25',
      'hippodrome': 'VINCENNES',
    });
    FlutterSecureStorage.setMockInitialValues({
      'auth.session': '{"accessToken":"a","refreshToken":"r","numeroMasque":"$masqueExpert"}',
    });
    final c = ProviderContainer(overrides: overridesAuth(store: SecureSessionStore()));
    addTearDown(c.dispose);
    expect((await c.read(authProvider.future)).porte, Porte.aucuneSession);
    expect(await const FlutterSecureStorage().readAll(), isEmpty);
    for (final table in ['historique_performances', 'programme_courses', 'course_suivie']) {
      expect(await db.query(table), hasLength(1), reason: table);
    }
  });

  group('reprise de l\'ancienne clé', () {
    test('A hérite, B a les défauts, ancienne clé supprimée après la copie', () async {
      final prefs = _Prefs({'engine_params': _json(500)});
      final c = await lancer(prefs);
      await connecter(c, _a);
      expect(bankroll(c), 500);
      expect(prefs.journal, [
        'écrit $_heritier',
        'écrit ${_cle(_a)}',
        'supprimé engine_params',
        'supprimé $_heritier',
      ]);
      await changerPour(c, _b);
      expect(bankroll(c), 100);
      final c2 = await lancer(prefs.redemarrer());
      await connecter(c2, _b);
      expect(bankroll(c2), 100);
      await changerPour(c2, _a);
      expect(bankroll(c2), 500);
    });

    test('A a déjà ses valeurs : gardées, ancienne clé supprimée', () async {
      final prefs = _Prefs({'engine_params': _json(500), _cle(_a): _json(70)});
      final c = await lancer(prefs);
      await connecter(c, _a);
      expect(bankroll(c), 70);
      expect(prefs.disque, {_cle(_a): _json(70)});
      await changerPour(c, _b);
      expect(bankroll(c), 100);
    });

    for (final leve in [false, true]) {
      test('copie en échec (${leve ? 'exception' : 'refus'}) : ancienne clé gardée, jamais donnée à B', () async {
        final prefs = _Prefs({'engine_params': _json(500)})
          ..ecritureEnPanne = !leve
          ..leve = leve;
        final c = await lancer(prefs);
        await connecter(c, _a);
        expect(bankroll(c), 500);
        expect(prefs.disque, {'engine_params': _json(500)});
        await changerPour(c, _b);
        expect(bankroll(c), 100);
        regler(c, 70);
        // Retour de A, toujours en panne : rien n'est perdu.
        await changerPour(c, _a);
        expect(bankroll(c), 500);
        expect(prefs.disque, {'engine_params': _json(500)});
        // La panne cesse : la copie est refaite, puis l'ancienne supprimée.
        prefs
          ..ecritureEnPanne = false
          ..leve = false;
        await changerPour(c, _a);
        expect(prefs.disque, {_cle(_a): _json(500)});
      });
    }

    test('copie en échec puis réglage enregistré : ancienne clé supprimée', () async {
      final prefs = _Prefs({'engine_params': _json(500)})..ecritureEnPanne = true;
      final c = await lancer(prefs);
      await connecter(c, _a);
      prefs.ecritureEnPanne = false;
      regler(c, 600);
      await _tours();
      expect(prefs.disque, {_cle(_a): _json(600)});
    });

    test('copie en échec, B enregistre ses réglages : A retrouve 500, même session', () async {
      final prefs = _Prefs({'engine_params': _json(500)})..ecritureEnPanne = true;
      final c = await lancer(prefs);
      await connecter(c, _a);
      prefs.ecritureEnPanne = false;
      await changerPour(c, _b);
      regler(c, 70);
      await _tours();
      expect(prefs.disque, {
        'engine_params': _json(500),
        _heritier: compteIdDemo(_a),
        _cle(_b): _json(70),
      });
      await changerPour(c, _a);
      expect(bankroll(c), 500);
      expect(prefs.disque, {_cle(_a): _json(500), _cle(_b): _json(70)});
    });

    test('copie en échec, B enregistre, redémarrage, B d\'abord : A retrouve 500', () async {
      for (final marqueurEnPanne in [false, true]) {
        final prefs = _Prefs({'engine_params': _json(500)});
        if (marqueurEnPanne) {
          prefs.ecritureEnPanne = true;
        } else {
          prefs.clesEnPanne.add(_cle(_a));
        }
        final c = await lancer(prefs);
        await connecter(c, _a);
        expect(bankroll(c), 500);
        prefs.ecritureEnPanne = false;
        await changerPour(c, _b);
        regler(c, 70);
        await _tours();

        final prefs2 = prefs.redemarrer();
        final c2 = await lancer(prefs2);
        await connecter(c2, _b);
        expect(bankroll(c2), 70);
        expect(prefs2.disque['engine_params'], _json(500));
        await changerPour(c2, _a);
        expect(bankroll(c2), 500);
        expect(prefs2.disque, {_cle(_a): _json(500), _cle(_b): _json(70)});
      }
    });

    test('marqueur refusé : utilisable dans la session, ancienne clé gardée, aucune copie', () async {
      final prefs = _Prefs({'engine_params': _json(500)})..clesEnPanne.add(_heritier);
      final c = await lancer(prefs);
      await connecter(c, _a);
      expect(bankroll(c), 500);
      expect(prefs.disque, {'engine_params': _json(500)});
      await changerPour(c, _b);
      expect(bankroll(c), 100);
    });

    test('suppression ratée, A règle 600, redémarrage : B a 100, A retrouve 600', () async {
      final prefs = _Prefs({'engine_params': _json(500)})..suppressionEnPanne = true;
      final c = await lancer(prefs);
      await connecter(c, _a);
      regler(c, 600);
      await _tours();
      expect(prefs.disque, {
        'engine_params': _json(500),
        _heritier: compteIdDemo(_a),
        _cle(_a): _json(600),
      });
      final prefs2 = prefs.redemarrer();
      final c2 = await lancer(prefs2);
      await connecter(c2, _b);
      expect(bankroll(c2), 100);
      expect(prefs2.disque, {_cle(_a): _json(600)});
      await changerPour(c2, _a);
      expect(bankroll(c2), 600);
    });

    test('suppression ratée : retentée à l\'écriture suivante de l\'héritier', () async {
      final prefs = _Prefs({'engine_params': _json(500)})..suppressionEnPanne = true;
      final c = await lancer(prefs);
      await connecter(c, _a);
      prefs.suppressionEnPanne = false;
      regler(c, 600);
      await _tours();
      expect(prefs.disque, {_cle(_a): _json(600)});
    });

    test('valeurs propres illisibles : A hérite, sauf si l\'ancienne est réservée à un autre', () async {
      final prefs = _Prefs({'engine_params': _json(500), _cle(_a): 'pas du json'});
      final c = await lancer(prefs);
      await connecter(c, _a);
      expect(bankroll(c), 500);
      expect(prefs.disque, {_cle(_a): _json(500)});

      final prefs2 = _Prefs({
        'engine_params': _json(500),
        _heritier: compteIdDemo(_b),
        _cle(_a): 'pas du json',
      });
      final c2 = await lancer(prefs2);
      await connecter(c2, _a);
      expect(bankroll(c2), 100);
      await changerPour(c2, _b);
      expect(bankroll(c2), 500);
      expect(prefs2.disque, {_cle(_a): 'pas du json', _cle(_b): _json(500)});
    });

    test('copie en cours : B connecté entre-temps n\'hérite pas', () async {
      final attente = Completer<void>();
      final prefs = _Prefs({'engine_params': _json(500)})..attente = attente;
      final c = await lancer(prefs);
      await connecter(c, _a);
      expect(prefs.disque, {'engine_params': _json(500)});
      await changerPour(c, _b);
      expect(bankroll(c), 100);
      attente.complete();
      await _tours();
      expect(prefs.disque, {_cle(_a): _json(500)});
    });

    test('copie faite mais suppression ratée : B n\'hérite pas au lancement suivant', () async {
      final prefs = _Prefs({'engine_params': _json(500)})..suppressionEnPanne = true;
      final c = await lancer(prefs);
      await connecter(c, _a);
      expect(prefs.disque.keys, containsAll(['engine_params', _cle(_a)]));
      final prefs2 = prefs.redemarrer();
      final c2 = await lancer(prefs2);
      await connecter(c2, _b);
      expect(bankroll(c2), 100);
      expect(prefs2.disque, {_cle(_a): _json(500)});
    });

    test('ancienne valeur illisible : défauts, clé supprimée', () async {
      for (final corrompu in <Object>['pas du json', '[1]', 12]) {
        final prefs = _Prefs({'engine_params': corrompu});
        final c = await lancer(prefs);
        await connecter(c, _a);
        expect(bankroll(c), 100);
        expect(prefs.disque, isEmpty);
      }
    });
  });

  Future<ProviderContainer> pumpVraieApp(
    WidgetTester tester,
    SharedPreferences prefs,
    SessionStore store, {
    bool web = false,
    Size taille = const Size(390, 844),
  }) async {
    tester.view.physicalSize = taille;
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    await tester.pumpWidget(
      ProviderScope(
        retry: (_, _) => null,
        overrides: [
          sharedPreferencesProvider.overrideWithValue(prefs),
          ...overridesAuth(store: store, web: web),
          courseRepositoryProvider.overrideWithValue(_Repo()),
          coursesSuiviesStoreProvider.overrideWithValue(_Suivies()),
        ],
        child: const PredictionHippiqueApp(),
      ),
    );
    await attendre(tester);
    return ProviderScope.containerOf(tester.element(find.byType(PredictionHippiqueApp)));
  }

  final ligne = find.text('Paramètres du moteur');

  Future<void> ouvrirReglages(WidgetTester tester) async {
    await ouvrirProfil(tester);
    await tester.ensureVisible(ligne);
    await tester.pump();
    await tester.tap(ligne);
    await attendre(tester);
    expect(find.byType(SettingsScreen), findsOneWidget);
  }

  testWidgets('vraie app : A change la bankroll, se déconnecte, B, puis A revient', (tester) async {
    final store = MemorySessionStore();
    final c = await pumpVraieApp(tester, _Prefs({}), store);

    Future<void> entrer(String numero) async {
      await connexion(tester, numero.substring(4));
      await taperPin(tester, '4821');
      await tester.tap(find.text('CONTINUER'));
      await tester.pump();
      await taperPin(tester, '4821');
    }

    Future<void> sortir() async {
      await tester.pageBack();
      await attendre(tester);
      await tester.ensureVisible(find.text('Se déconnecter'));
      await tester.pump();
      await tester.tap(find.text('Se déconnecter'));
      await attendre(tester);
      await tester.tap(find.text('Se déconnecter').last);
      await attendre(tester);
      expect(find.text('Votre numéro de téléphone'), findsOneWidget);
    }

    final champ = find.widgetWithText(TextField, 'Bankroll (unités)');
    await entrer(_a);
    await ouvrirReglages(tester);
    await tester.enterText(champ, '500');
    await attendre(tester);
    await sortir();

    await entrer(_b);
    expect(c.read(engineParamsProvider).bankroll, 100);
    // Gratuit : Réglages s'ouvre avec ses verrous.
    await ouvrirReglages(tester);
    expect(find.byType(LockedFeature), findsNWidgets(2));
    await sortir();

    await entrer(_a);
    await ouvrirReglages(tester);
    expect(tester.widget<TextField>(champ).controller!.text, '500.0');
  });

  testWidgets('vraie app : ancienne clé reprise à la connexion, sans ouvrir Réglages', (tester) async {
    final prefs = _Prefs({'engine_params': _json(500)});
    await pumpVraieApp(tester, prefs, MemorySessionStore());
    expect(prefs.journal, isEmpty);
    await connexion(tester, _a.substring(4));
    expect(prefs.disque, {_cle(_a): _json(500)});
  });

  testWidgets('session d\'une version précédente : Connexion, réglages gardés', (tester) async {
    final pin = await pinHasherRapide().hacher('4821');
    FlutterSecureStorage.setMockInitialValues({
      'auth.session': '{"accessToken":"a","refreshToken":"r","numeroMasque":"$masqueExpert"}',
      'auth.pin': jsonEncode({
        'empreinte': base64Encode(pin.empreinte),
        'sel': base64Encode(pin.sel),
        'longueur': 4,
      }),
    });
    final prefs = _Prefs({'engine_params': _json(500), _cle(_b): _json(70)});
    await pumpVraieApp(tester, prefs, SecureSessionStore());
    expect(find.text('Votre numéro de téléphone'), findsOneWidget);
    expect(prefs.disque, {'engine_params': _json(500), _cle(_b): _json(70)});
  });

  testWidgets('Profil : section entre Palier et Sécurité ; double toucher, un seul écran', (tester) async {
    await pumpApp(tester, store: await storeAvecSession(), compte: FauxCompteApi(web: true));
    await ouvrirProfil(tester);
    double y(String t) => tester.getTopLeft(find.text(t)).dy;
    expect(y('PALIER'), lessThan(y('RÉGLAGES')));
    expect(y('RÉGLAGES'), lessThan(tester.getTopLeft(ligne).dy));
    expect(tester.getTopLeft(ligne).dy, lessThan(y('SÉCURITÉ')));
    await tester.tap(ligne);
    await tester.tap(ligne, warnIfMissed: false);
    await attendre(tester);
    expect(find.byType(SettingsScreen, skipOffstage: false), findsOneWidget);
    expect(find.byType(LockedFeature), findsNWidgets(2));
  });

  testWidgets('Profil illisible (hors ligne) : Réglages reste accessible', (tester) async {
    await pumpApp(tester, store: await storeAvecSession(), compte: _ProfilEnPanne());
    await ouvrirProfil(tester);
    expect(find.text(messageChargementProfil), findsOneWidget);
    expect(find.text('RÉGLAGES'), findsOneWidget);
    await tester.tap(ligne);
    await attendre(tester);
    expect(find.byType(SettingsScreen), findsOneWidget);
    // Laisse finir les nouveaux essais de lecture du palier.
    await tester.pump(const Duration(minutes: 2));
    await tester.pump(const Duration(minutes: 2));
    await tester.pump(const Duration(minutes: 2));
  });

  testWidgets('Profil en chargement : pas encore de Réglages', (tester) async {
    await pumpApp(tester, store: await storeAvecSession(), compte: _ProfilSansReponse());
    await ouvrirProfil(tester);
    expect(find.byType(CircularProgressIndicator), findsOneWidget);
    expect(ligne, findsNothing);
    await tester.pump(const Duration(minutes: 2));
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('web : ligne absente en deux colonnes, présente en étroit, suit la bascule', (tester) async {
    await pumpVraieApp(tester, _Prefs({}), await storeAvecSession(), web: true, taille: const Size(1280, 900));
    expect(find.byType(WebShell), findsOneWidget);
    await tester.tap(find.text('Profil'));
    await attendre(tester);
    expect(find.text('Mes appareils'), findsOneWidget);
    expect(ligne, findsNothing);
    expect(find.text('RÉGLAGES'), findsNothing);

    tester.view.physicalSize = const Size(800, 900);
    await attendre(tester);
    expect(find.byType(WebShell), findsNothing);
    expect(ligne, findsOneWidget);
    await tester.ensureVisible(ligne);
    await tester.tap(ligne);
    await attendre(tester);
    expect(find.byType(SettingsScreen), findsOneWidget);

    tester.view.physicalSize = const Size(1280, 900);
    await attendre(tester);
    expect(find.byType(WebShell), findsOneWidget);
    // L'en-tête retrouve l'écran déjà ouvert.
    await tester.tap(find.text('Réglages'));
    await attendre(tester);
    expect(find.byType(SettingsScreen, skipOffstage: false), findsOneWidget);
    await tester.tap(find.byType(BackButton));
    await attendre(tester);
    expect(find.text('Mes appareils'), findsOneWidget);
    expect(ligne, findsNothing);
  });
}
