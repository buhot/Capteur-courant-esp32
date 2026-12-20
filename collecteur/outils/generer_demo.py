#!/usr/bin/env python3
"""Remplit une base SQLite de démonstration avec des mesures SIMULÉES.

Sert à voir le site d'analyse sans le prototype ni le Raspberry. Les valeurs sont
inventées (profils typiques PAC / cuisine / éclairage + bruit aléatoire) : elles ne
représentent aucune mesure réelle. L'appareil s'appelle « demo » pour ne jamais se
mélanger aux vraies données.

    python3 outils/generer_demo.py --base /tmp/demo.sqlite --jours 14
    python3 collecteur.py --sans-mqtt -c outils/demo.toml
"""
import argparse
import math
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collecteur as C  # noqa: E402

NOMS = {1: "PAC", 2: "Cuisine", 3: "Eclairage"}


def puissance(voie: int, heure: float, jour: int, alea: random.Random) -> float:
    """Puissance simulée (W) selon l'heure locale décimale."""
    if voie == 1:     # pompe à chaleur : cycles, plus forte la nuit et le matin
        base = 900 + 500 * math.cos((heure - 5) / 24 * 2 * math.pi)
        en_marche = (int(heure * 4) + jour) % 3 != 0
        return max(0.0, (base if en_marche else 25) + alea.gauss(0, 40))
    if voie == 2:     # cuisine : frigo + repas
        p = 60 + (40 if int(heure * 6) % 2 else 0)
        for repas, duree, pmax in ((7.5, 0.5, 1800), (12.5, 1.0, 2500), (19.5, 1.2, 3000)):
            if repas <= heure < repas + duree:
                p += pmax * alea.uniform(0.3, 1.0)
        return max(0.0, p + alea.gauss(0, 10))
    # éclairage : matin et soirée
    if 6.5 <= heure < 8 or 17 <= heure < 23.5:
        return max(0.0, 120 + alea.gauss(0, 15))
    return max(0.0, 8 + alea.gauss(0, 2))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="demo.sqlite")
    ap.add_argument("--jours", type=int, default=14)
    ap.add_argument("--graine", type=int, default=1)
    a = ap.parse_args()
    alea = random.Random(a.graine)
    tarif = C.Tarif("Europe/Paris", ["22:30-06:30"])
    stockage = C.Stockage(a.base, tarif)
    fin = int(time.time() // 60 * 60)
    debut = fin - a.jours * 86400
    noms = {("demo", v): n for v, n in NOMS.items()}
    lot = []
    for ts in range(debut, fin, 60):
        d = tarif.local(ts)
        heure = d.hour + d.minute / 60
        for voie in NOMS:
            p = puissance(voie, heure, d.toordinal(), alea)
            lot.append(("demo", voie, ts, p, p * 1.1, p / 230, 230.0, p / 60, 6))
        if len(lot) > 20000:
            stockage.ecrire(lot, noms)
            lot = []
    stockage.ecrire(lot, noms)
    print(f"{a.base} : {a.jours} jours simulés pour l'appareil « demo »")


if __name__ == "__main__":
    main()
