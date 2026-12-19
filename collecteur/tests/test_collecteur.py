"""Tests du collecteur (sans broker) : python3 -m unittest discover -s tests"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collecteur as C  # noqa: E402
from datetime import datetime  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

PARIS = ZoneInfo("Europe/Paris")
T_23H = int(datetime(2026, 12, 19, 23, 0, tzinfo=PARIS).timestamp())   # heures creuses
T_12H = int(datetime(2026, 12, 19, 12, 0, tzinfo=PARIS).timestamp())   # heures pleines


class Horloge:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def message(boot, whs, ps=(100.0, 200.0, 300.0)):
    return json.dumps({"id": "t", "boot": boot, "v": 230.0, "voies": [
        {"n": k + 1, "nom": f"V{k+1}", "i": ps[k] / 230, "p": ps[k], "wh": whs[k]} for k in range(3)
    ]}).encode()


def service(horloge, chemin=":memory:"):
    cfg = C.charger_config(None)
    cfg["stockage"]["base"] = chemin
    return C.Service(cfg, horloge)


class TestTarif(unittest.TestCase):
    def test_heures_creuses_a_cheval_sur_minuit(self):
        t = C.Tarif("Europe/Paris", ["22:30-06:30"])
        self.assertTrue(t.est_creuse(T_23H))
        self.assertTrue(t.est_creuse(T_23H + 7 * 3600))       # 06:00
        self.assertFalse(t.est_creuse(T_23H + 8 * 3600))      # 07:00
        self.assertFalse(t.est_creuse(T_12H))
        self.assertEqual(t.jour(T_23H), "2026-12-19")


class TestAgregation(unittest.TestCase):
    def setUp(self):
        self.h = Horloge(T_12H)          # début de minute
        self.s = service(self.h)
        self.a = self.s.agregateur

    def test_energie_par_difference_de_cumuls(self):
        self.a.traiter("capteur/t/mesures", message(1, (10, 20, 30)))   # référence : 0
        self.h.t += 10
        self.a.traiter("capteur/t/mesures", message(1, (11, 22, 33)))
        self.h.t += 60
        lignes = self.a.extraire()
        wh = {l[1]: l[7] for l in lignes}
        self.assertEqual(wh, {1: 1.0, 2: 2.0, 3: 3.0})
        self.assertEqual(lignes[0][8], 2)             # 2 messages dans la minute

    def test_redemarrage_esp32(self):
        self.a.traiter("capteur/t/mesures", message(1, (100, 100, 100)))
        self.h.t += 10
        self.a.traiter("capteur/t/mesures", message(2, (0.5, 0.5, 0.5)))   # cumul reparti de 0
        self.h.t += 60
        self.assertEqual({l[1]: l[7] for l in self.a.extraire()}, {1: 0.5, 2: 0.5, 3: 0.5})

    def test_minute_en_cours_pas_extraite(self):
        self.a.traiter("capteur/t/mesures", message(1, (1, 1, 1)))
        self.assertEqual(self.a.extraire(), [])
        self.assertEqual(len(self.a.extraire(tout=True)), 3)

    def test_message_illisible(self):
        self.a.traiter("capteur/t/mesures", b"pas du json")
        self.assertEqual(self.a.nb_rejets, 1)

    def test_etat(self):
        self.a.traiter("capteur/t/etat", b"en_ligne")
        self.assertEqual(self.a.instantane()["t"]["en_ligne"], "en_ligne")


class TestStockage(unittest.TestCase):
    def test_ecriture_et_api(self):
        h = Horloge(T_23H - 60)              # 22:59 Paris : heures creuses
        s = service(h)
        s.agregateur.traiter("capteur/t/mesures", message(1, (0, 0, 0)))
        h.t += 10
        s.agregateur.traiter("capteur/t/mesures", message(1, (2, 4, 6)))
        h.t += 60
        self.assertEqual(s.vider(), 3)
        jours = s.api_jours({"depuis": ["2026-12-01"]})["jours"]
        self.assertEqual([(j["voie"], j["wh_hc"], j["wh_hp"], j["nom"]) for j in jours],
                         [(1, 2.0, 0.0, "V1"), (2, 4.0, 0.0, "V2"), (3, 6.0, 0.0, "V3")])
        mins = s.api_minutes({"depuis": ["0"]})["minutes"]
        self.assertEqual(len(mins), 3)
        self.assertAlmostEqual(mins[0]["p_moy"], 100.0)

    def test_fusion_meme_minute(self):
        h = Horloge(T_12H)
        s = service(h)
        s.agregateur.traiter("capteur/t/mesures", message(1, (0, 0, 0)))
        s.vider(tout=True)                        # ex. arrêt du service en cours de minute
        h.t += 10
        s.agregateur.traiter("capteur/t/mesures", message(1, (1, 1, 1), ps=(300, 300, 300)))
        s.vider(tout=True)
        r = s.stockage.lire("SELECT * FROM mesures_minute WHERE voie=1", ())[0]
        self.assertEqual(r["n"], 2)
        self.assertAlmostEqual(r["p_moy"], 200.0)
        self.assertAlmostEqual(r["wh"], 1.0)


if __name__ == "__main__":
    unittest.main()
