"""Tests du détecteur d'équipement, sur des mesures simulées."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(RACINE), str(RACINE / "outils")]
import collecteur as C  # noqa: E402
from detecteur import Detecteur  # noqa: E402
from maison_simulee import Maison  # noqa: E402


class Banc:
    """Une maison simulée reliée à un détecteur, avec une horloge manuelle."""

    def __init__(self, base=":memory:", **maison):
        self.t = 1_800_000_000.0
        self.d = Detecteur(base, lambda: self.t)
        self.m = Maison(**maison)
        self.seq = 0
        self.boot = 1

    def tourner(self, secondes):
        for _ in range(secondes):
            self.t += 1
            self.seq += 1
            i, pic = self.m.seconde()
            self.d.traiter("maison", json.dumps(
                {"boot": self.boot, "seq": self.seq, "i": round(i, 3), "max": round(pic, 3)}).encode())

    def usage(self, nom, duree=30):
        self.m.allumer(nom)
        self.tourner(duree)
        self.m.eteindre(nom)
        self.tourner(10)

    def etalonner(self, nom):
        self.d.agir_etalonnage({"action": "demarrer", "capteur": "maison", "nom": nom})
        for _ in range(3):
            self.usage(nom)
        return self.d.agir_etalonnage({"action": "enregistrer"})

    def etats(self):
        return {e["nom"]: e["etat"] for e in self.d.resume()["equipements"]}

    def id(self, nom):
        return next(i for i, e in self.d.equipements.items() if e["nom"] == nom)

    def derniers(self, n=1):
        return self.d.resume()["evenements"][:n]


class TestDetection(unittest.TestCase):
    def setUp(self):
        self.b = Banc()
        self.b.tourner(10)

    def test_etalonnage_puis_reconnaissance(self):
        for nom in ("Bouilloire", "Four", "Micro-ondes"):
            self.b.etalonner(nom)
        self.assertEqual(self.b.derniers(), [])               # rien d'attribué pendant l'étalonnage
        self.assertAlmostEqual(self.b.d.equipements[self.b.id("Four")]["saut_on"], 10.6, delta=0.15)
        self.b.m.allumer("Four"); self.b.tourner(20)
        self.b.m.allumer("Bouilloire"); self.b.tourner(20)
        self.assertEqual(self.b.etats(), {"Four": "marche", "Bouilloire": "marche", "Micro-ondes": "arret"})
        self.b.m.eteindre("Four"); self.b.tourner(10)
        self.assertEqual(self.b.etats(), {"Four": "arret", "Bouilloire": "marche", "Micro-ondes": "arret"})
        self.assertTrue(all(e["statut"] == "reconnu" for e in self.b.derniers(3)))

    def test_appareils_semblables_signales_et_incertains(self):
        self.b.etalonner("Bouilloire")
        r = self.b.etalonner("Lave-vaisselle")
        self.assertIn("Bouilloire", next(e for e in r["equipements"] if e["nom"] == "Lave-vaisselle")["semblables"])
        self.b.m.allumer("Bouilloire"); self.b.tourner(10)
        self.assertEqual(self.b.derniers()[0]["statut"], "incertain")
        self.assertEqual(set(self.b.etats().values()), {"incertain"})
        # correction : la bouilloire marche, le lave-vaisselle redevient inconnu
        ev = self.b.derniers()[0]["id"]
        self.b.d.corriger({"id": ev, "equipement": self.b.id("Bouilloire")})
        self.assertEqual(self.b.etats()["Bouilloire"], "marche")
        self.assertEqual(self.b.derniers()[0]["statut"], "corrige")

    def test_le_pic_departage(self):
        self.b.etalonner("Radiateur"); self.b.etalonner("Pompe")
        self.b.m.allumer("Pompe"); self.b.tourner(10)
        self.assertEqual(self.b.etats(), {"Pompe": "marche", "Radiateur": "arret"})

    def test_derive_lente_ignoree(self):
        for _ in range(100):                                    # 5 A en 100 s, comme une PAC qui module
            self.b.m.fond += 0.05
            self.b.tourner(1)
        self.assertEqual(self.b.derniers(), [])

    def test_appareil_inconnu(self):
        self.b.etalonner("Four")
        self.b.usage("Radiateur")
        self.assertEqual([e["statut"] for e in self.b.derniers(2)], ["inconnu", "inconnu"])
        self.assertEqual(self.b.etats(), {"Four": "arret"})

    def test_essai_refuse_si_un_autre_appareil_change(self):
        self.b.d.agir_etalonnage({"action": "demarrer", "capteur": "maison", "nom": "Four"})
        self.b.m.allumer("Four"); self.b.tourner(10)
        self.b.m.fond += 2.0
        self.b.m.eteindre("Four")
        self.b.tourner(10)
        self.assertEqual(self.b.d.resume()["etalonnage"]["essais"], [])   # retour 2 A trop haut
        self.assertIn("refusé", self.b.d.resume()["etalonnage"]["message"])

    def test_coupure_rend_incertain_puis_arret_si_courant_faible(self):
        self.b.etalonner("Four")
        self.b.m.allumer("Four"); self.b.tourner(10)
        self.b.t += 90
        self.b.tourner(1)
        self.assertEqual(self.b.etats()["Four"], "incertain")
        self.b.t += 90
        self.b.m.eteindre("Four")
        self.b.tourner(5)
        self.assertEqual(self.b.etats()["Four"], "arret")

    def test_reserve_renvoyee_apres_une_coupure(self):
        """20 s sans liaison : les mesures arrivent en retard, avec leur âge, et rien n'est perdu."""
        self.b.etalonner("Four")
        envois, vrai = [], self.b.d.traiter
        self.b.d.traiter = lambda capteur, charge: envois.append((self.b.t, json.loads(charge)))
        self.b.m.allumer("Four"); self.b.tourner(10)
        self.b.m.eteindre("Four"); self.b.tourner(10)
        self.b.d.traiter = vrai
        nb = self.b.d.cx.execute("SELECT count(*) FROM evenements").fetchone()[0]
        for ts, msg in envois[:3] + envois:                     # les premières sont renvoyées deux fois
            vrai("maison", json.dumps({**msg, "age": self.b.t - ts, "rssi": -80, "coupures": 1}).encode())
        sauts = self.b.derniers(5)
        self.assertEqual(self.b.d.cx.execute("SELECT count(*) FROM evenements").fetchone()[0], nb + 2)
        self.assertEqual([s["statut"] for s in sauts[:2]], ["reconnu", "reconnu"])
        self.assertAlmostEqual(sauts[0]["ts"] - sauts[1]["ts"], 10, delta=1)
        self.assertEqual(self.b.d.resume()["capteurs"][0]["liaison"]["coupures"], 1)

    def test_appareil_a_cycles_en_pause(self):
        self.b.etalonner("Four")
        self.b.d.agir_equipement({"action": "cycle", "id": self.b.id("Four"), "minutes": 5})
        self.b.usage("Four")
        self.assertEqual(self.b.etats()["Four"], "pause")
        self.b.tourner(300)
        self.assertEqual(self.b.etats()["Four"], "arret")

    def test_entrees_invalides(self):
        for charge in (b"x", b"[]", b'{"i":-1}', b'{"i":NaN}'):
            self.b.d.traiter("maison", charge)
        self.assertEqual(self.b.d.nb_rejets, 4)
        for corps in ({"action": "demarrer", "capteur": "absent", "nom": "A"},
                      {"action": "demarrer", "capteur": "maison", "nom": " "},
                      {"action": "enregistrer"}):
            with self.assertRaises(ValueError):
                self.b.d.agir_etalonnage(corps)

    def test_journee_melangee(self):
        """120 usages au hasard, qui se chevauchent : au moins 8 marches sur 10 bien nommées."""
        noms = ["Bouilloire", "Four", "Micro-ondes", "Pompe"]
        for nom in noms:
            self.b.etalonner(nom)
        alea, bons, total = self.b.m.alea, 0, 0
        for _ in range(240):
            nom = alea.choice(noms)
            if nom in self.b.m.en_marche:
                self.b.m.eteindre(nom); attendu = "arret"
            else:
                self.b.m.allumer(nom); attendu = "marche"
            self.b.tourner(alea.randint(5, 40))
            total += 1
            bons += self.b.etats()[nom] == attendu
        print(f"\n[journée simulée] {bons}/{total} marches bien nommées")
        self.assertGreaterEqual(bons / total, 0.8, f"{bons}/{total}")


