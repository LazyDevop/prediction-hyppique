import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart' show kDebugMode, visibleForTesting;

import '../../engine/constants.dart';
import '../../models/course_summary.dart';
import '../../models/historique_performance.dart';
import '../../models/horse.dart';
import '../../models/performance.dart';
import '../../models/programme_extrait.dart';
import '../../models/pronostic_publie.dart';

/// Interface minimale pour permettre à CourseRepository de recevoir un faux
/// client en test (spec-3-5) sans mocker Dio — ApiClient reste la seule
/// implémentation réelle.
abstract class CoursesApi {
  Future<List<CourseSummary>> getCourses(DateTime date);
}

/// Interface minimale pour `import_photo_screen.dart` (spec-4-3), même
/// convention que `CoursesApi` : les tests widget fournissent un faux
/// `ExtractionApi` et n'ont jamais besoin de mocker Dio. `bytes`/`filename`/
/// `contentType` sont le fichier déjà normalisé par l'appelant (photo ou
/// PDF) — le picker natif n'entre jamais dans cette interface.
abstract class ExtractionApi {
  Future<ProgrammeExtrait> extractProgramme({
    required List<int> bytes,
    required String filename,
    required String contentType,
  });
}

/// Envoi d'un pronostic calculé dans l'app (tableau de bord, variante
/// "app") — même convention que `CoursesApi` : les tests fournissent un faux.
abstract class PronosticsApi {
  Future<void> envoyerPronostic(Map<String, Object?> pronostic);
}

/// Lecture du dernier pronostic publié par le serveur pour une course du
/// programme — même convention que `CoursesApi`. `null` : aucun pronostic
/// publié (404) ; les autres erreurs remontent à l'appelant.
abstract class PronosticPublieApi {
  Future<PronosticPublie?> getPronosticPublie(int courseId);
}

/// Client HTTP vers le backend — section 6 du document mobile. Ne JAMAIS
/// embarquer de clé API tierce ici : l'extraction vision passe entièrement
/// par le backend (section 6.3).
class ApiClient implements CoursesApi, ExtractionApi, PronosticsApi, PronosticPublieApi {
  final Dio _dio;

  /// Surchargeable au build (`--dart-define=API_BASE_URL=http://localhost:8000`)
  /// pour viser un backend local sans toucher au code.
  static const defaultBaseUrl = String.fromEnvironment(
    'API_BASE_URL',
    defaultValue: 'http://102.220.19.200:8000',
  );

  /// Story 7.8 : secret d'accès restreint de l'API déployée, fourni
  /// UNIQUEMENT au build de dev (`--dart-define=ACCES_RESTREINT_SECRET=...`).
  /// Jamais dans un build release ni dans le bundle web : vide par défaut,
  /// et alors aucun en-tête `Authorization` n'est envoyé.
  static const defaultAccesRestreintSecret = String.fromEnvironment('ACCES_RESTREINT_SECRET');

  /// Hors debug (release et profile : `!kDebugMode`, défaut de
  /// [releaseMode]), le secret est toujours ignoré, même s'il a été passé
  /// par erreur au build : aucun
  /// en-tête n'est envoyé et rien n'est journalisé. [releaseMode] n'existe
  /// que pour que les tests (toujours en debug) couvrent ce cas.
  /// [adaptateur] : transport HTTP de test, sans appel réseau.
  ApiClient({
    String baseUrl = defaultBaseUrl,
    String accesRestreintSecret = defaultAccesRestreintSecret,
    bool releaseMode = !kDebugMode,
    HttpClientAdapter? adaptateur,
  }) : _dio = Dio(BaseOptions(
          baseUrl: baseUrl,
          connectTimeout: const Duration(seconds: 10),
          receiveTimeout: const Duration(seconds: 10),
          headers: {
            if (!releaseMode && accesRestreintSecret.isNotEmpty)
              'Authorization': 'Bearer $accesRestreintSecret',
          },
        )) {
    // Tests uniquement : remplace le transport HTTP, options et en-têtes
    // inchangés. Absent, Dio garde son adaptateur par défaut.
    if (adaptateur != null) _dio.httpClientAdapter = adaptateur;
  }

  /// En-têtes de base de Dio, exposés pour les tests uniquement.
  @visibleForTesting
  Map<String, dynamic> get enTetesDeBase => _dio.options.headers;

  @override
  Future<List<CourseSummary>> getCourses(DateTime date) async {
    final iso = '${date.year.toString().padLeft(4, '0')}-'
        '${date.month.toString().padLeft(2, '0')}-'
        '${date.day.toString().padLeft(2, '0')}';
    final response = await _dio.get('/courses', queryParameters: {'date': iso});
    return (response.data as List).map((j) => CourseSummary.fromJson(j as Map<String, dynamic>)).toList();
  }

