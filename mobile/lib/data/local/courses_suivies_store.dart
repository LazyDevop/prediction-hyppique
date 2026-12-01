import '../../models/course_suivie.dart';

/// Stockage local des courses suivies (story 8.9), table `course_suivie` du
/// cache `hippique_cache.db` (implémenté par DatabaseHelper), par compte :
/// chaque appel nomme le `compteId` opaque de la session. Ne lève
/// jamais : sans cache disponible, la lecture renvoie [] et l'écriture est
/// ignorée — l'état de la session (CoursesSuiviesNotifier) reste utilisable.
abstract class CoursesSuiviesStore {
  /// Toutes les lignes de [compteId], y compris celles avec `suivie = 0`.
  /// [compteId] vide : [].
  Future<List<CourseSuivie>> lireCoursesSuivies(String compteId);

  /// Insère ou remplace la ligne de cette clé pour [compteId]. [compteId]
  /// vide : ignorée.
  Future<void> enregistrerCourseSuivie(String compteId, CourseSuivie course);
}