class TestDemarragesEnDoute(unittest.TestCase):
    """Bouilloire, four et lave-linge : presque le même démarrage, un arrêt un peu différent."""
    SIGNATURES = {"Bouilloire": (9.6, 9.65), "Four": (9.5, 9.1), "Lave-linge": (8.9, 8.7)}

    def setUp(self):
        self.t = 1_800_000_000.0
        self.d = Detecteur(":memory:", lambda: self.t)
        self.addCleanup(self.d.cx.close)
        with self.d.cx:
            for nom, (on, off) in self.SIGNATURES.items():
                self.d.cx.execute("INSERT INTO equipements (capteur, nom, saut_on, saut_off, pic, ecart) "
                                  "VALUES ('maison', ?, ?, ?, ?, 0.05)", (nom, on, off, on))
        self.d._charger()
        self.ids = {e["nom"]: i for i, e in self.d.equipements.items()}
        self.seq = 0
        self.niveau(2.0)                                        # trop faible : tous arrêtés

    def niveau(self, i, secondes=10):
        for _ in range(secondes):
            self.t += 1
            self.seq += 1
            self.d.traiter("maison", json.dumps({"boot": 1, "seq": self.seq, "i": i, "max": i}).encode())

    def glisser(self, de, a):                                   # le four baisse un peu en chauffant
        for n in range(1, 41):
            self.niveau(de + (a - de) * n / 40, 3)

    def etats(self):
        return {e["nom"]: e["etat"] for e in self.d.resume()["equipements"]}

    def test_l_arret_dit_lequel_c_etait(self):
        self.niveau(11.55)
        self.assertEqual(self.etats()["Four"], "incertain")
        self.assertIn(self.ids["Four"], self.d.resume()["doutes"][0]["candidats"])
        self.glisser(11.55, 11.1)
        self.niveau(2.0)
        self.assertEqual(self.etats(), dict.fromkeys(self.SIGNATURES, "arret"))
        r = self.d.resume()
        self.assertEqual([(e["equipement"], e["statut"]) for e in r["evenements"]],
                         [(self.ids["Four"], "reconnu")] * 2)    # le démarrage est corrigé après coup
        self.assertEqual(r["doutes"], [])

    def test_arret_douteux_tout_est_quand_meme_arrete(self):
        self.niveau(11.55)
        self.niveau(2.0 + 0.17)                                 # -9,38 : bouilloire ou four
        self.assertEqual(self.d.resume()["evenements"][0]["statut"], "incertain")
        self.assertEqual(self.d.resume()["doutes"], [])
        self.assertEqual(self.etats(), dict.fromkeys(self.SIGNATURES, "arret"))

    def test_deux_en_meme_temps(self):
        self.niveau(11.55)                                      # bouilloire ou four
        self.niveau(21.05)                                      # l'autre
        self.assertEqual(len(self.d.resume()["doutes"]), 2)
        self.niveau(21.05 - 9.75)                               # la bouilloire s'arrête
        etats = self.etats()
        self.assertEqual(etats["Bouilloire"], "arret")
        self.assertNotEqual(etats["Four"], "arret")

    def test_l_utilisateur_tranche(self):
        self.niveau(11.55)
        ev = self.d.resume()["evenements"][0]["id"]
        self.d.corriger({"id": ev, "equipement": self.ids["Four"]})
        self.assertEqual(self.etats(), {"Bouilloire": "arret", "Four": "marche", "Lave-linge": "arret"})
        self.assertEqual(self.d.resume()["doutes"], [])

    def test_etat_force_et_suppression(self):
        self.niveau(11.55)
        self.d.agir_equipement({"action": "supprimer", "id": self.ids["Lave-linge"]})
        self.d.agir_equipement({"action": "etat", "id": self.ids["Bouilloire"], "etat": "arret"})
        self.assertEqual(self.etats(), {"Bouilloire": "arret", "Four": "marche"})   # il ne reste que lui

    def test_essais_trop_differents_refuses(self):
        self.d.agir_etalonnage({"action": "demarrer", "capteur": "maison", "nom": "Sèche-linge"})
        for saut in (3.0, 8.0, 10.0):
            self.niveau(2.0 + saut)
            self.niveau(2.0)
        self.assertFalse(self.d.resume()["etalonnage"]["stable"])
        with self.assertRaises(ValueError):
            self.d.agir_etalonnage({"action": "enregistrer"})
        self.assertNotIn("Sèche-linge", self.etats())
        self.d.agir_etalonnage({"action": "demarrer", "capteur": "maison", "nom": "Sèche-linge"})   # on peut refaire

    def test_appareil_a_etapes(self):
        """Sèche-linge : petit moteur, puis chauffage en deux temps. Rien ne doit aller au cuiseur à riz."""
        self.d.agir_etalonnage({"action": "demarrer", "capteur": "maison", "nom": "Sèche-linge"})
        for _ in range(3):
            for i in (2.6, 10.8, 12.9, 2.0):
                self.niveau(i)
        self.d.agir_etalonnage({"action": "enregistrer"})
        ident = max(self.d.equipements)
        self.assertAlmostEqual(self.d.equipements[ident]["saut_on"], 8.2, delta=0.1)
        self.assertAlmostEqual(self.d.equipements[ident]["saut_off"], 10.9, delta=0.1)
        with self.d.cx:
            self.d.cx.execute("INSERT INTO equipements (capteur, nom, saut_on, saut_off, pic, ecart) "
                              "VALUES ('maison', 'Cuiseur à riz', 2.1, 2.0, 2.1, 0.05)")
        self.d._charger()
        self.d.agir_equipement({"action": "etat", "id": max(self.d.equipements), "etat": "arret"})
        for i in (10.2, 12.3):
            self.niveau(i)
        etats = self.etats()
        self.assertEqual((etats["Sèche-linge"], etats["Cuiseur à riz"]), ("marche", "arret"))
        self.niveau(14.4)                                       # le même saut une seconde fois : le cuiseur
        self.assertEqual(self.etats()["Cuiseur à riz"], "marche")
        self.niveau(3.6)                                        # -10,8 : le sèche-linge entier
        self.assertEqual(self.etats()["Sèche-linge"], "arret")

    def test_vieille_signature_trop_large_bornee(self):
        with self.d.cx:                                         # enregistrée avant ce contrôle
            self.d.cx.execute("INSERT INTO equipements (capteur, nom, saut_on, saut_off, pic, ecart) "
                              "VALUES ('maison', 'Sèche-linge', 6.2, 7.3, 7.7, 5.6)")
        self.d._charger()
        self.niveau(2.7)
        self.assertEqual(self.d.resume()["evenements"][0]["statut"], "inconnu")

    def test_coupure_oublie_les_doutes(self):
        self.niveau(11.55)
        self.t += 90
        self.niveau(11.55)
        self.assertEqual(self.d.resume()["doutes"], [])
        self.assertEqual(set(self.etats().values()), {"incertain"})


