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


class TestSiteEtApi(unittest.TestCase):
    def test_heures_separe_hp_hc(self):
        t = int(datetime(2026, 12, 19, 22, 0, tzinfo=PARIS).timestamp())   # 22:00 -> 22:59
        h = Horloge(t)
        s = service(h)
        s.agregateur.traiter("capteur/t/mesures", message(1, (0, 0, 0)))
        for k in range(1, 60):          # 1 Wh par minute et par voie
            h.t = t + k * 60
            s.agregateur.traiter("capteur/t/mesures", message(1, (k, k, k)))
        h.t = t + 3600
        s.vider()
        r = s.api_heures({"jour": ["2026-12-19"], "voie": ["1"]})
        self.assertEqual(len(r["heures"]), 1)
        x = r["heures"][0]
        self.assertEqual(x["heure"], "22:00")
        self.assertAlmostEqual(x["wh_hp"], 29.0)       # minutes 22:01 -> 22:29
        self.assertAlmostEqual(x["wh_hc"], 30.0)       # minutes 22:30 -> 22:59
        self.assertEqual(x["nom"], "V1")

    def test_date_invalide(self):
        s = service(Horloge(T_12H))
        with self.assertRaises(ValueError):
            s.api_heures({"jour": ["2026-13-45"]})
        with self.assertRaises(ValueError):
            s.api_jours({"depuis": ["'; DROP TABLE"]})

    def test_renommer_voie(self):
        h = Horloge(T_12H)
        s = service(h)
        s.agregateur.traiter("capteur/t/mesures", message(1, (0, 0, 0)))
        h.t += 70
        s.vider()
        s.api_renommer({"appareil": "t", "voie": 2, "nom": "Four"})
        noms = {(v["appareil"], v["voie"]): v["nom"] for v in s.api_voies()["voies"]}
        self.assertEqual(noms[("t", 2)], "Four")
        self.assertEqual(noms[("t", 1)], "V1")
        self.assertEqual(s.api_live()["noms"]["t/2"], "Four")
        # le boîtier renvoie son nom : le nom choisi reste prioritaire
        s.agregateur.traiter("capteur/t/mesures", message(1, (1, 1, 1)))
        h.t += 70
        s.vider()
        self.assertEqual(s.api_jours({"depuis": ["2000-01-01"]})["jours"][1]["nom"], "Four")
        s.api_renommer({"appareil": "t", "voie": 2, "nom": ""})     # retour au nom du boîtier
        self.assertEqual({v["voie"]: v["nom"] for v in s.api_voies()["voies"]}[2], "V2")

    def test_serveur_http(self):
        import threading
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer
        s = service(Horloge(T_12H))
        srv = ThreadingHTTPServer(("127.0.0.1", 0), C.fabriquer_handler(s))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            page = urllib.request.urlopen(base + "/").read().decode()
            self.assertIn("<title>Consommation", page)
            self.assertIn("text/javascript", urllib.request.urlopen(base + "/app.js").headers["Content-Type"])
            # appli smartphone : page, manifeste, redirection /app -> /app/
            r = urllib.request.urlopen(base + "/app")
            self.assertTrue(r.url.endswith("/app/"))
            self.assertIn('rel="manifest"', r.read().decode())
            r = urllib.request.urlopen(base + "/app/manifest.webmanifest")
            self.assertIn("manifest+json", r.headers["Content-Type"])
            self.assertEqual(json.loads(r.read())["start_url"], "./")
            self.assertIn("image/png", urllib.request.urlopen(base + "/app/icones/icone-192.png").headers["Content-Type"])
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(base + "/%2e%2e/collecteur.py")
            self.assertEqual(e.exception.code, 404)
            # POST sans JSON refusé, POST JSON accepté
            req = urllib.request.Request(base + "/api/voies", data=b"appareil=t", method="POST")
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req)
            self.assertEqual(e.exception.code, 415)
            req = urllib.request.Request(base + "/api/voies", method="POST",
                                         data=json.dumps({"appareil": "t", "voie": 1, "nom": "PAC"}).encode(),
                                         headers={"Content-Type": "application/json"})
            r = json.loads(urllib.request.urlopen(req).read())
            self.assertEqual(r["voies"][0]["nom"], "PAC")
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
