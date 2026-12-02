"""Point d'entrée FastAPI (cahier des charges section 5) — cible uvicorn de
`Dockerfile` (`app.main:app`). Ne fait que rassembler les trois routeurs
existants (courses, chevaux, analyse) sans préfixe de chemin : le
`postman_collection.json` et le mode de repli vision pointent vers des
chemins nus (`/courses`, `/analyse`, `/extraction/*`)."""

import logging
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.acces_restreint import installer as installer_acces_restreint
from app.api.deps_droits import valider_au_demarrage as valider_palier_par_defaut
from app.api.routes_analyse import router as routes_analyse_router
from app.api.routes_chevaux import router as routes_chevaux_router
from app.api.routes_courses import router as routes_courses_router
from app.api.routes_dashboard import router as routes_dashboard_router
from app.api.routes_pronostics import router as routes_pronostics_router

# uvicorn est lancé par os.execv (scripts/demarrer_api.py) : processus neuf
# où seuls les loggers d'uvicorn sont configurés. Sans ceci, les INFO de
# l'application (palier en vigueur, etc.) sont filtrés. Sans effet si la
# racine a déjà un gestionnaire.
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# Story 11.2 : PALIER_PAR_DEFAUT inconnu = refus de démarrer (RuntimeError
# qui nomme la variable, jamais la valeur).
valider_palier_par_defaut()

app = FastAPI(title="Prediction Hippique")

# Story 7.8 : verrou par secret partagé tant que les comptes n'existent pas.
# Ajouté AVANT CORS : Starlette rend le dernier middleware ajouté le plus
# externe, donc CORS répond au pré-vol avant le verrou. Lève RuntimeError
# si APP_ENV=production sans secret (refus de démarrer).
installer_acces_restreint(
    app,
    os.environ.get("ACCES_RESTREINT_SECRET", ""),
    os.environ.get("APP_ENV", ""),
)

# Le client mobile est aussi buildable en web (flutter run -d chrome), où le
# navigateur applique CORS entre l'origine localhost du dev server et cette
# API -- sans middleware, toute requête cross-origin échoue silencieusement
# côté navigateur (le client natif Android/iOS n'est lui pas concerné).
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(routes_courses_router)
app.include_router(routes_chevaux_router)
app.include_router(routes_analyse_router)
app.include_router(routes_dashboard_router)
app.include_router(routes_pronostics_router)


@app.api_route("/health", methods=["GET", "HEAD"], include_in_schema=False)
def health():
    # Seule route exemptée du verrou d'accès restreint (sonde de vie).
    return {"status": "ok"}
