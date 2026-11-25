import 'package:flutter/material.dart';

import '../models/horse.dart';
import 'auth_styles.dart';
import 'transparency_label.dart';

class HorseCard extends StatelessWidget {
  final Horse horse;

  /// Nuls : lecture seule (palier Gratuit).
  final VoidCallback? onTap;
  final VoidCallback? onDelete;

  const HorseCard({super.key, required this.horse, this.onTap, this.onDelete});

  @override
  Widget build(BuildContext context) {
    final sousTitre = transparencyLabel(horse, horse.performances.length) ??
        '${horse.performances.length} perf(s)';

    return Card(
      child: ListTile(
        onTap: onTap,
        leading: CircleAvatar(
          backgroundColor: JetonsAuth.gold,
          foregroundColor: JetonsAuth.onGold,
          child: Text(horse.numPmu?.toString() ?? '?'),
        ),
        title: Text(horse.nom, style: const TextStyle(fontWeight: FontWeight.bold)),
        subtitle: Text(
          '${horse.age ?? '—'} ans · ${horse.poids ?? '—'} kg · ${horse.cote != null ? 'cote ${horse.cote}' : 'cote —'} · $sousTitre',
        ),
        trailing: onDelete == null ? null : IconButton(icon: const Icon(Icons.delete_outline), onPressed: onDelete),
      ),
    );
  }
}
