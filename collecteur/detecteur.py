"""Détecteur d'équipement : reconnaît les appareils à leur saut de courant.

Une pince posée sur l'arrivée générale envoie le courant total chaque seconde
(sujet MQTT capteur/<id>/rapide). Quand un appareil démarre ou s'arrête, ce courant
monte ou descend d'une marche. Ce module repère les marches, les compare aux
signatures enregistrées pendant l'étalonnage et tient l'état de chaque appareil.

Les mesures à la seconde restent en mémoire vive. La base reçoit les équipements, les
événements et le courant total à la minute (écrit par lots, pour ménager la carte SD).
Aucune dépendance.

Limite connue : sans mesure de tension, les courants de deux appareils de nature
différente (résistance, moteur) ne s'additionnent pas exactement. Les tolérances
ci-dessous sont des points de départ, à régler sur des mesures réelles.
"""
from __future__ import annotations

import json
import logging
import math
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

log = logging.getLogger("detecteur")

SEUIL_SAUT_A = 0.4          # plus petite marche prise en compte (environ 90 W)
TOLERANCE = 0.10            # écart relatif accepté avec la signature
TOLERANCE_MIN_A = 0.25      # et jamais moins que cette valeur
TOLERANCE_MAX = 0.20        # ni plus que cet écart relatif, même si les essais étaient irréguliers
ETAGE_MIN = 0.15            # arrêt plus grand que le démarrage de cette part : appareil à étapes
ECART_ESSAIS_MAX = 0.15     # au-delà, les essais d'étalonnage ne décrivent pas un seul démarrage
AMBIGU = 0.35               # deux candidats plus proches que cela : « incertain »
FENETRE = 3                 # nombre de mesures pour juger que le courant est stable
COUPURE_S = 60              # sans mesure pendant ce temps, on repart de zéro
AGE_MAX_S = 300             # mesure gardée en réserve par le capteur : retard accepté
INSTABLE_MAX_S = 60         # au-delà, on accepte le niveau du moment
ESSAIS = 3                  # essais demandés pendant l'étalonnage
SILENCE_S = 10              # sans mesure depuis ce temps, le courant affiché n'est plus valable
TENSION_NOMINALE = 226.0    # pas de tension mesurée : watts estimés (valeur de l'ancien programme)
HISTORIQUE_S = 3600         # mesures gardées en mémoire pour la courbe
NOUVEAUX_JOURS = 30         # sauts inconnus examinés pour proposer de nouveaux appareils
NOUVEAUX_MAX = 500          # et jamais plus que ce nombre d'événements
NOUVEAU_RECENT_S = 600      # un appareil inconnu vu depuis moins longtemps est mis en avant
PETIT_A = 1.0               # en dessous, un saut inconnu est rarement un appareil à nommer
RATTACHER_MAX = 0.30        # écart relatif maximal pour rattacher un groupe à un appareil connu

# Pompe à chaleur mesurée à part (PowerTag de la box Wiser, voir pompe_a_chaleur.py)
PAC_PERIME_S = 60           # sans relevé depuis ce temps, on fait comme s'il n'y avait pas de PowerTag
PAC_RETARD_S = 12           # retard du PowerTag : 5 à 12 s, mesuré le 01/01/2027
PAC_ATTENTE_S = 25          # une marche n'attend jamais le relevé plus longtemps que cela
PAC_PART = 0.25             # écart relatif accepté entre la marche vue par la pince et par le PowerTag

MARCHE, ARRET, INCERTAIN = "marche", "arret", "incertain"

SCHEMA = """
CREATE TABLE IF NOT EXISTS equipements (
    id        INTEGER PRIMARY KEY,
    capteur   TEXT NOT NULL,
    nom       TEXT NOT NULL,
    saut_on   REAL NOT NULL,             -- marche au démarrage (A)
    saut_off  REAL NOT NULL,             -- marche à l'arrêt (A, valeur positive)
    pic       REAL NOT NULL,             -- pic au démarrage, au-dessus du niveau d'avant (A)
    ecart     REAL NOT NULL,             -- plus grand écart entre les essais (A)
    cycle_min INTEGER NOT NULL DEFAULT 0 -- pause normale d'un appareil à cycles (minutes)
);
CREATE TABLE IF NOT EXISTS evenements (
    id         INTEGER PRIMARY KEY,
    ts         INTEGER NOT NULL,
    capteur    TEXT NOT NULL,
    saut       REAL NOT NULL,            -- positif : démarrage, négatif : arrêt
    pic        REAL NOT NULL,
    equipement INTEGER,                  -- vide si inconnu ou incertain
    statut     TEXT NOT NULL,            -- reconnu | incertain | inconnu | corrige | ignore | pac
    candidats  TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS evenements_ts ON evenements (ts);
CREATE TABLE IF NOT EXISTS courant_minute (  -- courant total mesuré par la pince
    capteur TEXT NOT NULL,
    ts      INTEGER NOT NULL,                -- début de la minute, secondes Unix (UTC)
    i_moy   REAL NOT NULL,
    i_max   REAL NOT NULL,                   -- plus forte mesure à la seconde
    n       INTEGER NOT NULL,                -- nombre de mesures
    PRIMARY KEY (capteur, ts)
) WITHOUT ROWID;
"""


@dataclass
class Saut:
    ts: float
    delta: float
    avant: float
    apres: float
    pic: float
    fin: float = 0.0        # moment où le nouveau niveau est établi


@dataclass
class Doute:
    """Démarrage que plusieurs appareils expliquent : l'arrêt dira souvent lequel c'était."""
    evenement: int
    capteur: str
    ts: float
    delta: float
    avant: dict[int, tuple[str, float]]         # candidats, et leur état avant ce démarrage


