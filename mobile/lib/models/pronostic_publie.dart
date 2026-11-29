/// Un partant du pronostic publié : rang calculé par le serveur (1 = plus
/// forte probabilité), pour que l'app et le tableau de bord concordent.
class ChevalPronostic {
  final int numPmu;
  final String? nom;
  final double probabilite;
  final int rang;

  const ChevalPronostic({required this.numPmu, this.nom, required this.probabilite, required this.rang});

  factory ChevalPronostic.fromJson(Map<String, dynamic> json) => ChevalPronostic(
    numPmu: json['num_pmu'] as int,
    nom: json['nom'] as String?,
    probabilite: (json['probabilite'] as num).toDouble(),
    rang: json['rang'] as int,
  );
}

/// Dernier pronostic publié par le serveur pour une course (équivalent de
/// `PronosticPublieOut`) : un seul horizon, le plus récent.
class PronosticPublie {
  final int courseId;

  /// `matin`, `h60`, `h30`, `h15` ou `h10`.
  final String horizon;

  /// Instant de publication, en UTC. L'affichage le convertit dans le
  /// fuseau de l'appareil via `versHeureLocaleProvider`, et nulle part ailleurs.
  final DateTime publieLe;

  /// Pronostic calculé avec des données manquantes.
  final bool degrade;

  /// Triés par rang croissant.
  final List<ChevalPronostic> chevaux;

  const PronosticPublie({
    required this.courseId,
    required this.horizon,
    required this.publieLe,
    required this.degrade,
    required this.chevaux,
  });

  factory PronosticPublie.fromJson(Map<String, dynamic> json) {
    final chevaux = (json['chevaux'] as List)
        .map((c) => ChevalPronostic.fromJson(c as Map<String, dynamic>))
        .toList()
      ..sort((a, b) => a.rang.compareTo(b.rang));
    return PronosticPublie(
      courseId: json['course_id'] as int,
      horizon: json['horizon'] as String,
      publieLe: DateTime.parse(json['publie_le'] as String).toUtc(),
      degrade: json['degrade'] as bool? ?? false,
      chevaux: List.unmodifiable(chevaux),
    );
  }
}
