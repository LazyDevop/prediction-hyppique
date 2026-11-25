import 'dart:async';
import 'dart:convert';
import 'dart:developer' as developer;

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../models/engine_params.dart';
import 'auth_provider.dart';
import 'results_provider.dart';

/// Ancienne clé, commune à tous les comptes de l'appareil.
const _ancienneCle = 'engine_params';

/// Compte auquel l'ancienne valeur est réservée, tant qu'elle existe. Hors du
/// préfixe `engine_params.` des comptes.
const _cleHeritier = 'reglages_heritier';

String _cleDe(String compteId) => '$_ancienneCle.$compteId';

/// Résolu de façon synchrone au démarrage (main.dart, avant runApp) et
/// injecté via override — permet à EngineParamsNotifier.build() de rester
/// un Notifier synchrone comme tous les autres providers de l'app, plutôt
/// qu'un AsyncNotifier qui compliquerait chaque écran consommateur.
final sharedPreferencesProvider = Provider<SharedPreferences>(
  (ref) => throw UnimplementedError('sharedPreferencesProvider doit être surchargé avant runApp (voir main.dart)'),
);

/// Réglages enregistrés, un blob JSON par compte, et reprise de l'ancienne
/// clé commune. Hors du Notifier : la reprise dépasse un changement de compte.
///
/// Reprise : 1. réserver l'ancienne valeur au premier compte ouvert (marqueur
/// sur le disque), 2. la copier, 3. la supprimer, 4. retirer le marqueur. Un
/// arrêt ou un échec à n'importe quelle étape ne la donne à aucun autre compte.
///
/// `SharedPreferences` modifie son cache même si le disque échoue : seul le
/// résultat des écritures dit ce qui est vraiment enregistré.
class _ReglagesEnregistres {
  final SharedPreferences _prefs;

  String? _heritier;
  bool _marqueurEcrit = false;

  /// Comptes dont la valeur en cache n'est pas (encore) sur le disque.
  final Set<String> _nonConfirmes = {};

  /// Suppression de l'ancienne clé refusée par le disque : le cache ne l'a
  /// plus, elle est retentée à la prochaine écriture de l'héritier.
  bool _suppressionEnAttente = false;

  _ReglagesEnregistres(this._prefs) {
    final marqueur = _prefs.get(_cleHeritier);
    if (marqueur is String) {
      _heritier = marqueur;
      _marqueurEcrit = true;
    }
  }

  static void _log(String message) => developer.log(message, name: 'EngineParamsNotifier');

  /// Nul si illisible (JSON invalide, forme inattendue) : un réglage ne doit
  /// jamais faire planter l'app.
  static EngineParams? _decoder(Object brut) {
    try {
      return EngineParams.fromJson(jsonDecode(brut as String) as Map<String, Object?>);
    } catch (e) {
      _log('Réglages moteur illisibles, retour aux défauts : $e');
      return null;
    }
  }

  /// Valeurs propres du compte ; nul si absentes ou illisibles.
  EngineParams? _propres(String compteId) {
    final brut = _prefs.get(_cleDe(compteId));
    return brut == null ? null : _decoder(brut);
  }

  bool _enregistres(String compteId) => !_nonConfirmes.contains(compteId) && _propres(compteId) != null;

  EngineParams lire(String compteId) {
    final propres = _propres(compteId);
    final ancienne = _prefs.get(_ancienneCle);
    final heritee = ancienne == null ? null : _reprendre(compteId, ancienne);
    return propres ?? heritee ?? const EngineParams();
  }

  /// Fait avancer la reprise. Renvoie l'ancienne valeur si [compteId] y a droit.
  EngineParams? _reprendre(String compteId, Object ancienne) {
    final reglages = _decoder(ancienne);
    if (reglages == null) {
      _heritier ??= compteId;
      unawaited(_supprimerAncienne());
      return null;
    }
    final heritier = _heritier ??= compteId;
    if (heritier != compteId) {
      // Réservée à un autre : supprimée seulement s'il a déjà ses valeurs.
      if (_enregistres(heritier)) unawaited(_supprimerAncienne());
      return null;
    }
    unawaited(_copier(compteId, ancienne as String));
    return reglages;
  }

