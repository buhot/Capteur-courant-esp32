#!/usr/bin/env python3
"""Lit la puissance de la pompe à chaleur (PowerTag de la box Wiser), en lecture seule.

Écrit le dernier relevé dans /run/capteur-pac/etat.json : {"ts": ..., "w": ...}.
Le collecteur s'en sert pour retirer la pompe à chaleur du courant total avant de
chercher les appareils (voir detecteur.py). Service séparé du collecteur, car la clé
de la box appartient à l'utilisateur qui l'a saisie : ~/.config/wiser/cle, créée par
lire_wiser.py (projet « Tableau de bord maison »). La clé n'est ni copiée ni affichée.

    python3 pompe_a_chaleur.py 192.168.1.81 --essai     # affiche 6 relevés puis s'arrête
"""
import argparse
import ipaddress
import json
import logging
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

log = logging.getLogger("pompe_a_chaleur")

FICHIER_CLE = Path.home() / ".config" / "wiser" / "cle"
ETAT = Path("/run/capteur-pac/etat.json")
RACINE = "/data/v2/domain/"
PERIODE_S = 5               # lecture de la seule rubrique des équipements (réponse courte)
PERIODE_COMPLETE_S = 15     # si la box ne sait donner que toutes ses données (réponse longue)
PAUSE_ERREUR_S = 30


class Box:
    def __init__(self, adresse: str, cle: str, equipement: int | None = None):
        # La box signe elle-même son certificat : il ne peut pas être vérifié.
        # L'adresse est limitée au réseau local dans main().
        contexte = ssl.create_default_context()
        contexte.check_hostname = False
        contexte.verify_mode = ssl.CERT_NONE
        self.ouvreur = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=contexte))
        self.base = f"https://{adresse}{RACINE}"
        self.cle = cle
        self.equipement = equipement
        self.courte = True                      # la rubrique « Equipment » répond seule
        self.periode = PERIODE_S

    def demander(self, rubrique: str = ""):
        requete = urllib.request.Request(self.base + rubrique, headers={"SECRET": self.cle})
        with self.ouvreur.open(requete, timeout=10) as reponse:
            texte = reponse.read().decode("utf-8", "ignore")
        return json.loads("".join(c for c in texte if ord(c) >= 32))    # caractères de contrôle parasites

    def puissance(self) -> float:
        """Puissance de la pompe à chaleur en watts."""
        if self.equipement is not None and self.courte:
            try:
                return trouver(self.demander("Equipment"), self.equipement)
            except (urllib.error.HTTPError, ValueError, KeyError, TypeError) as e:
                if isinstance(e, urllib.error.HTTPError) and e.code == 401:
                    raise
                log.info("la box ne donne pas les équipements seuls (%s) : lecture complète", e)
                self.courte, self.periode = False, PERIODE_COMPLETE_S
        donnees = self.demander()
        if self.equipement is None:
            tags = donnees.get("PTE", [])
            if len(tags) != 1:
                raise ValueError(f"{len(tags)} PowerTag trouvés : indique le numéro avec --equipement")
            self.equipement = tags[0]["EquipmentId"]
        return trouver(donnees["Equipment"], self.equipement)


def trouver(equipements, numero: int) -> float:
    if not isinstance(equipements, list):
        raise ValueError("réponse inattendue de la box")
    for e in equipements:
        if e.get("id") == numero:
            return float(e["TotalActivePower"])
    raise ValueError(f"équipement {numero} absent")


def ecrire(ts: float, watts: float, cible: Path = ETAT) -> None:
    provisoire = cible.with_suffix(".tmp")
    provisoire.write_text(json.dumps({"ts": round(ts, 1), "w": watts}))
    os.replace(provisoire, cible)               # le collecteur ne lit jamais un fichier à moitié écrit


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("adresse", help="adresse IP de la box Wiser")
    ap.add_argument("--equipement", type=int, help="numéro de l'équipement, s'il y a plusieurs PowerTag")
    ap.add_argument("--essai", action="store_true", help="afficher 6 relevés sans rien écrire")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        locale = ipaddress.IPv4Address(args.adresse).is_private
    except ValueError:
        locale = False
    if not locale:
        sys.exit("Donne l'adresse de la box sur ton réseau local, par exemple 192.168.1.81.")
    try:
        cle = FICHIER_CLE.read_text().strip()
    except OSError:
        sys.exit("Clé de la box absente : lance d'abord lire_wiser.py.")

    box, en_panne, restants = Box(args.adresse, cle, args.equipement), False, 6
    while restants:
        debut = time.time()                     # avant la lecture : le relevé n'est jamais daté trop tard
        try:
            watts = box.puissance()
        except (OSError, ValueError, KeyError, TypeError) as e:
            if isinstance(e, urllib.error.HTTPError) and e.code == 401:
                sys.exit("Clé refusée par la box.")
            if not en_panne:
                log.warning("box illisible, nouvel essai toutes les %d s : %s", PAUSE_ERREUR_S, e)
            en_panne = True
            time.sleep(PAUSE_ERREUR_S)
            restants -= args.essai
            continue
        if en_panne:
            log.info("la box répond de nouveau")
            en_panne = False
        if args.essai:
            print(f"{time.strftime('%H:%M:%S')}  {watts:.0f} W  (réponse en {time.time() - debut:.1f} s)")
            restants -= 1
        else:
            ecrire(debut, watts)
        time.sleep(max(1.0, box.periode - (time.time() - debut)))


if __name__ == "__main__":
    main()
