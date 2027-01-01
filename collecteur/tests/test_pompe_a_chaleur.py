"""Tests de la lecture du PowerTag, avec une fausse box Wiser."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collecteur as C  # noqa: E402
import pompe_a_chaleur as P  # noqa: E402

COMPLET = {"PTE": [{"id": 3, "EquipmentId": 7}],
           "Equipment": [{"id": 6, "TotalActivePower": 50}, {"id": 7, "TotalActivePower": 1480}]}


class FausseBox(P.Box):
    def __init__(self, courte=True, complet=COMPLET):
        super().__init__("192.168.1.81", "cle")
        self.demandes, self.reponse_courte, self.complet = [], courte, complet

    def demander(self, rubrique=""):
        self.demandes.append(rubrique)
        if not rubrique:
            return self.complet
        return self.complet["Equipment"] if self.reponse_courte else {"Error": "inconnu"}


class TestPowerTag(unittest.TestCase):
    def test_lecture_courte_apres_la_premiere(self):
        box = FausseBox()
        self.assertEqual([box.puissance() for _ in range(3)], [1480.0] * 3)
        self.assertEqual(box.demandes, ["", "Equipment", "Equipment"])
        self.assertEqual(box.periode, P.PERIODE_S)

    def test_repli_sur_la_lecture_complete(self):
        box = FausseBox(courte=False)
        self.assertEqual([box.puissance() for _ in range(3)], [1480.0] * 3)
        self.assertEqual(box.demandes, ["", "Equipment", "", ""])
        self.assertEqual(box.periode, P.PERIODE_COMPLETE_S)

    def test_plusieurs_powertag_ne_pas_deviner(self):
        with self.assertRaises(ValueError):
            FausseBox(complet={**COMPLET, "PTE": [{"EquipmentId": 6}, {"EquipmentId": 7}]}).puissance()

    def test_du_fichier_au_detecteur(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = C.charger_config(None)
            cfg["stockage"]["base"] = ":memory:"
            cfg["pompe_a_chaleur"] = {"fichier": f"{d}/etat.json", "capteur": "maison"}
            s = C.Service(cfg, lambda: 1_800_000_000.0)
            s.relever_pac()                                     # service absent : rien ne se passe
            self.assertIsNone(s.detecteur.resume()["pac"])
            P.ecrire(1_799_999_998.0, 1480.0, Path(d, "etat.json"))
            s.relever_pac()
            self.assertAlmostEqual(s.detecteur.resume()["pac"]["w"], 1480)
            for mauvais in ("", "[]", json.dumps({"ts": 1_900_000_000, "w": 5})):
                Path(d, "etat.json").write_text(mauvais)
                s.relever_pac()
            self.assertAlmostEqual(s.detecteur.resume()["pac"]["w"], 1480)
            s.detecteur.cx.close()


if __name__ == "__main__":
    unittest.main()
