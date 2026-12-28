"""Courant total SIMULÉ d'une maison, seconde par seconde (tests et démonstration).

Valeurs inventées : elles ne remplacent pas un essai avec de vrais appareils.
"""
import random

# nom : (courant stable, pic la première seconde), en ampères
APPAREILS = {"Bouilloire": (8.7, 8.8), "Four": (10.6, 10.8), "Micro-ondes": (5.2, 9.0),
             "Radiateur": (4.3, 4.4), "Lave-vaisselle": (8.6, 8.7), "Pompe": (4.4, 13.0)}


class Maison:
    def __init__(self, graine: int = 1, fond: float = 1.5, bruit: float = 0.04):
        self.alea = random.Random(graine)
        self.fond, self.bruit = fond, bruit
        self.en_marche: dict[str, int] = {}      # nom -> secondes depuis le démarrage

    def allumer(self, nom: str) -> None:
        self.en_marche[nom] = 0

    def eteindre(self, nom: str) -> None:
        self.en_marche.pop(nom, None)

    def seconde(self) -> tuple[float, float]:
        """Renvoie (courant de la seconde, plus forte valeur de la seconde)."""
        total = pic = self.fond
        for nom, age in self.en_marche.items():
            stable, depart = APPAREILS[nom]
            total += stable
            pic += depart if age == 0 else stable
            self.en_marche[nom] = age + 1
        g = self.alea.gauss
        return max(0.0, total + g(0, self.bruit)), max(0.0, pic + abs(g(0, self.bruit)))
