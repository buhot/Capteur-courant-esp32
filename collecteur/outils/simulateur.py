#!/usr/bin/env python3
"""Simule un boîtier ESP32 : publie de fausses mesures toutes les N secondes.

Sert à tester le collecteur et le broker sans le prototype.
Exemple : python3 outils/simulateur.py --hote 127.0.0.1 -u capteur -p motdepasse
Les valeurs sont aléatoires : elles ne représentent aucune mesure réelle.
"""
import argparse
import json
import random
import time

import paho.mqtt.client as mqtt

ap = argparse.ArgumentParser()
ap.add_argument("--hote", default="127.0.0.1")
ap.add_argument("--port", type=int, default=1883)
ap.add_argument("-u", "--utilisateur", default="")
ap.add_argument("-p", "--mot-de-passe", default="")
ap.add_argument("--id", default="simu1")
ap.add_argument("--periode", type=float, default=10)
ap.add_argument("--nombre", type=int, default=0, help="0 = sans fin")
a = ap.parse_args()

c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"simulateur-{a.id}")
if a.utilisateur:
    c.username_pw_set(a.utilisateur, a.mot_de_passe)
c.will_set(f"capteur/{a.id}/etat", "hors_ligne", retain=True)
c.connect(a.hote, a.port)
c.loop_start()
c.publish(f"capteur/{a.id}/etat", "en_ligne", retain=True)

boot = random.getrandbits(32)
wh = [0.0, 0.0, 0.0]
noms = ["PAC", "Cuisine", "Eclairage"]
seq = 0
while a.nombre == 0 or seq < a.nombre:
    seq += 1
    voies = []
    for k in range(3):
        p = max(0.0, random.gauss([800, 150, 40][k], 30))
        wh[k] += p * a.periode / 3600
        voies.append({"n": k + 1, "nom": noms[k], "i": round(p / 230, 3), "p": round(p, 1),
                      "s": round(p, 1), "pf": -1, "wh": round(wh[k], 2)})
    msg = {"id": a.id, "fw": "simu", "boot": boot, "seq": seq, "up": int(seq * a.periode),
           "v": 230.0, "v_mesuree": False, "rssi": -60, "voies": voies}
    c.publish(f"capteur/{a.id}/mesures", json.dumps(msg)).wait_for_publish()
    print(json.dumps(msg))
    if a.nombre == 0 or seq < a.nombre:
        time.sleep(a.periode)
c.loop_stop()
