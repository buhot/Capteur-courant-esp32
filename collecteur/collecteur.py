#!/usr/bin/env python3
"""Collecteur des mesures du capteur de courant ESP32, pour Raspberry Pi.

- S'abonne au broker MQTT local (Mosquitto) : capteur/<id>/mesures et capteur/<id>/etat.
- Garde en mémoire vive les dernières mesures (toutes les 10 s) et les agrège à la minute.
- N'écrit sur la carte SD que par lots (toutes les 5 min par défaut), dans une base SQLite.
- Tient un cumul d'énergie par jour, séparé heures pleines / heures creuses.
- Expose une petite API HTTP (JSON) et le site d'analyse (dossier site/).
- Reconnaît les appareils à partir du courant total envoyé chaque seconde sur
  capteur/<id>/rapide (voir detecteur.py).

Dépendance unique : paho-mqtt (>= 2.0). Python 3.11 ou plus (tomllib).
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import logging
import signal
import sqlite3
import threading
import time
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from detecteur import Detecteur

VERSION = "0.5.9"

# types que Python ne connaît pas toujours (appli smartphone, site/app/)
mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("text/javascript", ".js")
log = logging.getLogger("collecteur")

CONFIG_DEFAUT = {
    "mqtt": {"hote": "127.0.0.1", "port": 1883, "utilisateur": "", "mot_de_passe": "",
             "prefixe": "capteur"},
    "stockage": {"base": "/var/lib/capteur-courant/mesures.sqlite",
                 "ecriture_toutes_s": 300, "conservation_minutes_jours": 400},
    "tarif": {"fuseau": "Europe/Paris", "heures_creuses": ["22:30-06:30"],
              "prix_kwh_hp": 0.0, "prix_kwh_hc": 0.0},
    # relevé du PowerTag de la pompe à chaleur, écrit par le service « capteur-pac » s'il est installé
    "pompe_a_chaleur": {"fichier": "/run/capteur-pac/etat.json", "capteur": "maison"},
    "api": {"active": True, "adresse": "0.0.0.0", "port": 8080, "site": ""},
}


def charger_config(chemin: str | None) -> dict:
    cfg = json.loads(json.dumps(CONFIG_DEFAUT))
    if chemin:
        with open(chemin, "rb") as f:
            lu = tomllib.load(f)
        for section, valeurs in lu.items():
            cfg.setdefault(section, {}).update(valeurs)
    return cfg


# ---------------------------------------------------------------------------
#  Heures creuses
# ---------------------------------------------------------------------------
class Tarif:
    """Dit si un instant tombe en heures creuses (plages locales « HH:MM-HH:MM »)."""

    def __init__(self, fuseau: str, plages: list[str]):
        self.tz = ZoneInfo(fuseau)
        self.plages = []
        for p in plages:
            debut, fin = p.split("-")
            self.plages.append((self._minutes(debut), self._minutes(fin)))

    @staticmethod
    def _minutes(hhmm: str) -> int:
        h, m = hhmm.strip().split(":")
        return int(h) * 60 + int(m)

    def local(self, ts: float) -> datetime:
        return datetime.fromtimestamp(ts, self.tz)

    def est_creuse(self, ts: float) -> bool:
        d = self.local(ts)
        m = d.hour * 60 + d.minute
        for debut, fin in self.plages:
            if debut <= fin and debut <= m < fin:
                return True
            if debut > fin and (m >= debut or m < fin):      # plage à cheval sur minuit
                return True
        return False

    def jour(self, ts: float) -> str:
        return self.local(ts).strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
#  Agrégation en mémoire
# ---------------------------------------------------------------------------
@dataclass
class Minute:
    somme_p: float = 0.0
    max_p: float = float("-inf")
    somme_i: float = 0.0
    somme_v: float = 0.0
    wh: float = 0.0
    n: int = 0


@dataclass
class EtatAppareil:
    boot: int | None = None
    wh: dict[int, float] = field(default_factory=dict)   # dernier cumul reçu par voie
    derniere: dict | None = None                          # dernier message complet
    recu_a: float = 0.0
    en_ligne: str = "inconnu"


class Agregateur:
    """Reçoit les messages, calcule l'énergie et prépare les lignes à écrire."""

    def __init__(self, tarif: Tarif, horloge: Callable[[], float] = time.time):
        self.tarif = tarif
        self.horloge = horloge
        self.verrou = threading.Lock()
        self.appareils: dict[str, EtatAppareil] = {}
        self.minutes: dict[tuple[str, int, int], Minute] = {}   # (appareil, voie, ts_minute)
        self.noms: dict[tuple[str, int], str] = {}
        self.nb_messages = 0
        self.nb_rejets = 0

    # -- réception ---------------------------------------------------------
    def traiter(self, sujet: str, charge: bytes) -> None:
        morceaux = sujet.split("/")
        if len(morceaux) != 3:
            return
        _, appareil, genre = morceaux
        maintenant = self.horloge()
        with self.verrou:
            etat = self.appareils.setdefault(appareil, EtatAppareil())
            if genre == "etat":
                etat.en_ligne = charge.decode("utf-8", "replace")[:20]
                return
            if genre != "mesures":
                return
            try:
                msg = json.loads(charge)
                voies = msg["voies"]
                boot = int(msg["boot"])
            except (ValueError, KeyError, TypeError):
                self.nb_rejets += 1
                log.warning("message illisible sur %s", sujet)
                return
            self.nb_messages += 1
            ts_min = int(maintenant // 60 * 60)
            nouveau_boot = etat.boot != boot
            if nouveau_boot and etat.boot is not None:
                log.info("%s a redémarré (boot %s -> %s)", appareil, etat.boot, boot)
            for v in voies:
                try:
                    n = int(v["n"])
                    p = float(v["p"])
                    i = float(v["i"])
                    wh = float(v["wh"])
                except (KeyError, TypeError, ValueError):
                    self.nb_rejets += 1
                    continue
                if "nom" in v:
                    self.noms[(appareil, n)] = str(v["nom"])[:32]
                # énergie de l'intervalle : différence des cumuls envoyés par l'ESP32.
                # Premier message après un démarrage du collecteur : pas de référence,
                # on n'invente rien (0). Après un redémarrage de l'ESP32 : le cumul
                # repart de 0, donc l'énergie de l'intervalle = cumul reçu.
                precedent = etat.wh.get(n)
                if etat.boot is None:
                    delta = 0.0
                elif nouveau_boot:
                    delta = max(wh, 0.0)
                elif precedent is not None and wh >= precedent:
                    delta = wh - precedent
                else:
                    delta = 0.0
                etat.wh[n] = wh
                m = self.minutes.setdefault((appareil, n, ts_min), Minute())
                m.somme_p += p
                m.max_p = max(m.max_p, p)
                m.somme_i += i
                m.somme_v += float(msg.get("v", 0) or 0)
                m.wh += delta
                m.n += 1
            etat.boot = boot
            etat.derniere = msg
            etat.recu_a = maintenant

    # -- extraction pour écriture -------------------------------------------
    def extraire(self, tout: bool = False) -> list[tuple]:
        """Retire les minutes terminées (ou toutes si tout=True) et les renvoie en lignes."""
        limite = int(self.horloge() // 60 * 60)
        lignes = []
        with self.verrou:
            for cle in sorted(self.minutes):
                appareil, voie, ts = cle
                if not tout and ts >= limite:
                    continue
                m = self.minutes.pop(cle)
                lignes.append((appareil, voie, ts, m.somme_p / m.n, m.max_p, m.somme_i / m.n,
                               m.somme_v / m.n, m.wh, m.n))
        return lignes

    def remettre(self, lignes: list[tuple]) -> None:
        """Remet des lignes en mémoire si l'écriture a échoué (elles seront retentées)."""
        with self.verrou:
            for a, voie, ts, p_moy, p_max, i_moy, v_moy, wh, n in lignes:
                m = self.minutes.setdefault((a, voie, ts), Minute())
                m.somme_p += p_moy * n
                m.max_p = max(m.max_p, p_max)
                m.somme_i += i_moy * n
                m.somme_v += v_moy * n
                m.wh += wh
                m.n += n

    def minutes_en_attente(self) -> list[tuple]:
        """Copie (sans retirer) des minutes pas encore écrites, pour l'API."""
        with self.verrou:
            return [(a, v, ts, m.somme_p / m.n, m.max_p, m.somme_i / m.n, m.somme_v / m.n, m.wh, m.n)
                    for (a, v, ts), m in sorted(self.minutes.items())]

    def instantane(self) -> dict:
        with self.verrou:
            return {a: {"en_ligne": e.en_ligne, "recu_a": e.recu_a, "mesures": e.derniere}
                    for a, e in self.appareils.items()}


# ---------------------------------------------------------------------------
#  Stockage SQLite (écritures groupées)
# ---------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS mesures_minute (
    appareil TEXT NOT NULL,
    voie     INTEGER NOT NULL,
    ts       INTEGER NOT NULL,          -- début de la minute, secondes Unix (UTC)
    p_moy    REAL, p_max REAL, i_moy REAL, v_moy REAL,
    wh       REAL,                      -- énergie consommée pendant la minute
    n        INTEGER,                   -- nombre de messages agrégés
    PRIMARY KEY (appareil, voie, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS energie_jour (
    appareil TEXT NOT NULL,
    voie     INTEGER NOT NULL,
    jour     TEXT NOT NULL,             -- date locale AAAA-MM-JJ
    wh_hp    REAL NOT NULL DEFAULT 0,
    wh_hc    REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (appareil, voie, jour)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS voies (
    appareil TEXT NOT NULL,
    voie     INTEGER NOT NULL,
    nom      TEXT,
    PRIMARY KEY (appareil, voie)
) WITHOUT ROWID;
-- noms choisis dans le site : ils priment sur ceux envoyés par l'ESP32
CREATE TABLE IF NOT EXISTS voies_perso (
    appareil TEXT NOT NULL,
    voie     INTEGER NOT NULL,
    nom      TEXT NOT NULL,
    PRIMARY KEY (appareil, voie)
) WITHOUT ROWID;
"""


class Stockage:
    def __init__(self, chemin: str, tarif: Tarif):
        self.chemin = chemin
        self.tarif = tarif
        if chemin != ":memory:":
            Path(chemin).parent.mkdir(parents=True, exist_ok=True)
        self.cx = self._connexion()
        self.cx.executescript(SCHEMA)
        self.dernier_menage = 0.0

    def _connexion(self) -> sqlite3.Connection:
        cx = sqlite3.connect(self.chemin, check_same_thread=False)
        cx.execute("PRAGMA journal_mode=WAL")
        cx.execute("PRAGMA synchronous=NORMAL")
        return cx

    def ecrire(self, lignes: list[tuple], noms: dict[tuple[str, int], str]) -> None:
        if not lignes:
            return
        jours: dict[tuple[str, int, str], list[float]] = {}
        for a, voie, ts, *_reste, wh, _n in lignes:
            cle = (a, voie, self.tarif.jour(ts))
            hp_hc = jours.setdefault(cle, [0.0, 0.0])
            hp_hc[1 if self.tarif.est_creuse(ts) else 0] += wh
        with self.cx:   # une seule transaction = une seule écriture groupée sur la SD
            self.cx.executemany(
                """INSERT INTO mesures_minute VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(appareil, voie, ts) DO UPDATE SET
                     p_moy = (p_moy*n + excluded.p_moy*excluded.n) / (n + excluded.n),
                     p_max = max(p_max, excluded.p_max),
                     i_moy = (i_moy*n + excluded.i_moy*excluded.n) / (n + excluded.n),
                     v_moy = (v_moy*n + excluded.v_moy*excluded.n) / (n + excluded.n),
                     wh = wh + excluded.wh,
                     n = n + excluded.n""", lignes)
            self.cx.executemany(
                """INSERT INTO energie_jour VALUES (?,?,?,?,?)
                   ON CONFLICT(appareil, voie, jour) DO UPDATE SET
                     wh_hp = wh_hp + excluded.wh_hp, wh_hc = wh_hc + excluded.wh_hc""",
                [(a, v, j, hp, hc) for (a, v, j), (hp, hc) in jours.items()])
            self.cx.executemany(
                "INSERT INTO voies VALUES (?,?,?) ON CONFLICT(appareil, voie) DO UPDATE SET nom=excluded.nom",
                [(a, v, nom) for (a, v), nom in noms.items()])

    def renommer(self, appareil: str, voie: int, nom: str) -> None:
        """Enregistre le nom choisi par l'utilisateur (vide = revenir au nom du boîtier)."""
        with self.cx:
            if nom:
                self.cx.execute("""INSERT INTO voies_perso VALUES (?,?,?)
                                   ON CONFLICT(appareil, voie) DO UPDATE SET nom=excluded.nom""",
                                (appareil, voie, nom))
            else:
                self.cx.execute("DELETE FROM voies_perso WHERE appareil=? AND voie=?", (appareil, voie))

    def menage(self, jours: int, maintenant: float) -> None:
        """Supprime les minutes trop anciennes (les totaux journaliers sont gardés)."""
        if maintenant - self.dernier_menage < 86400:
            return
        self.dernier_menage = maintenant
        limite = int(maintenant - jours * 86400)
        with self.cx:
            nb = self.cx.execute("DELETE FROM mesures_minute WHERE ts < ?", (limite,)).rowcount
        if nb:
            log.info("ménage : %d minutes de plus de %d jours supprimées", nb, jours)

    def lire(self, requete: str, params: tuple) -> list[sqlite3.Row]:
        cx = sqlite3.connect(f"file:{self.chemin}?mode=ro", uri=True) if self.chemin != ":memory:" else self.cx
        cx.row_factory = sqlite3.Row
        try:
            return cx.execute(requete, params).fetchall()
        finally:
            if cx is not self.cx:
                cx.close()


# ---------------------------------------------------------------------------
#  API HTTP (lecture seule)
# ---------------------------------------------------------------------------
class Service:
    def __init__(self, cfg: dict, horloge: Callable[[], float] = time.time):
        self.cfg = cfg
        self.horloge = horloge
        self.tarif = Tarif(cfg["tarif"]["fuseau"], cfg["tarif"]["heures_creuses"])
        self.agregateur = Agregateur(self.tarif, horloge)
        self.stockage = Stockage(cfg["stockage"]["base"], self.tarif)
        self.detecteur = Detecteur(cfg["stockage"]["base"], horloge)
        self.dernier_menage_detecteur = 0.0
        self.demarre_a = horloge()
        self.derniere_ecriture = 0.0
        self.verrou_ecriture = threading.Lock()

    def recevoir(self, sujet: str, charge: bytes) -> None:
        morceaux = sujet.split("/")
        if len(morceaux) == 3 and morceaux[2] == "rapide":
            self.detecteur.traiter(morceaux[1], charge)
        else:
            self.agregateur.traiter(sujet, charge)

    def relever_pac(self) -> None:
        """Transmet au détecteur le dernier relevé du PowerTag, s'il y en a un."""
        try:
            releve = json.loads(Path(self.cfg["pompe_a_chaleur"]["fichier"]).read_text())
            ts, watts = float(releve["ts"]), float(releve["w"])
        except (OSError, ValueError, KeyError, TypeError):
            return                                          # pas de PowerTag, ou relevé illisible
        if ts <= self.horloge() + 5:
            self.detecteur.relever_pac(self.cfg["pompe_a_chaleur"]["capteur"], ts, watts)

    def vider(self, tout: bool = False) -> int:
        with self.verrou_ecriture:
            try:
                self.detecteur.vider(tout)
                if self.horloge() - self.dernier_menage_detecteur > 86400:
                    self.detecteur.menage(self.cfg["stockage"]["conservation_minutes_jours"])
                    self.dernier_menage_detecteur = self.horloge()
            except sqlite3.Error:
                log.exception("écriture du courant total impossible, nouvel essai au prochain cycle")
            lignes = self.agregateur.extraire(tout=tout)
            try:
                self.stockage.ecrire(lignes, dict(self.agregateur.noms))
            except sqlite3.Error:
                log.exception("écriture SQLite impossible, nouvel essai au prochain cycle")
                self.agregateur.remettre(lignes)
                return 0
            self.derniere_ecriture = self.horloge()
            self.stockage.menage(self.cfg["stockage"]["conservation_minutes_jours"], self.horloge())
            return len(lignes)

    # -- noms des voies ---------------------------------------------------------
    def noms(self) -> dict[tuple[str, int], dict]:
        """Nom de chaque voie : celui choisi dans le site, sinon celui du boîtier."""
        res: dict[tuple[str, int], dict] = {}
        for r in self.stockage.lire("SELECT * FROM voies", ()):
            res[(r["appareil"], r["voie"])] = {"boitier": r["nom"], "perso": None}
        with self.agregateur.verrou:
            recus = dict(self.agregateur.noms)
        for cle, nom in recus.items():
            res.setdefault(cle, {"boitier": None, "perso": None})["boitier"] = nom
        for r in self.stockage.lire("SELECT * FROM voies_perso", ()):
            res.setdefault((r["appareil"], r["voie"]), {"boitier": None, "perso": None})["perso"] = r["nom"]
        for d in res.values():
            d["nom"] = d["perso"] or d["boitier"]
        return res

    def api_voies(self) -> dict:
        return {"voies": [{"appareil": a, "voie": v, **d} for (a, v), d in sorted(self.noms().items())]}

    def api_renommer(self, corps: dict) -> dict:
        appareil = str(corps["appareil"])[:32]
        voie = int(corps["voie"])
        nom = str(corps.get("nom") or "").strip()[:32]
        if not appareil or not 1 <= voie <= 64:
            raise ValueError("appareil ou voie invalide")
        self.stockage.renommer(appareil, voie, nom)
        return self.api_voies()

    # -- réponses de l'API ----------------------------------------------------
    def api_live(self) -> dict:
        noms = {f"{a}/{v}": d["nom"] for (a, v), d in self.noms().items()}
        return {"maintenant": self.horloge(), "appareils": self.agregateur.instantane(), "noms": noms}

    def api_sante(self) -> dict:
        return {"version": VERSION, "demarre_a": self.demarre_a,
                "derniere_ecriture": self.derniere_ecriture,
                "messages": self.agregateur.nb_messages, "rejets": self.agregateur.nb_rejets,
                "minutes_en_memoire": len(self.agregateur.minutes)}

    def api_minutes(self, q: dict) -> dict:
        maintenant = self.horloge()
        depuis = int(q.get("depuis", [maintenant - 86400])[0])
        jusqua = int(q.get("jusqua", [maintenant + 60])[0])
        appareil = q.get("appareil", [None])[0]
        voie = q.get("voie", [None])[0]
        sql = "SELECT * FROM mesures_minute WHERE ts >= ? AND ts < ?"
        params: list = [depuis, jusqua]
        if appareil:
            sql += " AND appareil = ?"; params.append(appareil)
        if voie:
            sql += " AND voie = ?"; params.append(int(voie))
        sql += " ORDER BY appareil, voie, ts"
        cols = ("appareil", "voie", "ts", "p_moy", "p_max", "i_moy", "v_moy", "wh", "n")
        lignes = [dict(r) for r in self.stockage.lire(sql, tuple(params))]
        # ajoute les minutes encore en mémoire (pas encore écrites sur la SD)
        for t in self.agregateur.minutes_en_attente():
            d = dict(zip(cols, t))
            if depuis <= d["ts"] < jusqua and (not appareil or d["appareil"] == appareil) \
                    and (not voie or d["voie"] == int(voie)):
                d["en_memoire"] = True
                lignes.append(d)
        lignes.sort(key=lambda d: (d["appareil"], d["voie"], d["ts"]))
        return {"minutes": lignes}

    def api_jours(self, q: dict) -> dict:
        depuis = q.get("depuis", [(datetime.now(self.tarif.tz) - timedelta(days=31)).strftime("%Y-%m-%d")])[0]
        jusqua = q.get("jusqua", ["9999-12-31"])[0]
        _verifier_date(depuis)
        _verifier_date(jusqua)
        sql = """SELECT * FROM energie_jour
                 WHERE jour >= ? AND jour <= ? ORDER BY jour, appareil, voie"""
        noms = self.noms()
        jours = [dict(r) for r in self.stockage.lire(sql, (depuis, jusqua))]
        for j in jours:
            j["nom"] = noms.get((j["appareil"], j["voie"]), {}).get("nom")
        return {"jours": jours, "note": "énergie des 5 dernières minutes pas encore incluse"}

    def api_heures(self, q: dict) -> dict:
        """Énergie et puissance heure par heure (heure locale) pour un jour, par voie.

        Calculé à partir des mesures minute, y compris celles encore en mémoire,
        avec la séparation heures pleines / heures creuses minute par minute.
        """
        tz = self.tarif.tz
        jour = q.get("jour", [datetime.fromtimestamp(self.horloge(), tz).strftime("%Y-%m-%d")])[0]
        d = _verifier_date(jour)
        debut = int(datetime(d.year, d.month, d.day, tzinfo=tz).timestamp())
        lendemain = d + timedelta(days=1)
        fin = int(datetime(lendemain.year, lendemain.month, lendemain.day, tzinfo=tz).timestamp())
        minutes = self.api_minutes({"depuis": [str(debut)], "jusqua": [str(fin)],
                                    **{k: q[k] for k in ("appareil", "voie") if k in q}})["minutes"]
        noms = {cle: d["nom"] for cle, d in self.noms().items()}
        heures: dict[tuple[str, int, int], dict] = {}
        for m in minutes:
            local = self.tarif.local(m["ts"])
            ts_h = int(local.replace(minute=0, second=0, microsecond=0).timestamp())
            h = heures.setdefault((m["appareil"], m["voie"], ts_h), {
                "appareil": m["appareil"], "voie": m["voie"], "ts": ts_h,
                "heure": local.strftime("%H:00"), "wh_hp": 0.0, "wh_hc": 0.0,
                "somme_p": 0.0, "n": 0, "p_max": float("-inf"), "minutes": 0})
            h["wh_hc" if self.tarif.est_creuse(m["ts"]) else "wh_hp"] += m["wh"] or 0.0
            h["somme_p"] += (m["p_moy"] or 0.0) * (m["n"] or 1)
            h["n"] += m["n"] or 1
            h["p_max"] = max(h["p_max"], m["p_max"] if m["p_max"] is not None else float("-inf"))
            h["minutes"] += 1
        lignes = []
        for cle in sorted(heures):
            h = heures[cle]
            h["p_moy"] = h.pop("somme_p") / h.pop("n")
            if h["p_max"] == float("-inf"):
                h["p_max"] = None
            h["nom"] = noms.get((h["appareil"], h["voie"]))
            lignes.append(h)
        return {"jour": jour, "debut": debut, "fin": fin, "heures": lignes}

    def api_courant(self, q: dict) -> dict:
        return self.detecteur.courant(q.get("capteur", [None])[0])

    def api_courant_minutes(self, q: dict) -> dict:
        maintenant = self.horloge()
        return self.detecteur.courant_minutes(q.get("capteur", [None])[0],
                                              int(q.get("depuis", [maintenant - 86400])[0]),
                                              int(q.get("jusqua", [maintenant + 60])[0]))

    def api_courbe(self, q: dict) -> dict:
        return self.detecteur.courbe(q.get("capteur", [""])[0], int(q.get("duree", [300])[0]))

    def api_tarif(self) -> dict:
        t = self.cfg["tarif"]
        return {"fuseau": t["fuseau"], "heures_creuses": t["heures_creuses"],
                "prix_kwh_hp": float(t.get("prix_kwh_hp", 0) or 0),
                "prix_kwh_hc": float(t.get("prix_kwh_hc", 0) or 0)}


def _verifier_date(texte: str):
    """Refuse tout ce qui n'est pas une date AAAA-MM-JJ (ValueError -> réponse 400)."""
    return datetime.strptime(texte, "%Y-%m-%d").date()


def dossier_site(cfg: dict) -> Path:
    return Path(cfg["api"].get("site") or Path(__file__).resolve().parent / "site")


def fabriquer_handler(service: Service):
    racine_site = dossier_site(service.cfg).resolve()

    class Handler(BaseHTTPRequestHandler):
        server_version = f"capteur-collecteur/{VERSION}"

        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            q = parse_qs(url.query)
            routes = {
                "/api/live": lambda: service.api_live(),
                "/api/sante": lambda: service.api_sante(),
                "/api/minutes": lambda: service.api_minutes(q),
                "/api/jours": lambda: service.api_jours(q),
                "/api/heures": lambda: service.api_heures(q),
                "/api/tarif": lambda: service.api_tarif(),
                "/api/voies": lambda: service.api_voies(),
                "/api/courant": lambda: service.api_courant(q),
                "/api/courant/minutes": lambda: service.api_courant_minutes(q),
                "/api/courbe": lambda: service.api_courbe(q),
                "/api/equipements": lambda: service.detecteur.resume(),
            }
            if not url.path.startswith("/api/"):
                self._fichier(url.path)
                return
            if url.path not in routes:
                self._repondre(404, {"erreur": "inconnu", "routes": sorted(routes)})
                return
            try:
                self._repondre(200, routes[url.path]())
            except (ValueError, sqlite3.Error) as e:
                self._repondre(400, {"erreur": str(e)})

        def do_POST(self):  # noqa: N802
            """Écritures possibles : noms des voies, équipements, étalonnage, corrections (JSON)."""
            routes = {
                "/api/voies": service.api_renommer,
                "/api/equipements": service.detecteur.agir_equipement,
                "/api/etalonnage": service.detecteur.agir_etalonnage,
                "/api/nouveaux": service.detecteur.agir_nouveau,
                "/api/evenements": service.detecteur.corriger,
            }
            action = routes.get(urlparse(self.path).path)
            if action is None:
                self._repondre(404, {"erreur": "inconnu"})
                return
            # exiger du JSON : une page web d'un autre site ne peut pas l'envoyer sans
            # autorisation préalable (CORS), que ce serveur ne donne jamais pour POST.
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                self._repondre(415, {"erreur": "JSON attendu"})
                return
            try:
                taille = int(self.headers.get("Content-Length", 0))
                if taille > 4096:
                    raise ValueError("requête trop grosse")
                corps = json.loads(self.rfile.read(taille) or b"{}")
                self._repondre(200, action(corps))
            except (ValueError, KeyError, TypeError, sqlite3.Error) as e:
                self._repondre(400, {"erreur": str(e)})

        def _fichier(self, chemin: str):
            """Sert le site statique (lecture seule, jamais hors du dossier site/)."""
            relatif = chemin.lstrip("/") or "index.html"
            cible = (racine_site / relatif).resolve()
            if cible.is_dir():
                if not chemin.endswith("/"):
                    # /app -> /app/ : sinon les liens relatifs de la page pointent au mauvais endroit
                    self.send_response(301)
                    self.send_header("Location", "/" + relatif.strip("/") + "/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                cible = cible / "index.html"
            if racine_site not in cible.parents or not cible.is_file():
                self._repondre(404, {"erreur": "introuvable"})
                return
            data = cible.read_bytes()
            type_mime = mimetypes.guess_type(cible.name)[0] or "application/octet-stream"
            if type_mime.startswith("text/") or type_mime.endswith("javascript"):
                type_mime += "; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", type_mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def _repondre(self, code: int, corps: dict):
            data = json.dumps(corps, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):   # pas de journal par requête (limite les écritures)
            pass

    return Handler


# ---------------------------------------------------------------------------
#  Programme principal
# ---------------------------------------------------------------------------
def demarrer_mqtt(cfg: dict, service: Service):
    import paho.mqtt.client as mqtt

    prefixe = cfg["mqtt"]["prefixe"]
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="collecteur-capteur")
    if cfg["mqtt"]["utilisateur"]:
        client.username_pw_set(cfg["mqtt"]["utilisateur"], cfg["mqtt"]["mot_de_passe"])

    def on_connect(cl, _ud, _flags, rc, _props):
        if rc == 0:
            log.info("connecté au broker MQTT")
            cl.subscribe([(f"{prefixe}/+/mesures", 0), (f"{prefixe}/+/etat", 0),
                          (f"{prefixe}/+/rapide", 0)])
        else:
            log.error("connexion MQTT refusée : %s", rc)

    def on_message(_cl, _ud, msg):
        service.recevoir(msg.topic, msg.payload)

    client.on_connect = on_connect
    client.on_message = on_message
    client.reconnect_delay_set(1, 60)
    client.connect_async(cfg["mqtt"]["hote"], int(cfg["mqtt"]["port"]))
    client.loop_start()
    return client


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-c", "--config", help="fichier TOML (voir config.example.toml)")
    ap.add_argument("-v", "--verbeux", action="store_true")
    ap.add_argument("--sans-mqtt", action="store_true",
                    help="ne pas se connecter au broker (consulter une base existante, démo)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbeux else logging.INFO,
                        format="%(levelname)s %(message)s")
    cfg = charger_config(args.config)
    service = Service(cfg)

    client = None
    if not args.sans_mqtt:
        client = demarrer_mqtt(cfg, service)

    serveur = None
    if cfg["api"]["active"]:
        serveur = ThreadingHTTPServer((cfg["api"]["adresse"], int(cfg["api"]["port"])),
                                      fabriquer_handler(service))
        threading.Thread(target=serveur.serve_forever, daemon=True).start()
        log.info("site et API sur http://%s:%s/", cfg["api"]["adresse"], cfg["api"]["port"])

    arret = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: arret.set())
    signal.signal(signal.SIGINT, lambda *_: arret.set())
    periode = int(cfg["stockage"]["ecriture_toutes_s"])
    log.info("collecteur %s démarré, écriture SD toutes les %d s dans %s",
             VERSION, periode, cfg["stockage"]["base"])

    def suivre_pac():
        while not arret.wait(1):
            try:
                service.relever_pac()
            except Exception:                               # ne doit jamais arrêter le suivi
                log.exception("relevé de la pompe à chaleur impossible")

    threading.Thread(target=suivre_pac, daemon=True).start()
    while not arret.wait(periode):
        n = service.vider()
        log.debug("%d minutes écrites", n)

    log.info("arrêt : écriture des données en mémoire")
    if client:
        client.loop_stop()
        client.disconnect()
    if serveur:
        serveur.shutdown()
    service.vider(tout=True)


if __name__ == "__main__":
    main()