class Suivi:
    """Suit le courant d'un capteur et signale chaque marche nette."""

    def __init__(self):
        self.points: deque = deque(maxlen=HISTORIQUE_S)     # (ts, courant)
        self.fenetre: deque = deque(maxlen=FENETRE)
        self.niveau: float | None = None                    # dernier niveau stable
        self.stable = False
        self.debut: float | None = None                     # début de la marche en cours
        self.pic = 0.0
        self.dernier_ts = 0.0
        self.boot, self.seq = None, -1
        self.ecretage_ts = 0.0
        self.liaison: dict = {}                             # Wi-Fi et coupures, d'après le capteur
        self.continu_depuis = 0.0                           # début des mesures sans coupure

    def repartir(self) -> None:
        self.fenetre.clear()
        self.niveau = self.debut = None
        self.stable = False

    def ajouter(self, ts: float, i: float, pic: float) -> Saut | None:
        self.points.append((ts, i))
        self.dernier_ts = ts
        self.fenetre.append(i)
        moyenne = sum(self.fenetre) / len(self.fenetre)
        etendue = max(self.fenetre) - min(self.fenetre)
        self.stable = len(self.fenetre) == FENETRE and etendue <= max(0.25, 0.015 * moyenne)
        if self.niveau is None:
            if self.stable:
                self.niveau = moyenne
            return None

        if self.debut is None and abs(i - self.niveau) >= SEUIL_SAUT_A / 2:
            self.debut, self.pic = ts, pic
        elif self.debut is not None:
            self.pic = max(self.pic, pic)

        if not self.stable:
            if self.debut is not None and ts - self.debut > INSTABLE_MAX_S:
                self.niveau, self.debut = moyenne, None     # variation continue, pas une marche
            return None

        ecart = moyenne - self.niveau
        if abs(ecart) >= SEUIL_SAUT_A:
            saut = Saut(self.debut if self.debut is not None else ts, ecart, self.niveau, moyenne,
                        max(0.0, self.pic - self.niveau), ts)
            self.niveau, self.debut = moyenne, None
            return saut
        # petite dérive (pompe à chaleur qui module, réseau) : on suit sans rien signaler
        self.niveau += 0.5 * ecart
        self.debut = None
        return None


class Etalonnage:
    """Enregistrement guidé d'un appareil : ESSAIS démarrages et arrêts."""

    def __init__(self, capteur: str, nom: str, equipement: int | None):
        self.capteur, self.nom, self.equipement = capteur, nom, equipement
        self.essais: list[dict] = []
        self.en_cours: Saut | None = None
        self.montee: Saut | None = None             # plus grande montée de l'essai en cours
        self.baisse = 0.0                           # et plus grande baisse (A)
        self.message = ""

    @property
    def fini(self) -> bool:
        return len(self.essais) >= ESSAIS

    def saut(self, s: Saut) -> None:
        if self.fini:
            return
        if self.en_cours is None:
            if s.delta > 0:
                self.en_cours, self.message = s, ""
                self.montee, self.baisse = s, 0.0
            else:
                self.message = "Un autre appareil vient de s'arrêter. Attends que ce soit calme."
            return
        depart = self.en_cours
        # un appareil peut démarrer ou s'arrêter par étapes (moteur, puis chauffage) :
        # la plus grande marche, dans chaque sens, est la plus facile à reconnaître
        if s.delta > self.montee.delta:
            self.montee = s
        self.baisse = max(self.baisse, -s.delta)
        if s.apres > depart.avant + max(TOLERANCE_MIN_A, 0.3 * depart.delta):
            return                                  # étape intermédiaire, l'appareil tourne encore
        self.en_cours = None
        on, off = self.montee.delta, self.baisse
        retour = abs(s.apres - depart.avant)
        if retour > max(TOLERANCE_MIN_A * 2, 0.15 * on):
            self.message = "Essai refusé : un autre appareil a changé en même temps. Recommence."
            return
        self.message = ""
        self.essais.append({"on": on, "off": off, "pic": self.montee.pic})

    def signature(self) -> dict:
        def moyenne(cle):
            return sum(e[cle] for e in self.essais) / len(self.essais)
        on, off = moyenne("on"), moyenne("off")
        ecart = max(max(abs(e["on"] - on), abs(e["off"] - off)) for e in self.essais)
        return {"saut_on": on, "saut_off": off, "pic": moyenne("pic"), "ecart": ecart}

    def etape(self, suivi: Suivi | None) -> str:
        if self.fini:
            return "fini"
        if self.en_cours is not None:
            return "arreter"
        if suivi is None or suivi.niveau is None or not suivi.stable:
            return "attendre"
        return "demarrer"


def tolerance(reference: float, ecart: float) -> float:
    return max(TOLERANCE_MIN_A, TOLERANCE * reference, min(2 * ecart, TOLERANCE_MAX * reference))


def essais_reguliers(signature: dict) -> bool:
    return signature["ecart"] <= max(TOLERANCE_MIN_A, ECART_ESSAIS_MAX * signature["saut_on"])


def etage(e: dict) -> float:
    """Courant ajouté après le démarrage par un appareil à étapes (sèche-linge), sinon 0."""
    ajout = e["saut_off"] - e["saut_on"]
    return ajout if ajout > max(2 * TOLERANCE_MIN_A, ETAGE_MIN * e["saut_on"]) else 0.0


class Groupe:
    """Démarrages et arrêts inconnus qui se ressemblent : sans doute un même appareil."""

    def __init__(self, ev: dict):
        self.capteur = ev["capteur"]
        self.departs, self.arrets = [ev], []
        self.dernier = ev
        self.ignore = ev["statut"] == "ignore"

    @staticmethod
    def _moyenne(valeurs: list[float]) -> float:
        return sum(valeurs) / len(valeurs)

    @property
    def saut_on(self) -> float:
        return self._moyenne([e["saut"] for e in self.departs])

    @property
    def pic(self) -> float:
        return self._moyenne([e["pic"] for e in self.departs])

    @property
    def tourne(self) -> bool:
        return self.dernier["saut"] > 0

    def ecart_avec(self, ev: dict) -> float | None:
        """Distance entre l'événement et ce groupe, ou None s'ils ne se ressemblent pas."""
        if ev["capteur"] != self.capteur:
            return None
        ecart = abs(abs(ev["saut"]) - self.saut_on)
        if ecart > tolerance(self.saut_on, 0.0):
            return None
        if ev["saut"] > 0 and abs(ev["pic"] - self.pic) > max(1.0, 0.2 * self.pic):
            return None                             # même marche mais démarrage différent (moteur)
        return ecart

    def ajouter(self, ev: dict) -> None:
        (self.departs if ev["saut"] > 0 else self.arrets).append(ev)
        self.dernier = ev
        self.ignore = self.ignore or ev["statut"] == "ignore"

    def evenements(self) -> list[int]:
        return [e["id"] for e in self.departs + self.arrets]

    def signature(self) -> dict:
        on = self.saut_on
        off = self._moyenne([-e["saut"] for e in self.arrets]) if self.arrets else on
        # écart moyen et non maximal : un seul démarrage mal mesuré ne doit pas élargir la signature
        ecart = self._moyenne([abs(e["saut"] - on) for e in self.departs]
                              + [abs(-e["saut"] - off) for e in self.arrets])
        return {"saut_on": on, "saut_off": off, "pic": self.pic, "ecart": ecart}


