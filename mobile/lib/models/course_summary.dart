/// Décalage horaire explicite en fin d'instant ISO 8601 : `Z`, `±HH:MM`,
/// `±HHMM` ou `±HH`.
final RegExp _decalage = RegExp(r'(?:[zZ]|[+-]\d{2}(?::?\d{2})?)$');

/// Instant `heure_depart` en UTC. Refuse (FormatException) une valeur sans
/// décalage : `DateTime.parse` la lirait dans le fuseau de l'appareil, et
/// l'heure de départ serait fausse ailleurs qu'en UTC.
DateTime? _instantUtc(String? valeur) {
  if (valeur == null) return null;
  final texte = valeur.trim();
  // La partie heure seule : la date (2026-01-15) contient aussi des tirets.
  final separateur = texte.indexOf(RegExp('[Tt ]'));
  if (separateur < 0 || !_decalage.hasMatch(texte.substring(separateur + 1))) {
    throw FormatException('heure_depart sans fuseau (Z ou décalage exigé)', valeur);
  }
  return DateTime.parse(texte).toUtc();
}

/// Résumé d'une course du programme (équivalent du schéma backend CourseOut).
class CourseSummary {
  final int id;
  final DateTime date;
  final DateTime? heureDepart;
  final String hippodrome;
  final String discipline;
  final double? distance;
  final double? allocation;
  final int? nbPartants;
  final String? corde;
  final String? terrain;
  final String? niveauEstime;
  final bool finalisee;
  final String source;

  /// Référence PMU (AD-12, story 8.9). Nulles pour une course sans numéros
  /// ou quand le backend est antérieur à ces champs.
  final int? numeroReunion;
  final int? numeroCourse;

  /// `AAAAMMJJ-Rn-Cn` : seul nom d'une course entre systèmes (jamais [id]).
  final String? cleCourse;

  const CourseSummary({
    required this.id,
    required this.date,
    this.heureDepart,
    required this.hippodrome,
    required this.discipline,
    this.distance,
    this.allocation,
    this.nbPartants,
    this.corde,
    this.terrain,
    this.niveauEstime,
    required this.finalisee,
    required this.source,
    this.numeroReunion,
    this.numeroCourse,
    this.cleCourse,
  });

  factory CourseSummary.fromJson(Map<String, dynamic> json) {
    return CourseSummary(
      id: json['id'] as int,
      date: DateTime.parse(json['date'] as String),
      heureDepart: _instantUtc(json['heure_depart'] as String?),
      hippodrome: json['hippodrome'] as String,
      discipline: json['discipline'] as String,
      distance: (json['distance'] as num?)?.toDouble(),
      allocation: (json['allocation'] as num?)?.toDouble(),
      nbPartants: json['nb_partants'] as int?,
      corde: json['corde'] as String?,
      terrain: json['terrain'] as String?,
      niveauEstime: json['niveau_estime'] as String?,
      finalisee: json['finalisee'] as bool,
      source: json['source'] as String,
      numeroReunion: json['numero_reunion'] as int?,
      numeroCourse: json['numero_course'] as int?,
      cleCourse: json['cle_course'] as String?,
    );
  }

  /// Sérialisation pour le cache local SQLite (data/local/database_helper.dart,
  /// table programme_courses — FR-1/FR-14). Même convention que
  /// HistoriquePerformance.toCacheMap.
  Map<String, Object?> toCacheMap() => {
        'id': id,
        'date': date.toIso8601String(),
        // Toujours en UTC (suffixe Z) : un DateTime local construit à la
        // main s'écrirait sans fuseau et serait refusé à la relecture.
        'heure_depart': heureDepart?.toUtc().toIso8601String(),
        'hippodrome': hippodrome,
        'discipline': discipline,
        'distance': distance,
        'allocation': allocation,
        'nb_partants': nbPartants,
        'corde': corde,
        'terrain': terrain,
        'niveau_estime': niveauEstime,
        'finalisee': finalisee ? 1 : 0,
        'source': source,
        'numero_reunion': numeroReunion,
        'numero_course': numeroCourse,
        'cle_course': cleCourse,
      };

  factory CourseSummary.fromCacheMap(Map<String, Object?> map) {
    return CourseSummary(
      id: map['id'] as int,
      date: DateTime.parse(map['date'] as String),
      heureDepart: _instantUtc(map['heure_depart'] as String?),
      hippodrome: map['hippodrome'] as String,
      discipline: map['discipline'] as String,
      distance: (map['distance'] as num?)?.toDouble(),
      allocation: (map['allocation'] as num?)?.toDouble(),
      nbPartants: map['nb_partants'] as int?,
      corde: map['corde'] as String?,
      terrain: map['terrain'] as String?,
      niveauEstime: map['niveau_estime'] as String?,
      finalisee: (map['finalisee'] as int) != 0,
      source: map['source'] as String,
      numeroReunion: map['numero_reunion'] as int?,
      numeroCourse: map['numero_course'] as int?,
      cleCourse: map['cle_course'] as String?,
    );
  }
}
