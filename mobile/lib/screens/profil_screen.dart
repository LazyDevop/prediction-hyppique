import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../data/remote/compte_api.dart';
import '../providers/auth_provider.dart';
import '../providers/paiement_provider.dart';
import '../providers/palier_provider.dart';
import '../widgets/auth_styles.dart';
import '../widgets/cadre_auth.dart';
import '../widgets/device_row.dart';
import '../widgets/settings_row.dart';
import 'email_secours_screen.dart';
import 'mes_appareils_screen.dart';
import 'offres_screen.dart';
import 'settings_screen.dart';

const messageChargementProfil = 'Impossible de charger votre profil.';
const messageProfilNonActualise = 'Profil non actualisé — réessayez';

/// Route de Réglages, partagée avec l'en-tête web large : un écran déjà
/// ouvert est retrouvé après une bascule large/étroit.
const routeReglages = 'reglages';

/// Posé par la coquille web large au-dessus de sa colonne de droite : son
/// en-tête a déjà « Réglages ». Lu dans l'arbre (et non passé au
/// constructeur) : un Profil ouvert change de pile à la bascule
/// large/étroit.
class CoquilleLarge extends InheritedWidget {
  const CoquilleLarge({super.key, required super.child});

  static bool contient(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<CoquilleLarge>() != null;

  @override
  bool updateShouldNotify(CoquilleLarge oldWidget) => false;
}

/// Profil (story 8.4), ouvert depuis l'icône de compte d'Accueil : numéro,
/// email de secours et son état, palier, CGU acceptées, Mes appareils,
/// Offres (story 9.4), Réglages (hors coquille web large), « Se
/// déconnecter ». Duo et QR code sont absents tant que leurs stories ne sont
/// pas livrées (jamais affichés désactivés).
class ProfilScreen extends ConsumerStatefulWidget {
  const ProfilScreen({super.key});

  @override
  ConsumerState<ProfilScreen> createState() => _ProfilScreenState();
}

class _ProfilScreenState extends ConsumerState<ProfilScreen> {
  ProfilCompte? _profil;
  bool _erreur = false;

  /// Navigation ou déconnexion en cours : un double toucher n'agit qu'une fois.
  bool _occupe = false;

  @override
  void initState() {
    super.initState();
    _charger();
  }

  Future<void> _charger() async {
    if (_erreur) setState(() => _erreur = false);
    try {
      final profil = await ref.read(compteApiProvider).lireProfil();
      if (!mounted) return;
      setState(() => _profil = profil);
      // Lecture réussie ici alors que le palier est tombé faute de réponse.
      final palier = ref.read(palierProvider);
      if (palier.echuLocalement) ref.read(palierProvider.notifier).actualiser();
    } catch (_) {
      if (mounted) setState(() => _erreur = true);
    }
  }

  Future<void> _ouvrir(Widget ecran, {String? nom}) async {
    if (_occupe) return;
    _occupe = true;
    try {
      await Navigator.of(context).push(
        MaterialPageRoute<void>(
          settings: RouteSettings(name: nom),
          builder: (_) => ecran,
        ),
      );
    } finally {
      _occupe = false;
    }
    if (mounted) _charger();
  }

  Future<void> _seDeconnecter() async {
    if (_occupe) return;
    _occupe = true;
    final notifier = ref.read(authProvider.notifier);
    final ok = await confirmer(
      context,
      titre: 'Se déconnecter de cet appareil ?',
      texte: 'Vous devrez recevoir un nouveau code pour vous reconnecter.',
      action: 'Se déconnecter',
    );
    if (!ok) {
      _occupe = false;
      return;
    }
    // La porte détruit la pile (routes poussées comprises) et ouvre Connexion.
    await notifier.seDeconnecter();
  }

  @override
  Widget build(BuildContext context) {
    // Paiement confirmé (même Paiement fermé) : rechargement sans action.
    ref.listen(signalDroitProvider, (_, _) => _charger());
    // Fin du droit pendant que Profil est ouvert (affichée tout de suite,
    // puis relue).
    ref.listen(palierProvider.select((e) => e.palier), (avant, apres) {
      if (avant != null && apres != null) _charger();
    });
    final echu = ref.watch(palierProvider.select((e) => e.echuLocalement));
    final maintenant = ref.watch(horlogeMuraleProvider)();
    final numero = ref.watch(authProvider).value?.numeroMasque ?? '';
    // La réponse du serveur fait foi, sauf échéance passée sans réponse.
    final fin = _profil?.finDroit;
    final profil = echu && fin != null ? _profil?.effectif(fin) : _profil;
    return CadreAuth(
      enfants: [
        Row(
          children: [
            Expanded(
              child: EnTeteAuth(titre: 'Profil', onRetour: () => Navigator.of(context).maybePop()),
            ),
            if (profil != null) PastillePalier(profil.palier),
          ],
        ),
        if (profil == null && _erreur) ...[
          const SizedBox(height: 12),
          const BandeauStatut(fort: true, annonce: true, child: Text(messageChargementProfil)),
          const SizedBox(height: 10),
          CtaFantome(texte: 'Réessayer', onPressed: _charger),
          // Réglages locaux : aucun réseau nécessaire.
          ..._sectionReglages(),
        ] else if (profil == null)
          const Padding(
            padding: EdgeInsets.all(24),
            child: Center(child: CircularProgressIndicator()),
          )
        else ...[
          // Rechargement raté : l'ancien profil reste, avec un avis non bloquant.
          if (_erreur) ...[
            const SizedBox(height: 10),
            BandeauStatut(
              annonce: true,
              child: Row(
                children: [
                  const Expanded(child: Text(messageProfilNonActualise)),
                  LienAuth(texte: 'Réessayer', onPressed: _charger),
                ],
              ),
            ),
          ],
          ..._contenu(profil, numero, maintenant),
        ],
      ],
    );
  }