def grouper(evenements: list[dict]) -> list[Groupe]:
    """Range des événements inconnus (du plus ancien au plus récent) par ressemblance."""
    groupes: list[Groupe] = []
    for ev in evenements:
        demarre = ev["saut"] > 0
        proches = [(g.tourne == demarre, ecart, n) for n, g in enumerate(groupes)
                   if (ecart := g.ecart_avec(ev)) is not None]
        if proches:                                 # d'abord un groupe dont c'est le tour
            groupes[min(proches)[2]].ajouter(ev)
        elif demarre:                               # un arrêt seul ne suffit pas à décrire un appareil
            groupes.append(Groupe(ev))
    return groupes


class Detecteur:
    def __init__(self, base: str, horloge: Callable[[], float] = time.time):
        self.horloge = horloge
        self.verrou = threading.RLock()
        self.cx = sqlite3.connect(base, check_same_thread=False)
        self.cx.row_factory = sqlite3.Row
        self.cx.execute("PRAGMA journal_mode=WAL")
        self.cx.execute("PRAGMA synchronous=NORMAL")
        self.cx.executescript(SCHEMA)
        self.suivis: dict[str, Suivi] = {}
        self.etalonnage: Etalonnage | None = None
        self.nb_rejets = 0
        self.minutes: dict[tuple[str, int], list] = {}   # (capteur, minute) -> [somme, max, n]
        self.equipements: dict[int, dict] = {}
        # au démarrage on ne sait pas ce qui tourne : « incertain » jusqu'au premier indice
        self.etats: dict[int, tuple[str, float]] = {}
        self.pac: deque = deque(maxlen=HISTORIQUE_S)     # (ts, courant de la pompe à chaleur)
        self.pac_capteur: str | None = None              # pince qui voit aussi la pompe à chaleur
        self.pac_compte: tuple[float, float] = (0.0, 0.0)  # (jusqu'à quand, courant déjà retiré)
        self.attente: list[Saut] = []                    # marches qui attendent le relevé suivant
        self.doutes: list[Doute] = []                    # démarrages pas encore départagés
        self.departs: dict[int, float] = {}              # marche mesurée au démarrage en cours (A)
        self._groupes: list[Groupe] | None = None        # calculés à la demande
        self._charger()

    def _charger(self) -> None:
        self.equipements = {r["id"]: dict(r) for r in self.cx.execute("SELECT * FROM equipements")}
        for ident in self.equipements:
            self.etats.setdefault(ident, (INCERTAIN, self.horloge()))
        self.etats = {i: e for i, e in self.etats.items() if i in self.equipements}
        self.departs = {i: x for i, x in self.departs.items() if i in self.equipements}
        for ident in {i for d in self.doutes for i in d.avant} - set(self.equipements):
            self._ecarter(ident)

    # -- réception ---------------------------------------------------------
    def traiter(self, capteur: str, charge: bytes) -> None:
        try:
            msg = json.loads(charge)
            i = float(msg["i"])
            pic = float(msg.get("max", i))
            boot, seq = msg.get("boot"), int(msg.get("seq", -1))
            age = float(msg.get("age", 0))                  # secondes passées dans la réserve
            if not 0 <= age <= AGE_MAX_S:
                raise ValueError("âge hors limites")
            if not (0 <= i < 1000 and 0 <= pic < 1000):
                raise ValueError("courant hors limites")
        except (ValueError, KeyError, TypeError, AttributeError):
            with self.verrou:
                self.nb_rejets += 1
            return
        ts = self.horloge() - age
        with self.verrou:
            suivi = self.suivis.setdefault(capteur, Suivi())
            if boot == suivi.boot and 0 <= seq <= suivi.seq:
                return                                          # déjà reçu (renvoi après une coupure)
            ts = max(ts, suivi.dernier_ts)                      # l'ordre des mesures est gardé
            if "rssi" in msg:
                suivi.liaison = {c: msg.get(c) for c in ("fw", "rssi", "coupures", "raison", "perdues")}
            if suivi.dernier_ts and (ts - suivi.dernier_ts > COUPURE_S or boot != suivi.boot):
                # des démarrages ont pu nous échapper : ce qui tournait devient incertain
                suivi.repartir()
                if capteur == self.pac_capteur:
                    self.attente.clear()
                self.doutes = [d for d in self.doutes if d.capteur != capteur]
                for ident in self._du_capteur(capteur):
                    self._poser(ident, INCERTAIN, ts)
                suivi.continu_depuis = ts
            elif not suivi.dernier_ts:
                suivi.continu_depuis = ts
            suivi.boot, suivi.seq = boot, seq
            if msg.get("ecr"):
                suivi.ecretage_ts = ts
            m = self.minutes.setdefault((capteur, int(ts // 60 * 60)), [0.0, 0.0, 0])
            m[0] += i; m[1] = max(m[1], i); m[2] += 1
            saut = suivi.ajouter(ts, i, pic)
            if saut and capteur == self.pac_capteur and self._pac_connue():
                self.attente.append(saut)
            elif saut:
                self._signaler(capteur, saut)
            self._vider_attente()
            if suivi.stable and suivi.niveau is not None and not self.attente:
                self._arrets_manques(capteur, self._sans_pac(capteur, suivi.niveau), ts)

    def _signaler(self, capteur: str, saut: Saut) -> None:
        if self.etalonnage and self.etalonnage.capteur == capteur:
            self.etalonnage.saut(saut)
        else:
            self._identifier(capteur, saut)

    # -- pompe à chaleur ---------------------------------------------------------
    def relever_pac(self, capteur: str, ts: float, watts: float) -> None:
        """Puissance de la pompe à chaleur à l'instant ts, d'après le PowerTag."""
        with self.verrou:
            if self.pac and ts <= self.pac[-1][0]:
                return                                          # relevé déjà vu
            self.pac_capteur = capteur
            self.pac.append((ts, max(0.0, watts) / TENSION_NOMINALE))
            self._vider_attente()

    def _pac_connue(self) -> bool:
        return bool(self.pac) and self.horloge() - self.pac[-1][0] <= PAC_PERIME_S

    def _pac_avant(self, ts: float) -> float:
        """Dernier relevé fait avant ts : il ne peut pas encore contenir un changement de ts."""
        return next((i for t, i in reversed(self.pac) if t <= ts), self.pac[0][1])

    def _sans_pac(self, capteur: str, niveau: float) -> float:
        """Courant total sans la pompe à chaleur ; dans le doute, on en retire le moins possible."""
        if capteur != self.pac_capteur or not self._pac_connue():
            return niveau
        recents = [i for t, i in self.pac if t >= self.pac[-1][0] - 3 * PAC_RETARD_S]
        return max(0.0, niveau - min(recents))

    def _vider_attente(self) -> None:
        """Traite les marches dont le relevé suivant du PowerTag est arrivé, dans l'ordre."""
        while self.attente:
            saut = self.attente[0]
            apres = next((p for p in self.pac if p[0] >= saut.fin + PAC_RETARD_S), None)
            if apres is None and self.horloge() - saut.fin < PAC_ATTENTE_S and self._pac_connue():
                return
            self.attente.pop(0)
            if apres is None:                                   # PowerTag muet : on garde la marche entière
                self._signaler(self.pac_capteur, saut)
                continue
            deja, compte = self.pac_compte
            reference = compte if saut.ts < deja else self._pac_avant(saut.ts)
            part = self._part_pac(saut, apres[1] - reference, apres[0])
            self.pac_compte = (apres[0], reference + part)
            reste = saut.delta - part
            if part and abs(reste) <= max(SEUIL_SAUT_A, PAC_PART * abs(saut.delta)):
                self._noter_pac(saut)
                continue
            self._signaler(self.pac_capteur, Saut(
                saut.ts, reste, saut.avant - reference, saut.apres - reference - part,
                max(reste, saut.pic - max(0.0, part)) if reste > 0 else 0.0, saut.fin))

    def _part_pac(self, saut: Saut, ecart: float, jusqua: float) -> float:
        """Part de cette marche due à la pompe à chaleur, quand elle a varié de « ecart » entre-temps."""
        if abs(ecart) < SEUIL_SAUT_A:
            return 0.0
        suivi = self.suivis[self.pac_capteur]
        if (not self.attente and suivi.stable and suivi.debut is None
                and abs(suivi.niveau - saut.apres) < SEUIL_SAUT_A):
            # rien n'a bougé depuis : toute la variation de la pompe est dans cette marche, même si un
            # appareil l'a cachée en partie (pompe qui s'arrête pendant qu'un appareil démarre)
            return ecart
        if ecart * saut.delta < 0:
            return 0.0                                          # elle n'explique pas une marche dans ce sens
        def ressemble(s: Saut) -> bool:
            return abs(s.delta - ecart) <= max(SEUIL_SAUT_A, PAC_PART * abs(s.delta))
        if not ressemble(saut) and any(ressemble(s) for s in self.attente if s.ts <= jusqua):
            return 0.0                                          # c'est la marche suivante qui est la sienne
        return ecart if abs(ecart) <= abs(saut.delta) else saut.delta

    def _noter_pac(self, s: Saut) -> None:
        with self.cx:
            self.cx.execute("INSERT INTO evenements (ts, capteur, saut, pic, statut) VALUES (?,?,?,?,'pac')",
                            (int(s.ts), self.pac_capteur, s.delta, s.pic))

    def _du_capteur(self, capteur: str) -> list[int]:
        return [i for i, e in self.equipements.items() if e["capteur"] == capteur]

    def _poser(self, ident: int, etat: str, ts: float) -> None:
        if etat != MARCHE:
            self.departs.pop(ident, None)
        if self.etats.get(ident, (None,))[0] != etat:
            self.etats[ident] = (etat, ts)

    def _arrets_manques(self, capteur: str, niveau: float, ts: float) -> None:
        """Un appareil ne peut pas tourner si le courant total est plus faible que le sien."""
        for ident in self._du_capteur(capteur):
            e = self.equipements[ident]
            besoin = min(e["saut_on"], e["saut_off"])
            if self.etats[ident][0] != ARRET and niveau < besoin - tolerance(besoin, e["ecart"]):
                self._poser(ident, ARRET, ts)
                self._ecarter(ident)

    # -- reconnaissance ------------------------------------------------------
    def _identifier(self, capteur: str, s: Saut) -> None:
        demarre = s.delta > 0
        if demarre and self._etape_suivante(capteur, s):
            return
        notes = self._notes_depart(capteur, s) if demarre else self._notes_arret(capteur, s)
        proches = [ident for note, ident in notes if note - notes[0][0] < AMBIGU]
        if demarre and len(proches) > 1:
            proches = self._departager_par_pic(proches, s.pic)

        trouve = proches[0] if len(proches) == 1 else None
        statut = "reconnu" if trouve else ("incertain" if proches else "inconnu")
        with self.cx:
            ident_ev = self.cx.execute(
                "INSERT INTO evenements (ts, capteur, saut, pic, equipement, statut, candidats) VALUES (?,?,?,?,?,?,?)",
                (int(s.ts), capteur, s.delta, s.pic, trouve, statut, json.dumps(proches))).lastrowid
        self._groupes = None
        if demarre:
            if trouve:
                self._en_marche(trouve, s.delta, s.ts)
            elif proches:
                self._douter(ident_ev, capteur, s, proches)
        elif trouve:
            doute = self._doute_de(trouve, -s.delta)
            if doute:
                self._trancher(doute, trouve)
            self._poser(trouve, ARRET, s.ts)
        elif proches:
            communs = [d for d in self.doutes if all(i in d.avant for i in proches)]
            if len(communs) == 1 and not any(i in d.avant for d in self.doutes
                                             for i in proches if d is not communs[0]):
                self._abandonner(communs[0], s.ts)      # on ignore lequel, mais il est arrêté
            else:
                for ident in proches:
                    self._poser(ident, INCERTAIN, s.ts)

    def _etape_suivante(self, capteur: str, s: Saut) -> bool:
        """Deuxième étape d'un appareil qui tourne déjà : ce n'est pas un nouvel appareil."""
        for ident in self._du_capteur(capteur):
            e = self.equipements[ident]
            ajout = etage(e)
            if not ajout or s.delta < ajout / 2:
                continue
            doute = next((d for d in self.doutes if ident in d.avant), None)
            if self.etats[ident][0] == MARCHE:
                depart = self.departs.get(ident)
            else:
                depart = doute.delta if doute else None
            if depart is None or abs(depart - e["saut_on"]) > abs(depart - e["saut_off"]):
                continue                                        # départ pas vu, ou étapes déjà réunies
            if abs(depart + s.delta - e["saut_off"]) > tolerance(e["saut_off"], e["ecart"]):
                continue
            if doute:
                self._trancher(doute, ident)                    # cette étape le désigne
            self.departs[ident] = depart + s.delta              # une seule fois par démarrage
            with self.cx:
                self.cx.execute(
                    "INSERT INTO evenements (ts, capteur, saut, pic, equipement, statut) VALUES (?,?,?,?,?,'reconnu')",
                    (int(s.ts), capteur, s.delta, s.pic, ident))
            return True
        return False

    @staticmethod
    def _note_on(e: dict, delta: float) -> float:
        note = abs(delta - e["saut_on"]) / tolerance(e["saut_on"], e["ecart"])
        if etage(e):                                            # étapes très rapprochées : possible, mais plus rare
            note = min(note, AMBIGU + abs(delta - e["saut_off"]) / tolerance(e["saut_off"], e["ecart"]))
        return note

    def _notes_depart(self, capteur: str, s: Saut) -> list[tuple[float, int]]:
        """Écart entre la marche et chaque appareil possible (1 = limite acceptée), du plus petit au plus grand."""
        notes = []
        for ident in self._du_capteur(capteur):
            e = self.equipements[ident]
            if self.etats[ident][0] != MARCHE:
                note = self._note_on(e, s.delta)
                if note <= 1:
                    notes.append((note, ident))
        return sorted(notes)

    def _notes_arret(self, capteur: str, s: Saut) -> list[tuple[float, int]]:
        """Pareil pour un arrêt, en tenant compte aussi du démarrage qui lui correspond."""
        notes = []
        for ident in self._du_capteur(capteur):
            e = self.equipements[ident]
            if self.etats[ident][0] == ARRET:
                continue
            note = abs(-s.delta - e["saut_off"]) / tolerance(e["saut_off"], e["ecart"])
            if note > 1:
                continue
            doute = self._doute_de(ident, -s.delta)
            depart = doute.delta if doute else self.departs.get(ident)
            note_on = (note if depart is None                # démarrage pas vu : ni pour, ni contre
                       else self._note_on(e, depart))
            notes.append((math.hypot(note, note_on), ident))
        return sorted(notes)

    # -- démarrages à départager ------------------------------------------------
    def _en_marche(self, ident: int, delta: float, ts: float) -> None:
        self._poser(ident, MARCHE, ts)
        self.departs[ident] = delta
        self._ecarter(ident)                                # il ne peut pas être aussi un autre démarrage

    def _douter(self, ident_ev: int, capteur: str, s: Saut, proches: list[int]) -> None:
        avant = {}
        for ident in proches:
            deja = next((d for d in self.doutes if ident in d.avant), None)
            avant[ident] = deja.avant[ident] if deja else self.etats[ident]
            self._poser(ident, INCERTAIN, s.ts)
        self.doutes.append(Doute(ident_ev, capteur, s.ts, s.delta, avant))

    def _doute_de(self, ident: int, arret: float) -> Doute | None:
        """Le démarrage en doute de cet appareil dont la marche ressemble le plus à cet arrêt."""
        return min((d for d in self.doutes if ident in d.avant),
                   key=lambda d: abs(d.delta - arret), default=None)

    def _liberer(self, ident: int, etat: tuple[str, float]) -> None:
        """Un appareil sort d'un doute : il reprend son état d'avant, sauf s'il est dans un autre doute."""
        if self.etats.get(ident, (None,))[0] == INCERTAIN and not any(ident in d.avant for d in self.doutes):
            self.etats[ident] = etat

    def _abandonner(self, doute: Doute, ts: float) -> None:
        self.doutes.remove(doute)
        for ident, etat in doute.avant.items():
            self._liberer(ident, etat if etat[0] == INCERTAIN else (ARRET, ts))

    def _trancher(self, doute: Doute, ident: int) -> None:
        """Le démarrage en doute était celui de cet appareil : on corrige l'historique et les états."""
        self.doutes.remove(doute)
        with self.cx:
            self.cx.execute("UPDATE evenements SET equipement=?, statut='reconnu' WHERE id=?",
                            (ident, doute.evenement))
        self._groupes = None
        for autre, etat in doute.avant.items():
            if autre != ident:
                self._liberer(autre, etat)
        self._en_marche(ident, doute.delta, doute.ts)

    def _ecarter(self, ident: int) -> None:
        """Cet appareil n'explique plus aucun démarrage en doute ; s'il n'en reste qu'un, c'est lui."""
        for doute in list(self.doutes):
            if doute not in self.doutes or ident not in doute.avant:
                continue
            del doute.avant[ident]
            if len(doute.avant) == 1:
                self._trancher(doute, next(iter(doute.avant)))
            elif not doute.avant:
                self.doutes.remove(doute)

    def _departager_par_pic(self, idents: list[int], pic: float) -> list[int]:
        """Même marche mais pics de démarrage bien différents : le pic tranche."""
        ecarts = sorted((abs(self.equipements[i]["pic"] - pic), i) for i in idents)
        if ecarts[1][0] - ecarts[0][0] > max(1.0, 0.2 * pic):
            return [ecarts[0][1]]
        return idents

    # -- actions de l'appli ----------------------------------------------------
    def agir_etalonnage(self, corps: dict) -> dict:
        action = corps.get("action")
        with self.verrou:
            if action == "demarrer":
                capteur = str(corps["capteur"])
                if capteur not in self.suivis:
                    raise ValueError("aucune mesure reçue de ce capteur")
                equipement = corps.get("equipement")
                if equipement is not None:
                    equipement = int(equipement)
                    nom = self._existant(equipement)["nom"]
                else:
                    nom = self._nom_libre(corps.get("nom"))
                self.etalonnage = Etalonnage(capteur, nom, equipement)
            elif action == "annuler":
                self.etalonnage = None
            elif action == "enregistrer":
                et = self.etalonnage
                if et is None or not et.fini:
                    raise ValueError("étalonnage pas terminé")
                g = et.signature()
                if not essais_reguliers(g):
                    raise ValueError("les essais sont trop différents entre eux, recommence l'étalonnage")
                valeurs = (et.capteur, et.nom, g["saut_on"], g["saut_off"], g["pic"], g["ecart"])
                with self.cx:
                    if et.equipement is None:
                        self.cx.execute("""INSERT INTO equipements (capteur, nom, saut_on, saut_off, pic, ecart)
                                           VALUES (?,?,?,?,?,?)""", valeurs)
                    else:
                        self.cx.execute("""UPDATE equipements SET capteur=?, nom=?, saut_on=?, saut_off=?,
                                           pic=?, ecart=? WHERE id=?""", (*valeurs, et.equipement))
                avant = set(self.equipements)
                self._charger()
                for ident in (set(self.equipements) - avant) | ({et.equipement} - {None}):
                    self.etats[ident] = (ARRET, self.horloge())   # l'étalonnage finit appareil arrêté
                self.etalonnage = None
            else:
                raise ValueError("action inconnue")
        return self.resume()

    def agir_equipement(self, corps: dict) -> dict:
        action, ident = corps.get("action"), int(corps["id"])
        with self.verrou:
            self._existant(ident)
            with self.cx:
                if action == "renommer":
                    self.cx.execute("UPDATE equipements SET nom=? WHERE id=?", (_nom(corps.get("nom")), ident))
                elif action == "cycle":
                    minutes = int(corps["minutes"])
                    if not 0 <= minutes <= 240:
                        raise ValueError("durée de pause invalide")
                    self.cx.execute("UPDATE equipements SET cycle_min=? WHERE id=?", (minutes, ident))
                elif action == "etat":
                    if corps.get("etat") not in (MARCHE, ARRET):
                        raise ValueError("état invalide")
                    doute = next((d for d in reversed(self.doutes) if ident in d.avant), None)
                    if corps["etat"] == MARCHE and doute:
                        self._trancher(doute, ident)
                    else:
                        self._poser(ident, corps["etat"], self.horloge())
                        self._ecarter(ident)
                elif action == "supprimer":
                    self.cx.execute("DELETE FROM equipements WHERE id=?", (ident,))
                    self.cx.execute("""UPDATE evenements SET equipement=NULL, statut='inconnu'
                                       WHERE equipement=?""", (ident,))
                else:
                    raise ValueError("action inconnue")
            self._charger()
            self._groupes = None
        return self.resume()

    # -- nouveaux appareils --------------------------------------------------------
    def _nouveaux(self) -> list[Groupe]:
        if self._groupes is None:
            lignes = self.cx.execute(
                """SELECT * FROM evenements WHERE equipement IS NULL AND statut IN ('inconnu', 'ignore')
                   AND ts >= ? ORDER BY id DESC LIMIT ?""",
                (int(self.horloge() - NOUVEAUX_JOURS * 86400), NOUVEAUX_MAX)).fetchall()
            self._groupes = grouper([dict(r) for r in reversed(lignes)])
        return self._groupes

    def agir_nouveau(self, corps: dict) -> dict:
        """L'utilisateur nomme un groupe de sauts inconnus, le rattache à un appareil ou l'ignore.

        Le groupe est désigné par un de ses événements : il a pu grandir depuis l'affichage.
        """
        action, ident_ev = corps.get("action"), int(corps["id"])
        with self.verrou:
            groupe = next((g for g in self._nouveaux() if ident_ev in g.evenements()), None)
            if groupe is None:
                raise ValueError("ce nouvel appareil n'est plus dans la liste")
            g = groupe.signature()
            ident = None
            if action == "nommer":
                nom = self._nom_libre(corps.get("nom"))
                with self.cx:
                    ident = self.cx.execute(
                        """INSERT INTO equipements (capteur, nom, saut_on, saut_off, pic, ecart)
                           VALUES (?,?,?,?,?,?)""",
                        (groupe.capteur, nom, g["saut_on"], g["saut_off"], g["pic"], g["ecart"])).lastrowid
                    self._attribuer(groupe, ident)
            elif action == "rattacher":
                ident = int(corps["equipement"])
                e = self._existant(ident)
                if e["capteur"] != groupe.capteur:
                    raise ValueError("cet appareil est suivi par une autre pince")
                if abs(g["saut_on"] - e["saut_on"]) > RATTACHER_MAX * e["saut_on"]:
                    raise ValueError(f"le courant est trop différent de « {e['nom']} », donne-lui un nom à part")
                # signature au milieu des deux, assez large pour les reconnaître toutes les deux
                ecart = max(e["ecart"], g["ecart"], abs(g["saut_on"] - e["saut_on"]) / 2,
                            abs(g["saut_off"] - e["saut_off"]) / 2)
                with self.cx:
                    self.cx.execute(
                        "UPDATE equipements SET saut_on=?, saut_off=?, pic=?, ecart=? WHERE id=?",
                        (*((e[c] + g[c]) / 2 for c in ("saut_on", "saut_off", "pic")), ecart, ident))
                    self._attribuer(groupe, ident)
            elif action == "ignorer":
                with self.cx:
                    self.cx.executemany("UPDATE evenements SET statut='ignore' WHERE id=?",
                                        [(i,) for i in groupe.evenements()])
            else:
                raise ValueError("action inconnue")
            self._groupes = None
            self._charger()
            if ident is not None:
                self._etat_du_dernier(ident, groupe)
        return self.resume()

    def _attribuer(self, groupe: Groupe, ident: int) -> None:
        self.cx.executemany("UPDATE evenements SET equipement=?, statut='corrige' WHERE id=?",
                            [(ident, i) for i in groupe.evenements()])

    def _etat_du_dernier(self, ident: int, groupe: Groupe) -> None:
        """État d'après le dernier événement connu, sauf si une coupure a pu en cacher d'autres."""
        r = self.cx.execute("SELECT saut, ts FROM evenements WHERE equipement=? ORDER BY id DESC LIMIT 1",
                            (ident,)).fetchone()
        suivi = self.suivis.get(groupe.capteur)
        if suivi is None or r["ts"] < int(suivi.continu_depuis):
            self.etats[ident] = (INCERTAIN, self.horloge())
        else:
            self.etats[ident] = (MARCHE if r["saut"] > 0 else ARRET, r["ts"])

    def _nom_libre(self, valeur) -> str:
        nom = _nom(valeur)
        if any(e["nom"].lower() == nom.lower() for e in self.equipements.values()):
            raise ValueError("un appareil porte déjà ce nom")
        return nom

    def corriger(self, corps: dict) -> dict:
        """L'utilisateur dit quel appareil était vraiment derrière un événement."""
        ident_ev, ident = int(corps["id"]), int(corps["equipement"])
        with self.verrou:
            self._existant(ident)
            ev = self.cx.execute("SELECT * FROM evenements WHERE id=?", (ident_ev,)).fetchone()
            if ev is None:
                raise ValueError("événement inconnu")
            doute = next((d for d in self.doutes if d.evenement == ident_ev), None)
            if doute:                                            # l'utilisateur tranche lui-même
                doute.avant.setdefault(ident, self.etats[ident])
                self._trancher(doute, ident)
            touches = {ident, *json.loads(ev["candidats"])} | ({ev["equipement"]} - {None})
            with self.cx:
                self.cx.execute("UPDATE evenements SET equipement=?, statut='corrige' WHERE id=?", (ident, ident_ev))
            self._groupes = None
            for autre in touches & set(self.equipements):
                plus_recent = self.cx.execute(
                    "SELECT 1 FROM evenements WHERE equipement=? AND id>? LIMIT 1", (autre, ident_ev)).fetchone()
                if plus_recent:
                    continue                                     # son état vient d'un événement plus récent
                if autre == ident:
                    self.etats[autre] = (MARCHE if ev["saut"] > 0 else ARRET, ev["ts"])
                else:                                            # ce n'était pas lui : état d'avant
                    dernier = self.cx.execute(
                        "SELECT saut, ts FROM evenements WHERE equipement=? ORDER BY id DESC LIMIT 1",
                        (autre,)).fetchone()
                    self.etats[autre] = ((MARCHE if dernier["saut"] > 0 else ARRET, dernier["ts"])
                                         if dernier else doute.avant[autre] if doute and autre in doute.avant
                                         else (INCERTAIN, ev["ts"]))
        return self.resume()

    def _existant(self, ident: int) -> dict:
        if ident not in self.equipements:
            raise ValueError("appareil inconnu")
        return self.equipements[ident]

    # -- courant total en base ---------------------------------------------------
    def vider(self, tout: bool = False) -> None:
        """Écrit les minutes terminées en une seule transaction (toutes si tout=True)."""
        limite = int(self.horloge() // 60 * 60)
        with self.verrou:
            cles = [c for c in self.minutes if tout or c[1] < limite]
            if not cles:
                return
            with self.cx:
                self.cx.executemany(
                    """INSERT INTO courant_minute VALUES (?,?,?,?,?)
                       ON CONFLICT(capteur, ts) DO UPDATE SET
                         i_moy = (i_moy*n + excluded.i_moy*excluded.n) / (n + excluded.n),
                         i_max = max(i_max, excluded.i_max), n = n + excluded.n""",
                    [(c, ts, m[0] / m[2], m[1], m[2]) for (c, ts), m in
                     ((k, self.minutes[k]) for k in cles)])
            for c in cles:                      # seulement si l'écriture a réussi
                del self.minutes[c]

    def courant(self, capteur: str | None) -> dict:
        """Dernier courant total, en réponse courte pour un petit afficheur (ampèremètre)."""
        with self.verrou:
            if not capteur and len(self.suivis) > 1:         # ne jamais deviner entre deux pinces
                return {"ok": False, "i": 0, "w": 0, "age": -1,
                        "erreur": "plusieurs capteurs : ajouter ?capteur=" + " ou ".join(sorted(self.suivis))}
            if not capteur and self.suivis:
                capteur = next(iter(self.suivis))
            suivi = self.suivis.get(capteur or "")
            if suivi is None or not suivi.points:
                return {"ok": False, "i": 0, "w": 0, "age": -1}
            i, age = suivi.points[-1][1], self.horloge() - suivi.dernier_ts
        return {"ok": age <= SILENCE_S, "i": round(i, 2), "w": round(i * TENSION_NOMINALE),
                "age": round(age), "capteur": capteur}

    def courant_minutes(self, capteur: str | None, depuis: int, jusqua: int) -> dict:
        """Courant total minute par minute, y compris les minutes pas encore écrites."""
        with self.verrou:
            res = {(r["capteur"], r["ts"]): dict(r) for r in self.cx.execute(
                "SELECT * FROM courant_minute WHERE ts >= ? AND ts < ?", (depuis, jusqua))}
            for (c, ts), (somme, maxi, n) in self.minutes.items():
                if depuis <= ts < jusqua:
                    ecrit = res.get((c, ts))
                    if ecrit:
                        somme += ecrit["i_moy"] * ecrit["n"]
                        maxi, n = max(maxi, ecrit["i_max"]), n + ecrit["n"]
                    res[(c, ts)] = {"capteur": c, "ts": ts, "i_moy": somme / n, "i_max": maxi, "n": n}
        return {"minutes": [res[k] for k in sorted(res) if not capteur or k[0] == capteur]}

    def menage(self, jours: int) -> None:
        limite = (int(self.horloge() - jours * 86400),)
        with self.verrou, self.cx:
            self.cx.execute("DELETE FROM evenements WHERE ts < ?", limite)
            self.cx.execute("DELETE FROM courant_minute WHERE ts < ?", limite)
            self._groupes = None                        # les plus vieux sauts sortent aussi de la liste

    # -- réponses de l'API -------------------------------------------------------
    def resume(self) -> dict:
        maintenant = self.horloge()
        with self.verrou:
            capteurs = [{"id": c, "age": maintenant - s.dernier_ts, "i": s.points[-1][1],
                         "stable": s.stable, "liaison": s.liaison,
                         "ecretage": bool(s.ecretage_ts) and maintenant - s.ecretage_ts < 86400}
                        for c, s in sorted(self.suivis.items()) if s.points]
            equipements = []
            for ident, e in sorted(self.equipements.items(), key=lambda x: x[1]["nom"].lower()):
                etat, depuis = self.etats[ident]
                pause = (etat == ARRET and e["cycle_min"] > 0 and maintenant - depuis < e["cycle_min"] * 60
                         and self._a_tourne(ident))
                equipements.append({**e, "etat": "pause" if pause else etat, "depuis": depuis,
                                    "semblables": self._semblables(e, ident)})
            evenements = []
            for r in self.cx.execute("SELECT * FROM evenements ORDER BY id DESC LIMIT 50"):
                evenements.append({**dict(r), "candidats": json.loads(r["candidats"])})
            return {"maintenant": maintenant, "capteurs": capteurs, "equipements": equipements,
                    "evenements": evenements, "etalonnage": self._resume_etalonnage(),
                    "nouveaux": self._resume_nouveaux(maintenant),
                    "pac": ({"capteur": self.pac_capteur, "i": self.pac[-1][1], "depuis": self.pac[-1][0],
                             "w": self.pac[-1][1] * TENSION_NOMINALE} if self._pac_connue() else None),
                    # « l'un de ces appareils vient de démarrer », tant que rien ne les départage
                    "doutes": [{"id": d.evenement, "capteur": d.capteur, "depuis": d.ts, "saut": d.delta,
                                "candidats": list(d.avant)} for d in self.doutes]}

    def _resume_nouveaux(self, maintenant: float) -> list[dict]:
        """Groupes à proposer : vus au moins deux fois, ou une seule fois dans la dernière heure.

        Un arrêt peut échapper au suivi : on ne montre « en marche » que des groupes, du plus
        récent au plus ancien, dont les courants réunis tiennent dans le courant total.
        """
        res = []
        reste = {c: self._sans_pac(c, s.niveau or 0.0) for c, s in self.suivis.items()}
        for g in sorted(self._nouveaux(), key=lambda g: -g.dernier["ts"]):
            if g.ignore or (len(g.departs) < 2 and maintenant - g.dernier["ts"] > 3600):
                continue
            suivi = self.suivis.get(g.capteur)
            on = g.saut_on
            marche = (g.tourne and suivi is not None and g.dernier["ts"] >= int(suivi.continu_depuis)
                      and on <= reste[g.capteur] + tolerance(on, 0.0))
            if marche:
                reste[g.capteur] -= on
            recent = maintenant - g.dernier["ts"] < NOUVEAU_RECENT_S
            res.append({"id": g.departs[-1]["id"], "capteur": g.capteur, "saut_on": g.saut_on, "pic": g.pic,
                        "vus": len(g.departs), "dernier": g.departs[-1]["ts"],
                        "marche": marche,
                        # les petits sauts et les cas rares sont repliés dans l'appli
                        "principal": recent or (on >= PETIT_A and len(g.departs) >= 3),
                        "proches": [i for i in self._du_capteur(g.capteur)
                                    if abs(self.equipements[i]["saut_on"] - g.saut_on)
                                    <= RATTACHER_MAX * self.equipements[i]["saut_on"]]})
        return sorted(res, key=lambda g: (not g["principal"], not g["marche"], -g["vus"]))[:30]

    def _a_tourne(self, ident: int) -> bool:
        return self.cx.execute("SELECT 1 FROM evenements WHERE equipement=? LIMIT 1", (ident,)).fetchone() is not None

    def _semblables(self, g: dict, sauf: int | None) -> list[str]:
        """Appareils du même capteur que l'on risque de confondre avec cette signature."""
        return [e["nom"] for i, e in self.equipements.items()
                if i != sauf and e["capteur"] == g["capteur"]
                and abs(e["saut_on"] - g["saut_on"]) <= max(tolerance(e["saut_on"], e["ecart"]),
                                                            tolerance(g["saut_on"], g["ecart"]))
                and abs(e["pic"] - g["pic"]) <= max(1.0, 0.2 * g["pic"])]

    def _resume_etalonnage(self) -> dict | None:
        et = self.etalonnage
        if et is None:
            return None
        res = {"capteur": et.capteur, "nom": et.nom, "equipement": et.equipement, "etape": et.etape(self.suivis.get(et.capteur)),
               "essais": et.essais, "total": ESSAIS, "message": et.message}
        if et.fini:
            g = et.signature()
            res["signature"] = g
            res["stable"] = essais_reguliers(g)
            res["semblables"] = self._semblables({**g, "capteur": et.capteur}, et.equipement)
        return res

    def courbe(self, capteur: str, duree: int) -> dict:
        limite = self.horloge() - min(max(duree, 10), HISTORIQUE_S)
        with self.verrou:
            suivi = self.suivis.get(capteur)
            points = [(round(t, 1), round(i, 3)) for t, i in suivi.points if t >= limite] if suivi else []
            pac = ([(round(t, 1), round(i, 3)) for t, i in self.pac if t >= limite]
                   if capteur == self.pac_capteur else [])
        return {"capteur": capteur, "points": points, "pac": pac}


def _nom(valeur) -> str:
    nom = str(valeur or "").strip()[:32]
    if not nom:
        raise ValueError("nom manquant")
    return nom