  /// `GET /courses/{id}/partants` : enveloppe `{partants, pronostic_publie,
  /// apercu}` (story 11.2). Seuls les partants sont lus ici ; l'affichage du
  /// pronostic et de l'aperçu vient avec la story 11.3. Pendant le
  /// déploiement, une liste nue (serveur antérieur) est aussi acceptée ;
  /// `partants` absent ou null donne une liste vide. Toute autre forme
  /// (page d'erreur d'un proxy, `partants` qui n'est pas une liste) lève une
  /// [FormatException] : jamais une course affichée sans partants à tort.
  Future<List<Horse>> getPartants(int courseId) async {
    final response = await _dio.get('/courses/$courseId/partants');
    final data = response.data;
    final List<dynamic> liste;
    if (data is List) {
      liste = data;
    } else if (data is Map<String, dynamic>) {
      final partants = data['partants'];
      if (partants != null && partants is! List) {
        throw const FormatException("GET /partants : « partants » n'est pas une liste");
      }
      liste = (partants as List?) ?? const [];
    } else {
      throw const FormatException('GET /partants : réponse inattendue');
    }
    return liste.map((j) => _horseFromJson(j as Map<String, dynamic>)).toList();
  }

  /// Bouton "Voir tout l'historique" de la fiche cheval (section 7.4). Ne
  /// touche jamais aux 6 lignes utilisées par le moteur — lecture seule.
  /// Nécessite une connexion réseau : l'appelant décide de l'affichage
  /// hors-ligne (griser le bouton, message clair), voir HorseEditScreen.
  Future<List<HistoriquePerformance>> backfillCheval(int chevalId) async {
    final response = await _dio.post('/chevaux/$chevalId/backfill');
    return (response.data as List)
        .map((j) => HistoriquePerformance.fromJson(j as Map<String, dynamic>))
        .toList();
  }

  /// `POST /extraction/programme` (Story 4.2) — multipart, champ `file`
  /// (nom exact attendu par `backend/app/api/routes_analyse.py`). Les codes
  /// d'erreur (400/413/429/502) ne sont pas interceptés ici : c'est
  /// `import_photo_screen.dart` qui les mappe en messages français, ce
  /// client se contente de relayer la `DioException` (même répartition des
  /// responsabilités que `getCourses`/`getPartants` ci-dessus).
  @override
  Future<ProgrammeExtrait> extractProgramme({
    required List<int> bytes,
    required String filename,
    required String contentType,
  }) async {
    final formData = FormData.fromMap({
      'file': MultipartFile.fromBytes(
        bytes,
        filename: filename,
        contentType: DioMediaType.parse(contentType),
      ),
    });
    final response = await _dio.post('/extraction/programme', data: formData);
    return ProgrammeExtrait.fromJson(response.data as Map<String, dynamic>);
  }

  /// `POST /pronostics`. Le backend horodate lui-même et refuse (409) un
  /// pronostic reçu après le départ : l'erreur remonte à l'appelant.
  @override
  Future<void> envoyerPronostic(Map<String, Object?> pronostic) async {
    await _dio.post('/pronostics', data: pronostic);
  }

  /// `GET /courses/{id}/pronostic-publie` : 404 (course inconnue ou aucun
  /// pronostic publié) → `null`, jamais un pronostic inventé.
  @override
  Future<PronosticPublie?> getPronosticPublie(int courseId) async {
    try {
      final response = await _dio.get('/courses/$courseId/pronostic-publie');
      return PronosticPublie.fromJson(response.data as Map<String, dynamic>);
    } on DioException catch (e) {
      if (e.response?.statusCode == 404) return null;
      rethrow;
    }
  }

  Horse _horseFromJson(Map<String, dynamic> json) {
    final performances = (json['performances'] as List).map((p) {
      final perf = p as Map<String, dynamic>;
      return Performance(
        partants: perf['nb_participants'] as int? ?? 0,
        rang: perf['rang'] as int?,
        distance: (perf['distance'] as num?)?.toDouble(),
        terrain: terrainCoefficient(perf['terrain'] as String?),
        niveau: null, // pas encore dérivé côté backend (section 10 du document backend)
        incident: perf['incident'] as String?,
      );
    }).toList();

    return Horse(
      nom: json['nom'] as String,
      numPmu: json['num_pmu'] as int?,
      age: json['age_a_la_course'] as int?,
      poids: (json['poids'] as num?)?.toDouble(),
      cote: (json['cote_reference'] as num?)?.toDouble() ?? (json['cote_direct'] as num?)?.toDouble(),
      inedit: json['inedit'] as bool? ?? false,
      performances: performances,
      chevalId: json['cheval_id'] as int?,
    );
  }
}
