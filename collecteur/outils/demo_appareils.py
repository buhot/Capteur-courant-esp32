#!/usr/bin/env python3
"""Essayer « Mes appareils » sur un PC, sans capteur : maison SIMULÉE, une mesure par seconde.

    python3 outils/demo_appareils.py      puis http://localhost:8080/app/appareils.html

Taper le nom d'un appareil (ou son début) pour l'allumer ou l'éteindre : bouilloire, four...
"""
import json
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collecteur as C  # noqa: E402
from maison_simulee import APPAREILS, Maison  # noqa: E402

cfg = C.charger_config(None)
cfg["stockage"]["base"] = ":memory:"
service = C.Service(cfg)
maison = Maison()


def mesurer():
    seq = 0
    while True:
        seq += 1
        i, pic = maison.seconde()
        service.recevoir("capteur/simulation/rapide",
                         json.dumps({"boot": 1, "seq": seq, "i": i, "max": pic}).encode())
        time.sleep(1)


threading.Thread(target=mesurer, daemon=True).start()
threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", 8080), C.fabriquer_handler(service)).serve_forever,
                 daemon=True).start()
print(__doc__)
for ligne in sys.stdin:
    nom = next((n for n in APPAREILS if ligne.strip() and n.lower().startswith(ligne.strip().lower())), None)
    if nom is None:
        print("Appareils :", ", ".join(APPAREILS))
    elif nom in maison.en_marche:
        maison.eteindre(nom)
        print(nom, "éteint")
    else:
        maison.allumer(nom)
        print(nom, "allumé")