class TestPompeAChaleur(TestDemarragesEnDoute):
    """Le PowerTag mesure la pompe à chaleur à part, toutes les 5 s et avec du retard.

    Hérite des essais précédents : ils doivent donner le même résultat avec un PowerTag qui ne bouge pas.
    """
    RETARD = 9

    def setUp(self):
        self.pac = [0.0]                                        # courant réel de la pompe, seconde par seconde
        self.muet = False
        super().setUp()

    def niveau(self, i, secondes=10, repos=30):
        """Courant des autres appareils ; le PowerTag continue ensuite un moment."""
        for _ in range(secondes + repos):
            self.t += 1
            self.seq += 1
            self.pac.append(self.pac[-1])
            self.mesure(i)

    def mesure(self, i):
        total = i + self.pac[-1]
        self.d.traiter("maison", json.dumps({"boot": 1, "seq": self.seq, "i": total, "max": total}).encode())
        if self.seq % 5 == 0 and not self.muet:
            self.d.relever_pac("maison", self.t, 226.0 * self.pac[max(0, len(self.pac) - 1 - self.RETARD)])

    def evenements(self):
        return [(round(e["saut"], 1), e["statut"], e["equipement"]) for e in self.d.resume()["evenements"]]

    def test_la_pompe_n_est_pas_un_appareil(self):
        self.pac.append(9.5)                                    # même courant que le four
        self.niveau(2.0)
        self.pac.append(0.0)
        self.niveau(2.0)
        self.assertEqual(self.evenements(), [(-9.5, "pac", None), (9.5, "pac", None)])
        self.assertEqual(self.etats(), dict.fromkeys(self.SIGNATURES, "arret"))
        self.assertEqual(self.d.resume()["nouveaux"], [])

    def test_appareil_pendant_que_la_pompe_tourne(self):
        self.pac.append(6.5)
        self.niveau(2.0)
        self.niveau(11.6)
        self.niveau(1.93)
        self.assertEqual(self.evenements()[:2], [(-9.7, "reconnu", self.ids["Bouilloire"]),
                                                 (9.6, "reconnu", self.ids["Bouilloire"])])

    def test_bouilloire_juste_apres_la_pompe(self):
        for ordre in ("pompe", "bouilloire"):
            with self.subTest(premier=ordre):
                self.niveau(2.0)
                if ordre == "pompe":
                    self.pac.append(5.0)
                    self.niveau(2.0, 5, 0)
                    self.niveau(11.6)
                else:
                    self.niveau(11.6, 5, 0)
                    self.pac.append(5.0)
                    self.niveau(11.6)
                sauts = {e[0]: e[1] for e in self.evenements()[:2]}
                self.assertEqual(sauts[5.0], "pac")
                self.assertIn(9.6, sauts)
                self.pac.append(0.0)
                self.niveau(11.6)
                self.niveau(1.95)
                self.assertEqual(self.etats()["Bouilloire"], "arret")

    def test_ensemble_a_la_meme_seconde(self):
        self.pac.append(5.0)
        self.niveau(11.6)                                       # +14,6 A d'un coup, dont 5 A de pompe
        self.assertEqual(self.evenements()[0][0], 9.6)
        self.assertNotEqual(self.etats()["Bouilloire"], "arret")

    def test_la_pompe_s_arrete_quand_un_appareil_demarre(self):
        """Vu en vrai le 01/01/2027 : +4,3 A et -5,3 A à deux secondes d'écart, soit -1 A en tout."""
        for autre, pompe in ((9.6, 5.3), (9.6, 12.0)):          # le total monte, puis le total baisse
            with self.subTest(pompe=pompe):
                self.pac.append(pompe)
                self.niveau(2.0)
                self.pac.append(0.0)
                self.niveau(2.0 + autre)
                self.assertEqual(self.evenements()[0][0], autre)
                self.assertNotEqual(self.etats()["Bouilloire"], "arret")
                self.niveau(1.95)
                self.assertEqual(self.etats()["Bouilloire"], "arret")

    def test_montee_progressive_de_la_pompe(self):
        for n in range(1, 36):                                  # 4,5 A en 35 s
            self.pac[-1] = 4.5 * n / 35
            self.niveau(2.0, 1, 0)
        self.niveau(2.0)
        self.assertEqual([e for e in self.evenements() if e[2] or e[0] < 0], [])
        self.assertEqual(self.etats(), dict.fromkeys(self.SIGNATURES, "arret"))

    def test_arret_manque_vu_sous_la_pompe(self):
        self.pac.append(8.0)
        self.niveau(2.0)
        self.niveau(11.55)
        self.d.agir_equipement({"action": "etat", "id": self.ids["Four"], "etat": "marche"})
        for n in range(200):                                    # baisse trop lente pour faire une marche
            self.niveau(11.55 - 9.55 * n / 199, 2, 0)
        self.niveau(2.0)
        self.assertEqual(self.etats()["Four"], "arret")         # 10 A au total, mais 2 A sans la pompe

    def test_etalonnage_sans_la_pompe(self):
        self.d.agir_etalonnage({"action": "demarrer", "capteur": "maison", "nom": "Radiateur"})
        for _ in range(3):
            self.niveau(6.0)
            self.pac.append(4.0 - self.pac[-1])                 # la pompe change au milieu de chaque essai
            self.niveau(6.0)
            self.niveau(2.0)
        r = self.d.agir_etalonnage({"action": "enregistrer"})
        g = next(e for e in r["equipements"] if e["nom"] == "Radiateur")
        self.assertAlmostEqual(g["saut_on"], 4.0, delta=0.1)
        self.assertAlmostEqual(g["saut_off"], 4.0, delta=0.1)

    def test_powertag_muet(self):
        self.pac.append(5.0)
        self.niveau(2.0)
        self.muet = True
        self.niveau(2.0, 70)
        self.assertIsNone(self.d.resume()["pac"])
        self.niveau(11.6, 5, 0)                                 # détecté tout de suite, comme sans PowerTag
        self.assertEqual(self.evenements()[0][:2], (9.6, "incertain"))

    def test_total_reel_garde(self):
        self.pac.append(5.0)
        self.niveau(2.0)
        self.assertAlmostEqual(self.d.courant("maison")["i"], 7.0)
        self.assertAlmostEqual(self.d.resume()["pac"]["w"], 1130)