  List<Widget> _sectionReglages() => [
    if (!CoquilleLarge.contient(context)) ...[
      const TitreSection('Réglages'),
      LigneReglage(
        libelle: 'Paramètres du moteur',
        navigation: true,
        onTap: () => _ouvrir(const SettingsScreen(), nom: routeReglages),
      ),
    ],
  ];

  List<Widget> _contenu(ProfilCompte p, String numero, DateTime maintenant) {
    final email = p.email;
    final offres = ref.watch(offresDisponiblesProvider);
    return [
      // FR-34 : rappel non bloquant, seulement sur un palier payant.
      if (p.palierPayant && !(email != null && p.emailVerifie)) ...[
        const SizedBox(height: 10),
        BandeauStatut(
          fort: true,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const Text.rich(
                TextSpan(
                  children: [
                    TextSpan(
                      text: 'Ajoutez un email de secours vérifié.',
                      style: TextStyle(fontWeight: FontWeight.w700),
                    ),
                    TextSpan(text: ' Il permet de récupérer votre compte si vous perdez votre numéro.'),
                  ],
                ),
              ),
              const SizedBox(height: 8),
              CtaFantome(
                texte: email == null ? 'Ajouter un email de secours' : "Vérifier l'email de secours",
                onPressed: () => _ouvrir(EmailSecoursScreen(emailActuel: email, emailVerifie: p.emailVerifie)),
              ),
            ],
          ),
        ),
      ],
      const TitreSection('Compte'),
      LigneReglage(libelle: 'Numéro', valeur: numero),
      LigneReglage(
        libelle: 'Email de secours',
        valeur: email ?? 'Non renseigné',
        detailWidget: email == null
            ? null
            : EtatEcrit(p.emailVerifie ? 'Vérifié' : 'Non vérifié', attenue: !p.emailVerifie),
        semanticsLabel:
            'Email de secours, ${email ?? 'non renseigné'}${email == null
                ? ''
                : p.emailVerifie
                ? ', vérifié'
                : ', non vérifié'}',
      ),
      LigneReglage(
        libelle: email == null ? 'Ajouter un email de secours' : "Changer d'email de secours",
        action: email == null ? 'Ajouter' : (p.emailVerifie ? 'Modifier' : 'Vérifier'),
        onTap: () => _ouvrir(EmailSecoursScreen(emailActuel: email, emailVerifie: p.emailVerifie)),
      ),
      LigneReglage(
        libelle: "Conditions d'utilisation",
        valeur: 'Version ${p.cguVersion}',
        detail: 'Acceptées le ${formaterDate(p.cguAccepteeLe)}',
      ),
      const TitreSection('Palier'),
      LigneReglage(libelle: 'Palier actif', valeur: p.palier),
      if (p.droitTermine case final termine?)
        LigneReglage(
          libelle: 'Droit ${termine.palier} terminé le ${formaterJourMois(termine.fin, maintenant)}',
          action: offres ? 'Voir les offres' : null,
          onTap: offres ? () => _ouvrir(OffresScreen(palier: p.palier, besoin: termine.palier)) : null,
        )
      else
        LigneReglage(
          libelle: 'Fin du droit',
          valeur: p.finDroit == null
              ? 'Sans date de fin'
              : '${formaterDate(p.finDroit!)} à ${formaterHeure(p.finDroit!)}',
          detail: p.finDroit == null ? null : 'Ensuite : palier Gratuit, données conservées',
        ),
      if (offres)
        LigneReglage(
          libelle: 'Offres',
          valeur: 'Voir les offres',
          navigation: true,
          onTap: () => _ouvrir(OffresScreen(palier: p.palier)),
        ),
      ..._sectionReglages(),
      const TitreSection('Sécurité'),
      LigneReglage(
        libelle: 'Mes appareils',
        valeur: '${p.nbAppareils} sur ${p.limiteAppareils}',
        navigation: true,
        onTap: () => _ouvrir(const MesAppareilsScreen()),
      ),
      const SizedBox(height: 16),
      CtaFantome(texte: 'Se déconnecter', onPressed: _seDeconnecter),
    ];
  }
}
