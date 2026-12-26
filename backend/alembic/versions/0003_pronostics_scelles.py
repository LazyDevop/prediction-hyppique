"""Pronostic scellé dès son commit : plus aucune ligne ajoutée à un run publié.

PostgreSQL seulement : sur SQLite, cette révision ne fait rien (comme 0002, la
sécurité de la base n'existe que sur PostgreSQL).

Audit du 2026-12-26 (anomalie N1) : la politique RLS d'insertion de
`prediction_chevaux` ne vérifie que la variante du run parent. Sans autre
garde, `role_ingestion` pouvait ajouter des chevaux (même en double) à
n'importe quel run `live` ou `rejeu` déjà publié, et `role_api` à n'importe
quel run `app`, y compris celui d'une autre installation. Un pronostic publié
restait donc altérable par ajout.

Garde : un trigger BEFORE INSERT refuse toute ligne dont le run parent n'a
pas été créé par la transaction en cours. Le code n'écrit un run et ses
chevaux qu'en une transaction (Repository.save_prediction_run et
enregistrer_pronostic) : une fois validé, le run est scellé.

Test « créé par la transaction en cours » : le `xmin` du run (transaction qui
a écrit la ligne) est encore « in progress » selon `pg_xact_status`. Une
ligne écrite par une autre transaction en cours est invisible (MVCC) ; seule
reste visible et « in progress » une ligne de la transaction courante,
sous-transactions (SAVEPOINT, même libérées) comprises. `xmin` est un xid
32 bits : il est complété en xid8 par son écart (modulo 2^32, signé) au xid
de la transaction principale, comme PostgreSQL compare les xid. Un `xmin` trop
ancien pour être connu donne NULL, donc refus. Rien de tout cela n'est
falsifiable par un rôle applicatif (pas de réglage de session en jeu).

Le trigger vaut aussi pour le propriétaire des tables (les triggers
s'appliquent à tous, sauf `session_replication_role = replica`, réservé au
super-utilisateur) : il ferme l'ajout, pas la réécriture (anomalie E1,
story 7.2-B).

Revision ID: 0003_pronostics_scelles
Revises: 0002_schemas_roles_droits
Create Date: 2026-12-26

"""
from typing import Sequence, Union

from alembic import op


revision: str = '0003_pronostics_scelles'
down_revision: Union[str, Sequence[str], None] = '0002_schemas_roles_droits'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


FONCTION = "courses.refuser_ajout_a_un_run_scelle"
XID_COMPLET = "courses.xid_complet"
TRIGGER = "pronostic_scelle"
TABLE = "courses.prediction_chevaux"


def _postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    if not _postgresql():
        return
    # SECURITY INVOKER (défaut) : la lecture du run passe par la politique
    # `lecture` du rôle qui insère. search_path figé : aucun objet d'un autre
    # schéma ne peut s'intercaler (noms qualifiés de toute façon).
    # xid 32 bits -> xid8, comme PostgreSQL compare les xid : l'écart modulo
    # 2^32, ramené dans [-2^31, 2^31), autour de `reference` (le xid8 de la
    # transaction principale ; celui d'un SAVEPOINT est plus grand et peut
    # passer à l'époque suivante). Fonction pure, testée aux frontières.
    op.execute(f"""
CREATE FUNCTION {XID_COMPLET}(bas bigint, reference bigint) RETURNS bigint
LANGUAGE sql IMMUTABLE STRICT
SET search_path = pg_catalog, pg_temp
AS $$
SELECT reference
    + ((bas - (reference & 4294967295) + 2147483648) % 4294967296 + 4294967296) % 4294967296
    - 2147483648
$$
""")
    op.execute(f"""
CREATE FUNCTION {FONCTION}() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    ecrit_par xid;
    candidat bigint;
BEGIN
    SELECT r.xmin INTO ecrit_par FROM courses.prediction_runs r WHERE r.id = NEW.run_id;
    IF NOT FOUND THEN
        -- Run inexistant : la clé étrangère refusera la ligne.
        RETURN NEW;
    END IF;
    candidat := {XID_COMPLET}(ecrit_par::text::bigint, pg_current_xact_id()::text::bigint);
    IF candidat < 0 OR pg_xact_status(candidat::text::xid8) IS DISTINCT FROM 'in progress' THEN
        RAISE EXCEPTION 'Pronostic % scellé : aucune ligne ne s''ajoute à un run déjà validé', NEW.run_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$
""")
    op.execute(f"REVOKE ALL ON FUNCTION {FONCTION}() FROM PUBLIC")
    op.execute(
        f"CREATE TRIGGER {TRIGGER} BEFORE INSERT ON {TABLE} "
        f"FOR EACH ROW EXECUTE FUNCTION {FONCTION}()"
    )


def downgrade() -> None:
    if not _postgresql():
        return
    op.execute(f"DROP TRIGGER IF EXISTS {TRIGGER} ON {TABLE}")
    op.execute(f"DROP FUNCTION IF EXISTS {FONCTION}()")
    op.execute(f"DROP FUNCTION IF EXISTS {XID_COMPLET}(bigint, bigint)")
