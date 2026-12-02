// Story 7.8 : l'en-tête d'accès restreint n'est posé que si un secret est
// fourni (build de dev via --dart-define). Aucun appel réseau ici : le
// pronostic publié passe par un faux adaptateur HTTP.

import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:prediction_hippique/data/remote/api_client.dart';

void main() {
  test('avec un secret, Authorization: Bearer est posé sur les en-têtes de base', () {
    final client = ApiClient(baseUrl: 'http://localhost:8000', accesRestreintSecret: 'secret-de-test');

    expect(client.enTetesDeBase['Authorization'], 'Bearer secret-de-test');
  });

  test('sans secret, aucun en-tête Authorization', () {
    final client = ApiClient(baseUrl: 'http://localhost:8000', accesRestreintSecret: '');

    expect(client.enTetesDeBase.containsKey('Authorization'), isFalse);
  });

  test('en release, le secret est ignoré : aucun en-tête Authorization', () {
    final client = ApiClient(
      baseUrl: 'http://localhost:8000',
      accesRestreintSecret: 'secret-de-test',
      releaseMode: true,
    );

    expect(client.enTetesDeBase.containsKey('Authorization'), isFalse);
  });

  test('par défaut (aucun --dart-define sous flutter test), aucun en-tête Authorization', () {
    final client = ApiClient(baseUrl: 'http://localhost:8000');

    expect(client.enTetesDeBase.containsKey('Authorization'), isFalse);
  });

  test('getPartants : lit les partants dans l’enveloppe de la story 11.2', () async {
    final adaptateur = _FauxAdaptateur(200, {
      'partants': [_partantJson],
      'pronostic_publie': {
        'horizon': 'h30',
        'modele_version': 'v1',
        'donnees_le': '2026-11-29T13:30:00+00:00',
        'en_evaluation': true,
        'publie_le': '2026-11-29T13:31:00+00:00',
        'degrade': false,
        'chevaux': [
          {'num_pmu': 5, 'probabilite': 0.5, 'rang': 1},
        ],
      },
      'apercu': {'chevaux_changes': 2, 'horizon': 'h10', 'palier_requis': 'expert'},
    });
    final client = ApiClient(baseUrl: 'http://localhost:8000', adaptateur: adaptateur);

    final chevaux = await client.getPartants(9);

    expect(adaptateur.chemins, ['/courses/9/partants']);
    expect(chevaux, hasLength(1));
    expect(chevaux.single.nom, 'ECHO');
    expect(chevaux.single.numPmu, 5);
    expect(chevaux.single.chevalId, 77);
    expect(chevaux.single.cote, 6.5);
    expect(chevaux.single.performances.single.rang, 3);
  });

  test('getPartants : accepte une liste nue (serveur antérieur à la story 11.2)', () async {
    final adaptateur = _FauxAdaptateur(200, [_partantJson]);
    final client = ApiClient(baseUrl: 'http://localhost:8000', adaptateur: adaptateur);

    final chevaux = await client.getPartants(9);

    expect(adaptateur.chemins, ['/courses/9/partants']);
    expect(chevaux.single.nom, 'ECHO');
    expect(chevaux.single.numPmu, 5);
  });

  test('getPartants : enveloppe sans partants ou partants null -> liste vide', () async {
    for (final corps in [
      <String, Object?>{'pronostic_publie': null, 'apercu': null},
      <String, Object?>{'partants': null, 'pronostic_publie': null, 'apercu': null},
    ]) {
      final client = ApiClient(baseUrl: 'http://localhost:8000', adaptateur: _FauxAdaptateur(200, corps));

      expect(await client.getPartants(9), isEmpty);
    }
  });

  test('getPartants : réponse inattendue -> FormatException, jamais une course vide', () async {
    for (final corps in <Object>[
      'page HTML de proxy',
      42,
      <String, Object?>{'partants': {'1': 'pas une liste'}},
    ]) {
      final client = ApiClient(baseUrl: 'http://localhost:8000', adaptateur: _FauxAdaptateur(200, corps));

      await expectLater(client.getPartants(9), throwsA(isA<FormatException>()), reason: '$corps');
    }
  });

  group('getPronosticPublie', () {
    test('200 : chemin /courses/{id}/pronostic-publie, pronostic décodé', () async {
      final adaptateur = _FauxAdaptateur(200, {
        'course_id': 9,
        'horizon': 'h30',
        'publie_le': '2026-11-29T13:35:00+00:00',
        'degrade': false,
        'chevaux': [
          {'num_pmu': 5, 'nom': 'ECHO', 'probabilite': 0.5, 'rang': 1},
        ],
      });
      final client = ApiClient(baseUrl: 'http://localhost:8000', adaptateur: adaptateur);

      final p = await client.getPronosticPublie(9);

      expect(adaptateur.chemins, ['/courses/9/pronostic-publie']);
      expect(adaptateur.methodes, ['GET']);
      expect(p!.horizon, 'h30');
      expect(p.publieLe, DateTime.utc(2026, 11, 29, 13, 35));
      expect(p.chevaux.single.numPmu, 5);
    });

    test('404 : null, jamais un pronostic inventé', () async {
      final adaptateur = _FauxAdaptateur(404, {'detail': 'Aucun pronostic publié'});
      final client = ApiClient(baseUrl: 'http://localhost:8000', adaptateur: adaptateur);

      expect(await client.getPronosticPublie(42), isNull);
      expect(adaptateur.chemins, ['/courses/42/pronostic-publie']);
    });

    test('500 : l’erreur remonte à l’appelant', () async {
      final client = ApiClient(baseUrl: 'http://localhost:8000', adaptateur: _FauxAdaptateur(500, {'detail': 'x'}));

      await expectLater(
        client.getPronosticPublie(9),
        throwsA(isA<DioException>().having((e) => e.response?.statusCode, 'statusCode', 500)),
      );
    });
  });
}

/// Un partant tel que servi par `GET /courses/{id}/partants`.
const _partantJson = <String, Object?>{
  'id': 1,
  'course_id': 9,
  'cheval_id': 77,
  'nom': 'ECHO',
  'num_pmu': 5,
  'age_a_la_course': 4,
  'poids': null,
  'cote_reference': 6.5,
  'cote_direct': null,
  'rang_arrivee': null,
  'incident': null,
  'inedit': false,
  'driver': null,
  'entraineur': null,
  'performances': [
    {
      'date_course': '2026-11-01',
      'hippodrome': 'VINCENNES',
      'discipline': 'trot',
      'allocation': null,
      'distance': 2700.0,
      'nb_participants': 12,
      'rang': 3,
      'rang_impute': false,
      'terrain': null,
      'incident': null,
    },
  ],
};

/// Transport HTTP de test : répond toujours [statut] avec [corps] en JSON
/// et enregistre chaque requête.
class _FauxAdaptateur implements HttpClientAdapter {
  final int statut;
  final Object corps;
  final chemins = <String>[];
  final methodes = <String>[];

  _FauxAdaptateur(this.statut, this.corps);

  @override
  Future<ResponseBody> fetch(RequestOptions options, Stream<Uint8List>? requestStream, Future<void>? cancelFuture) async {
    chemins.add(options.uri.path);
    methodes.add(options.method);
    return ResponseBody.fromString(
      jsonEncode(corps),
      statut,
      headers: {
        Headers.contentTypeHeader: [Headers.jsonContentType],
      },
    );
  }

  @override
  void close({bool force = false}) {}
}
