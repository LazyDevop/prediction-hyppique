import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../data/acces_paliers.dart';
import '../models/engine_params.dart';
import '../providers/palier_provider.dart';
import '../providers/params_provider.dart';
import '../widgets/locked_feature.dart';
import '../widgets/option_lists.dart';

/// Réglages du moteur — mêmes défauts que backend/app/engine/constants.py
/// (section 7 du document backend, sections 7.3 à 7.11).
class SettingsScreen extends ConsumerStatefulWidget {
  const SettingsScreen({super.key});

  @override
  ConsumerState<SettingsScreen> createState() => _SettingsScreenState();
}

class _SettingsScreenState extends ConsumerState<SettingsScreen> {
  final _bankCtrl = TextEditingController();
  final _kCtrl = TextEditingController();
  final _sensPoidsCtrl = TextEditingController();
  final _ageMinCtrl = TextEditingController();
  final _ageMaxCtrl = TextEditingController();
  final _shrinkCtrl = TextEditingController();
  final _coefIneditCtrl = TextEditingController();
  final _malusIncCtrl = TextEditingController();
  // Distingue une resynchronisation programmatique (reset, valeur chargée)
  // d'une frappe utilisateur : évite que _syncControllers ne re-déclenche
  // _update via un onChanged reçu pendant l'assignation de .text.
  bool _syncing = false;

  @override
  void initState() {
    super.initState();
    _syncControllers(ref.read(engineParamsProvider));
  }

  /// Nombre saisi, virgule ou point ; nul si la saisie est vide, illisible
  /// ou non finie (« 1e999 »).
  static double? _nombre(String texte) {
    final v = double.tryParse(texte.trim().replaceAll(',', '.'));
    return v != null && v.isFinite ? v : null;
  }

  /// Ne réécrit pas une saisie qui vaut déjà [valeur] : « 5 » deviendrait
  /// « 5.0 » au milieu de la frappe.
  static void _afficher(TextEditingController ctrl, double valeur) {
    if (_nombre(ctrl.text) != valeur) ctrl.text = valeur.toString();
  }

  void _syncControllers(EngineParams p) {
    _syncing = true;
    _afficher(_bankCtrl, p.bankroll);
    _afficher(_kCtrl, p.contraste);
    _afficher(_sensPoidsCtrl, p.sensibilitePoids);
    _afficher(_ageMinCtrl, p.ageMin);
    _afficher(_ageMaxCtrl, p.ageMax);
    _afficher(_shrinkCtrl, p.shrink);
    _afficher(_coefIneditCtrl, p.coefInedit);
    _afficher(_malusIncCtrl, p.malusIncident);
    _syncing = false;
  }

  @override
  void dispose() {
    _bankCtrl.dispose();
    _kCtrl.dispose();
    _sensPoidsCtrl.dispose();
    _ageMinCtrl.dispose();
    _ageMaxCtrl.dispose();
    _shrinkCtrl.dispose();
    _coefIneditCtrl.dispose();
    _malusIncCtrl.dispose();
    super.dispose();
  }

  void _update(EngineParams Function(EngineParams) f) {
    if (_syncing) return; // évite de re-persister une valeur qu'on vient de charger/réinitialiser
    ref.read(engineParamsProvider.notifier).update(f(ref.read(engineParamsProvider)));
  }