  Future<void> _copier(String compteId, String ancienne) async {
    final reservee = await _reserver();
    if (!_enregistres(compteId)) {
      // Sans marqueur, pas de copie : l'ancienne clé reste seule.
      if (!reservee) return;
      // Valeur en cache d'une écriture ratée, ou saisie entre-temps : plus
      // récente que l'ancienne.
      final json = _propres(compteId) == null ? ancienne : _prefs.get(_cleDe(compteId))! as String;
      if (!await _ecrire(compteId, json)) return;
    }
    if (_prefs.containsKey(_ancienneCle)) await _supprimerAncienne();
  }

  /// Vrai si le marqueur est sur le disque.
  Future<bool> _reserver() async {
    final heritier = _heritier;
    if (heritier == null) return false;
    if (_marqueurEcrit) return true;
    try {
      if (!await _prefs.setString(_cleHeritier, heritier)) throw StateError('écriture refusée');
    } catch (e) {
      _log('Héritier des anciens réglages non enregistré : $e');
      return false;
    }
    if (_heritier != heritier) return false; // Reprise finie entre-temps.
    return _marqueurEcrit = true;
  }

  Future<void> enregistrer(String compteId, EngineParams params) async {
    final String json;
    try {
      json = jsonEncode(params.toJson());
    } catch (e) {
      // Valeur non finie (« 1e999 »).
      _log('Réglages moteur non enregistrés : $e');
      return;
    }
    // Marqueur resté en échec : retenté, pour qu'un autre compte ne prenne
    // pas l'ancienne valeur au prochain lancement.
    if (_prefs.containsKey(_ancienneCle)) unawaited(_reserver());
    if (!await _ecrire(compteId, json) || compteId != _heritier) return;
    if (_suppressionEnAttente || _prefs.containsKey(_ancienneCle)) await _supprimerAncienne();
  }

  Future<bool> _ecrire(String compteId, String json) async {
    _nonConfirmes.add(compteId);
    try {
      if (!await _prefs.setString(_cleDe(compteId), json)) throw StateError('écriture refusée');
    } catch (e) {
      _log('Réglages moteur non enregistrés : $e');
      return false;
    }
    _nonConfirmes.remove(compteId);
    return true;
  }

  Future<void> _supprimerAncienne() async {
    _suppressionEnAttente = true;
    try {
      if (!await _prefs.remove(_ancienneCle)) throw StateError('suppression refusée');
      _suppressionEnAttente = false;
      _heritier = null;
      _marqueurEcrit = false;
      if (_prefs.containsKey(_cleHeritier)) await _prefs.remove(_cleHeritier);
    } catch (e) {
      _log('Anciens réglages non supprimés : $e');
    }
  }
}

final _reglagesEnregistresProvider = Provider<_ReglagesEnregistres>(
  (ref) => _ReglagesEnregistres(ref.watch(sharedPreferencesProvider)),
);

/// Réglages du compte de la session. Sans session (ou pendant son
/// chargement) : défauts, et rien n'est écrit.
class EngineParamsNotifier extends Notifier<EngineParams> {
  @override
  EngineParams build() {
    // Seulement l'identifiant : un verrouillage par PIN ne relit rien.
    final compteId = ref.watch(compteIdProvider);
    final reglages = ref.watch(_reglagesEnregistresProvider);
    return compteId == null ? const EngineParams() : reglages.lire(compteId);
  }

  // Périme un résultat déjà calculé (FR-13/FR-6 — voir spec-3-6).
  void update(EngineParams params) {
    final compteId = ref.read(compteIdProvider);
    if (compteId == null) return;
    state = params;
    unawaited(ref.read(_reglagesEnregistresProvider).enregistrer(compteId, params));
    ref.read(resultsProvider.notifier).markStale();
  }

  /// Réinitialisation en un geste (FR-20). Persistée comme n'importe quel
  /// autre changement — un redémarrage juste après ne doit pas ressusciter
  /// les anciennes valeurs personnalisées.
  void reset() => update(const EngineParams());
}

final engineParamsProvider = NotifierProvider<EngineParamsNotifier, EngineParams>(EngineParamsNotifier.new);