class TestNouveauxAppareils(unittest.TestCase):
    def setUp(self):
        self.b = Banc()
        self.b.tourner(10)

    def nouveaux(self):
        return self.b.d.resume()["nouveaux"]

    def test_regroupe_puis_nomme_et_reconnait(self):
        for _ in range(3):
            self.b.usage("Four"); self.b.usage("Micro-ondes")
        self.assertEqual(sorted((round(g["saut_on"]), g["vus"], g["marche"]) for g in self.nouveaux()),
                         [(5, 3, False), (11, 3, False)])
        four = max(self.nouveaux(), key=lambda g: g["saut_on"])
        self.b.d.agir_nouveau({"action": "nommer", "id": four["id"], "nom": "Four"})
        self.assertEqual([round(g["saut_on"]) for g in self.nouveaux()], [5])
        self.assertEqual(self.b.etats(), {"Four": "arret"})
        self.b.m.allumer("Four"); self.b.tourner(10)
        self.assertEqual((self.b.etats(), self.b.derniers()[0]["statut"]), ({"Four": "marche"}, "reconnu"))

    def test_nommer_des_le_premier_demarrage(self):
        self.b.m.allumer("Bouilloire"); self.b.tourner(10)
        g, = self.nouveaux()
        self.assertTrue(g["marche"])
        self.b.d.agir_nouveau({"action": "nommer", "id": g["id"], "nom": "Bouilloire"})
        self.assertEqual(self.b.etats(), {"Bouilloire": "marche"})
        self.b.m.eteindre("Bouilloire"); self.b.tourner(10)
        self.assertEqual(self.b.etats(), {"Bouilloire": "arret"})

    def test_le_pic_separe_deux_groupes(self):
        for _ in range(2):
            self.b.usage("Radiateur"); self.b.usage("Pompe")
        self.assertEqual([g["vus"] for g in self.nouveaux()], [2, 2])

    def test_ignorer_reste_ignore(self):
        self.b.usage("Four")
        self.b.d.agir_nouveau({"action": "ignorer", "id": self.nouveaux()[0]["id"]})
        self.b.usage("Four")
        self.assertEqual(self.nouveaux(), [])

    def test_vu_une_seule_fois_disparait_apres_une_heure(self):
        self.b.usage("Four")
        self.assertEqual(len(self.nouveaux()), 1)
        self.b.t += 3700
        self.assertEqual(self.nouveaux(), [])

    def test_rattacher(self):
        self.b.etalonner("Bouilloire")                           # 8,7 A
        self.b.usage("Four")                                     # 10,6 A : proche, mais pas reconnu
        g, = self.nouveaux()
        self.assertEqual(g["proches"], [self.b.id("Bouilloire")])
        self.b.d.agir_nouveau({"action": "rattacher", "id": g["id"], "equipement": self.b.id("Bouilloire")})
        for nom in ("Four", "Bouilloire"):
            self.b.m.allumer(nom); self.b.tourner(10)
            self.assertEqual(self.b.etats(), {"Bouilloire": "marche"})
            self.b.m.eteindre(nom); self.b.tourner(10)
            self.assertEqual(self.b.etats(), {"Bouilloire": "arret"})
        self.b.usage("Radiateur")                                # 4,3 A : trop différent
        with self.assertRaises(ValueError):
            self.b.d.agir_nouveau({"action": "rattacher", "id": self.nouveaux()[0]["id"],
                                   "equipement": self.b.id("Bouilloire")})

    def test_en_marche_impossible_au_dela_du_courant_total(self):
        """Arrêts manqués (mesurés chez Vincent le 28/12/2026) : 2,5 A au total, 9,7 A « en marche »."""
        for nom in ("Four", "Radiateur"):
            self.b.m.allumer(nom); self.b.tourner(10)
        for _ in range(400):                                     # les arrêts passent pour une dérive
            for nom in ("Four", "Radiateur"):
                self.b.m.eteindre(nom)
            self.b.m.fond = max(2.5, self.b.m.fond + (14.9 if self.b.m.fond == 1.5 else -0.05))
            self.b.tourner(1)
        self.assertEqual([g["marche"] for g in self.nouveaux()], [False, False])

    def test_petits_sauts_replies(self):
        for _ in range(3):
            self.b.usage("Four")
            self.b.m.fond += 0.6; self.b.tourner(30); self.b.m.fond -= 0.6; self.b.tourner(10)
        self.b.tourner(700)
        self.assertEqual([(round(g["saut_on"]), g["principal"]) for g in self.nouveaux()], [(11, True), (1, False)])

    def test_nomme_apres_une_coupure_reste_incertain(self):
        self.b.m.allumer("Four"); self.b.tourner(10)
        self.b.t += 60; self.b.tourner(5)
        g, = self.nouveaux()
        self.assertFalse(g["marche"])
        self.b.d.agir_nouveau({"action": "nommer", "id": g["id"], "nom": "Four"})
        self.assertEqual(self.b.etats(), {"Four": "incertain"})
        self.b.d.agir_equipement({"action": "etat", "id": self.b.id("Four"), "etat": "marche"})
        self.assertEqual(self.b.etats(), {"Four": "marche"})

    def test_entrees_invalides(self):
        self.b.usage("Four")
        ident = self.nouveaux()[0]["id"]
        for corps in ({"action": "nommer", "id": 999, "nom": "A"}, {"action": "nommer", "id": ident, "nom": " "},
                      {"action": "rattacher", "id": ident, "equipement": 999}, {"action": "x", "id": ident}):
            with self.assertRaises(ValueError):
                self.b.d.agir_nouveau(corps)
        self.assertEqual(len(self.nouveaux()), 1)