  /// Réinitialise seulement ce que le palier permet de régler : les
  /// coefficients enregistrés d'un ancien droit Expert sont conservés.
  Future<void> _confirmReset() async {
    final complet = ref.read(palierProvider).autorise(Fonction.coefficientsMoteur);
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: const Text('Réinitialiser les réglages ?'),
        content: Text(
          complet
              ? 'Tous les paramètres du moteur reviendront à leurs valeurs par défaut.'
              : 'La bankroll et la fraction de Kelly reviendront à leurs valeurs par défaut.',
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(dialogContext, false), child: const Text('Annuler')),
          TextButton(onPressed: () => Navigator.pop(dialogContext, true), child: const Text('Réinitialiser')),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    // Palier relu : il a pu changer pendant la confirmation.
    final palier = ref.read(palierProvider);
    final notifier = ref.read(engineParamsProvider.notifier);
    if (complet && palier.autorise(Fonction.coefficientsMoteur)) {
      notifier.reset();
    } else if (palier.autorise(Fonction.bankrollEtKelly)) {
      const defauts = EngineParams();
      notifier.update(
        ref.read(engineParamsProvider).copyWith(bankroll: defauts.bankroll, fractionKelly: defauts.fractionKelly),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final params = ref.watch(engineParamsProvider);
    final palier = ref.watch(palierProvider);
    final mise = palier.autorise(Fonction.bankrollEtKelly);
    // Resynchronise les champs texte après un changement externe (reset, ou
    // tout futur appel à update() hors de cet écran) — les TextField eux-
    // mêmes ne réagissent pas automatiquement aux changements de provider.
    ref.listen<EngineParams>(engineParamsProvider, (previous, next) => _syncControllers(next));

    return Scaffold(
      appBar: AppBar(
        title: const Text('Paramètres du moteur'),
        actions: [
          if (mise) IconButton(
            icon: const Icon(Icons.restore),
            tooltip: 'Réinitialiser aux valeurs par défaut',
            onPressed: _confirmReset,
          ),
        ],
      ),
      body: palier.enChargement ? const ChargementPalier() : ListView(
        padding: const EdgeInsets.all(16),
        children: [
          const AvisPalier(),
          if (!mise)
            const LockedFeature(Fonction.bankrollEtKelly)
          else ..._champsMise(params),
          const SizedBox(height: 12),
          if (!palier.autorise(Fonction.coefficientsMoteur))
            const LockedFeature(Fonction.coefficientsMoteur)
          else ..._champsMoteur(params),
        ],
      ),
    );
  }

  /// Une saisie vide ou illisible ne change rien ; en quittant le champ, la
  /// valeur réellement utilisée est affichée.
  Widget _champ(
    TextEditingController ctrl,
    String libelle,
    EngineParams Function(EngineParams, double) modifier,
  ) =>
      Focus(
        canRequestFocus: false,
        skipTraversal: true,
        onFocusChange: (focus) {
          if (!focus && mounted) _syncControllers(ref.read(engineParamsProvider));
        },
        child: TextField(
          controller: ctrl,
          keyboardType: const TextInputType.numberWithOptions(decimal: true),
          decoration: InputDecoration(labelText: libelle),
          onChanged: (texte) {
            final v = _nombre(texte);
            if (v != null) _update((p) => modifier(p, v));
          },
        ),
      );

  List<Widget> _champsMise(EngineParams params) => [
          _champ(_bankCtrl, 'Bankroll (unités)', (p, v) => p.copyWith(bankroll: v)),
          const SizedBox(height: 12),
          DropdownButtonFormField<double>(
            initialValue: params.fractionKelly,
            decoration: const InputDecoration(labelText: 'Fraction de Kelly'),
            items: const [
              DropdownMenuItem(value: 0.1, child: Text('Prudent (10 %)')),
              DropdownMenuItem(value: 0.25, child: Text('Standard (25 %)')),
              DropdownMenuItem(value: 0.5, child: Text('Agressif (50 %)')),
            ],
            onChanged: (v) => _update((p) => p.copyWith(fractionKelly: v)),
          ),
        ];

  List<Widget> _champsMoteur(EngineParams params) => [
          DropdownButtonFormField<String>(
            initialValue: params.modeRecence,
            decoration: const InputDecoration(labelText: 'Pondération récence'),
            items: modeRecenceOptions.map((o) => DropdownMenuItem(value: o.key, child: Text(o.value))).toList(),
            onChanged: (v) => _update((p) => p.copyWith(modeRecence: v)),
          ),
          const SizedBox(height: 12),
          _champ(_kCtrl, 'Contraste des probabilités (k)', (p, v) => p.copyWith(contraste: v)),
          const SizedBox(height: 12),
          _champ(_sensPoidsCtrl, 'Sensibilité au poids (%/kg)', (p, v) => p.copyWith(sensibilitePoids: v)),
          const SizedBox(height: 12),
          Row(
            children: [
              Expanded(
                child: _champ(_ageMinCtrl, 'Âge optimal min', (p, v) => p.copyWith(ageMin: v)),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: _champ(_ageMaxCtrl, 'Âge optimal max', (p, v) => p.copyWith(ageMax: v)),
              ),
            ],
          ),
          const SizedBox(height: 12),
          _champ(_shrinkCtrl, 'Lissage petits historiques', (p, v) => p.copyWith(shrink: v)),
          const SizedBox(height: 12),
          _champ(_coefIneditCtrl, 'Coefficient inédit', (p, v) => p.copyWith(coefInedit: v)),
          const SizedBox(height: 12),
          _champ(_malusIncCtrl, 'Intensité malus incident', (p, v) => p.copyWith(malusIncident: v)),
        ];
}
