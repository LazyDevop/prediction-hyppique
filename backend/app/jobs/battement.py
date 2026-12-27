"""Battement de cœur des services en boucle (story 7.2-B2b).

Chaque boucle (`ingestion`, `cotes`, `pronostics`, `sauvegarde`) appelle
`battre()` une fois par passe : l'heure courante (secondes depuis l'époque)
est écrite dans un fichier, `/tmp/battement` par défaut
(`BATTEMENT_FICHIER`). Jamais pendant l'attente de la base à `head` : un
service qui attend la migration n'est pas « en bonne santé ».

Le healthcheck du compose lance :

    python -m app.jobs.battement --age-max <secondes>

Code 0 si le dernier battement a au plus `--age-max` secondes, 1 sinon
(fichier absent, illisible ou trop ancien). Un échec marque seulement le
conteneur `unhealthy` ; Docker ne le redémarre pas.

Module sans dépendance hors de la bibliothèque standard : le healthcheck
reste rapide et léger.
"""

import argparse
import logging
import math
import os
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional

logger = logging.getLogger(__name__)

VARIABLE_FICHIER = "BATTEMENT_FICHIER"
FICHIER_DEFAUT = "/tmp/battement"
# Battement daté dans le futur toléré (dérive d'horloge) ; au-delà, refusé.
AVANCE_MAX_S = 60.0


def chemin() -> Path:
    """Fichier du battement, relu à chaque appel (les tests le changent)."""
    return Path(os.environ.get(VARIABLE_FICHIER) or FICHIER_DEFAUT)


def battre(horloge: Callable[[], float] = time.time) -> None:
    """Écrit l'heure courante (temporaire puis renommage atomique). Une
    erreur d'écriture est journalisée et n'arrête jamais la boucle."""
    fichier = chemin()
    temporaire = fichier.with_name(fichier.name + ".tmp")
    try:
        temporaire.write_text(f"{horloge():.3f}\n", encoding="ascii")
        os.replace(temporaire, fichier)
    except OSError as erreur:
        logger.warning("Battement non écrit dans %s : %s", fichier, erreur)


def age(horloge: Callable[[], float] = time.time) -> Optional[float]:
    """Âge du dernier battement en secondes ; None si absent, illisible, non
    fini (inf, nan) ou daté de plus de AVANCE_MAX_S dans le futur (horloge
    reculée) : une boucle morte ne reste jamais « saine »."""
    try:
        dernier = float(chemin().read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None
    if not math.isfinite(dernier):
        return None
    valeur = horloge() - dernier
    if valeur < -AVANCE_MAX_S:
        return None
    return valeur


def frais(age_max: float, horloge: Callable[[], float] = time.time) -> bool:
    valeur = age(horloge)
    return valeur is not None and valeur <= age_max


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Healthcheck : le dernier battement est-il assez récent ?")
    parser.add_argument("--age-max", type=float, required=True, help="Âge maximal du battement, en secondes")
    args = parser.parse_args(argv)
    valeur = age()
    if valeur is None:
        print(f"Aucun battement valable dans {chemin()} (absent, illisible, non fini ou daté dans le futur)")
        return 1
    if valeur > args.age_max:
        print(f"Dernier battement il y a {valeur:.0f} s (maximum {args.age_max:.0f} s)")
        return 1
    print(f"Dernier battement il y a {valeur:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