class TestCourantTotal(unittest.TestCase):
    def test_base_et_dernier_courant(self):
        with tempfile.TemporaryDirectory() as dossier:
            b = Banc(f"{dossier}/m.sqlite", bruit=0.0, fond=2.0)
            self.assertFalse(b.d.courant(None)["ok"])
            b.t = 1_800_000_000 // 60 * 60 - 1.0
            b.tourner(90)
            c = b.d.courant(None)
            self.assertEqual((c["ok"], c["i"], c["w"], c["capteur"]), (True, 2.0, 452, "maison"))
            b.d.vider()
            self.assertEqual(b.d.cx.execute("SELECT count(*) FROM courant_minute").fetchone()[0], 1)
            lignes = b.d.courant_minutes(None, 0, 2**40)["minutes"]
            self.assertEqual([x["n"] for x in lignes], [60, 30])    # écrite + encore en mémoire
            b.d.vider(tout=True)
            b.tourner(5)
            b.d.vider(tout=True)                                     # même minute : fusion
            self.assertEqual([x["n"] for x in b.d.courant_minutes("maison", 0, 2**40)["minutes"]], [60, 35])
            b.t += 60
            self.assertFalse(b.d.courant(None)["ok"])

    def test_deux_pinces_jamais_melangees(self):
        b = Banc(fond=2.0, bruit=0.0)
        for k in range(120):
            b.tourner(1)
            b.d.traiter("ancienne", json.dumps({"boot": 9, "seq": k, "i": 20.0, "max": 20.0}).encode())
        self.assertEqual(b.d.courant("maison")["i"], 2.0)
        self.assertEqual(b.d.courant("ancienne")["i"], 20.0)
        self.assertFalse(b.d.courant(None)["ok"])                # sans nom, on ne devine pas
        self.assertFalse(b.d.courant("absente")["ok"])
        moyennes = {(m["capteur"], m["i_moy"]) for m in b.d.courant_minutes(None, 0, 2**40)["minutes"]}
        self.assertEqual(moyennes, {("maison", 2.0), ("ancienne", 20.0)})
        self.assertEqual(b.derniers(), [])                       # pas de faux saut entre les deux

    def test_equipements_gardes_apres_redemarrage(self):
        with tempfile.TemporaryDirectory() as dossier:
            b = Banc(f"{dossier}/m.sqlite")
            b.tourner(10); b.etalonner("Four")
            d2 = Detecteur(f"{dossier}/m.sqlite", lambda: b.t)
            self.assertEqual([e["etat"] for e in d2.resume()["equipements"]], ["incertain"])


class TestAiguillage(unittest.TestCase):
    def test_le_sujet_rapide_ne_cree_pas_de_boitier(self):
        cfg = C.charger_config(None)
        cfg["stockage"]["base"] = ":memory:"
        s = C.Service(cfg)
        s.recevoir("capteur/maison/rapide", b'{"boot":1,"seq":1,"i":3.2,"max":3.4}')
        self.assertEqual(s.api_live()["appareils"], {})
        self.assertEqual(s.api_courant({})["i"], 3.2)


if __name__ == "__main__":
    unittest.main()
