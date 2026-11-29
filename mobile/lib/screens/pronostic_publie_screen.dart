import 'package:flutter/material.dart';

import '../widgets/pronostic_publie_view.dart';

/// Pronostic publié d'une course du programme, ouvert depuis Partants pour
/// tous les paliers (tranche intermédiaire avant les stories 11.2/11.3).
class PronosticPublieScreen extends StatelessWidget {
  final int courseId;

  const PronosticPublieScreen({super.key, required this.courseId});

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('Pronostic publié')),
    body: ListView(
      padding: const EdgeInsets.all(16),
      children: [PronosticPublieView(courseId: courseId)],
    ),
  );
}
