import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../models/pronostic_publie.dart';
import '../providers/pronostic_provider.dart';
import 'probability_gauge.dart';

const messagePronosticPublieIndisponible = 'Pronostic indisponible pour cette course';
const messagePronosticPublieErreur = 'Connexion impossible — pronostic non chargé';
const mentionDonneesIncompletes = 'données incomplètes';

String _heure(DateTime d) => '${d.hour} h ${d.minute.toString().padLeft(2, '0')}';

/// « Pronostic du matin (8 h 00) » ou « Pronostic de 14 h 35 · H-30 » ;
/// [local] est l'instant de publication déjà dans le fuseau affiché.
String enTetePronosticPublie(String horizon, DateTime local) {
  final heure = _heure(local);
  if (horizon == 'matin') return 'Pronostic du matin ($heure)';
  final minutes = RegExp(r'^h(\d+)$').firstMatch(horizon)?.group(1);
  return minutes == null ? 'Pronostic de $heure' : 'Pronostic de $heure · H-$minutes';
}

/// Dernier pronostic publié par le serveur pour une course du programme :
/// en-tête (horizon et heure locale), classement, ou indisponible. Sans
/// défilement propre : s'insère dans une liste.
class PronosticPublieView extends ConsumerWidget {
  final int courseId;

  const PronosticPublieView({super.key, required this.courseId});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final etat = ref.watch(pronosticPublieProvider(courseId));
    return etat.when(
      loading: () => const Padding(
        padding: EdgeInsets.symmetric(vertical: 24),
        child: Center(child: CircularProgressIndicator()),
      ),
      error: (_, _) => _Erreur(onReessayer: () => ref.invalidate(pronosticPublieProvider(courseId))),
      data: (p) => p == null || p.chevaux.isEmpty
          ? const _Indisponible()
          : _Classement(pronostic: p, local: ref.watch(versHeureLocaleProvider)(p.publieLe)),
    );
  }
}

/// Aucun pronostic publié (ou sans partant) : rien à relire.
class _Indisponible extends StatelessWidget {
  const _Indisponible();

  @override
  Widget build(BuildContext context) => const Padding(
    padding: EdgeInsets.symmetric(vertical: 16),
    child: Text(messagePronosticPublieIndisponible, textAlign: TextAlign.center),
  );
}

/// Lecture en échec (réseau, serveur) : distinct de « indisponible ».
class _Erreur extends StatelessWidget {
  final VoidCallback onReessayer;

  const _Erreur({required this.onReessayer});

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 16),
    child: Column(
      children: [
        const Text(messagePronosticPublieErreur, textAlign: TextAlign.center),
        const SizedBox(height: 8),
        TextButton(onPressed: onReessayer, child: const Text('Réessayer')),
      ],
    ),
  );
}

class _Classement extends StatelessWidget {
  final PronosticPublie pronostic;
  final DateTime local;

  const _Classement({required this.pronostic, required this.local});

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final maxProb = pronostic.chevaux.map((c) => c.probabilite).fold(0.0, (a, b) => a > b ? a : b);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Semantics(
          header: true,
          child: Text(enTetePronosticPublie(pronostic.horizon, local), style: theme.textTheme.titleMedium),
        ),
        if (pronostic.degrade)
          Padding(
            padding: const EdgeInsets.only(top: 4),
            child: Text(mentionDonneesIncompletes, style: theme.textTheme.bodySmall?.copyWith(color: Colors.amber)),
          ),
        const SizedBox(height: 8),
        for (final c in pronostic.chevaux)
          Card(
            key: ValueKey('pronostic-publie-${c.numPmu}'),
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
              child: Row(
                children: [
                  SizedBox(width: 28, child: Text('${c.rang}', style: theme.textTheme.titleMedium)),
                  SizedBox(width: 44, child: Text('n° ${c.numPmu}')),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(c.nom ?? 'N° ${c.numPmu}', overflow: TextOverflow.ellipsis),
                        const SizedBox(height: 4),
                        ProbabilityGauge(modele: c.probabilite, maxProb: maxProb),
                      ],
                    ),
                  ),
                ],
              ),
            ),
          ),
      ],
    );
  }
}
