// Service cloud du capteur de courant (version sans Raspberry), pour Cloudflare Workers + D1.
//
//  POST /api/mesures      reçoit les messages du boîtier (HTTPS, clé propre au boîtier)
//  GET  /api/...          mêmes routes que le collecteur du Raspberry : le site et l'appli
//                         « Ma conso » fonctionnent sans changement
//  le reste               site et appli (fichiers statiques de collecteur/site)
//
//  Accès : le site, l'appli et l'API de lecture sont protégés par Cloudflare Access
//  (connexion par code reçu par e-mail). Le Worker vérifie en plus le jeton Access :
//  sans réglage ACCESS_EQUIPE / ACCESS_AUD, l'API refuse de répondre.
import {
  ErreurRequete, Tarif, local, minuitLocal, lendemain, decalerJours, verifierDate,
  traiterMessage, lireCles, boitierAutorise, verifierJetonAccess,
} from "./logique.js";

const VERSION = "cloud-0.1.0";
const TAILLE_MAX = 4096;
const HORS_LIGNE_APRES_S = 180;   // boîtier considéré hors ligne sans message depuis 3 min

function json(code, corps) {
  return new Response(JSON.stringify(corps), {
    status: code,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
    },
  });
}

export default {
  async fetch(req, env, ctx) {
    const url = new URL(req.url);
    try {
      if (url.pathname === "/api/mesures") {
        if (req.method !== "POST") return json(405, { erreur: "POST attendu" });
        return await recevoir(req, env);
      }
      if (url.pathname.startsWith("/api/")) {
        const refus = await controlerAcces(req, env);
        if (refus) return refus;
        return await routerApi(req, env, url);
      }
      return env.ASSETS.fetch(req);
    } catch (e) {
      if (e instanceof ErreurRequete) return json(400, { erreur: e.message });
      console.error("erreur interne", e && e.stack ? e.stack : e);
      return json(500, { erreur: "erreur interne" });
    }
  },

  async scheduled(_evt, env, ctx) {
    ctx.waitUntil(menage(env, Date.now() / 1000));
  },
};

// ---------------------------------------------------------------------------
//  Lecture du corps JSON (taille limitée)
// ---------------------------------------------------------------------------
async function lireJson(req) {
  if (!(req.headers.get("content-type") || "").startsWith("application/json")) {
    throw new ErreurRequete("JSON attendu (Content-Type: application/json)");
  }
  const texte = await req.text();
  if (texte.length > TAILLE_MAX) throw new ErreurRequete("requête trop grosse");
  try {
    return JSON.parse(texte || "{}");
  } catch {
    throw new ErreurRequete("JSON illisible");
  }
}

// ---------------------------------------------------------------------------
//  Réception des mesures du boîtier
// ---------------------------------------------------------------------------
async function recevoir(req, env) {
  const appareil = await boitierAutorise(req.headers.get("authorization"), lireCles(env.CLES_BOITIERS));
  if (!appareil) return json(401, { erreur: "clé du boîtier absente ou refusée" });
  const msg = await lireJson(req);
  if (msg.id != null && String(msg.id) !== appareil) {
    return json(403, { erreur: "l'identifiant du message ne correspond pas à la clé" });
  }
  const maintenant = Date.now() / 1000;
  const tarif = Tarif.depuisEnv(env);
  const ligne = await env.DB.prepare("SELECT boot, wh, derniere FROM appareils WHERE appareil = ?")
    .bind(appareil).first();
  const etat = ligne ? { boot: ligne.boot, wh: JSON.parse(ligne.wh || "{}") } : null;
  const r = traiterMessage(msg, etat, maintenant);

  const ordres = [];
  for (const m of r.minutes) {
    ordres.push(env.DB.prepare(
      `INSERT INTO mesures_minute VALUES (?,?,?,?,?,?,?,?,1)
       ON CONFLICT(appareil, voie, ts) DO UPDATE SET
         p_moy = (p_moy*n + excluded.p_moy) / (n + 1),
         p_max = max(p_max, excluded.p_max),
         i_moy = (i_moy*n + excluded.i_moy) / (n + 1),
         v_moy = (v_moy*n + excluded.v_moy) / (n + 1),
         wh = wh + excluded.wh,
         n = n + 1`)
      .bind(appareil, m.voie, m.ts, m.p, m.p, m.i, m.v, m.wh));
    if (m.wh > 0) {
      const creuse = tarif.estCreuse(m.ts);
      ordres.push(env.DB.prepare(
        `INSERT INTO energie_jour VALUES (?,?,?,?,?)
         ON CONFLICT(appareil, voie, jour) DO UPDATE SET
           wh_hp = wh_hp + excluded.wh_hp, wh_hc = wh_hc + excluded.wh_hc`)
        .bind(appareil, m.voie, tarif.jour(m.ts), creuse ? 0 : m.wh, creuse ? m.wh : 0));
    }
  }
  // noms des voies : écrits seulement s'ils ont changé (économise les écritures)
  const anciensNoms = {};
  try {
    for (const v of (JSON.parse(ligne && ligne.derniere || "{}").voies || [])) anciensNoms[v.n] = v.nom;
  } catch { /* ancien message illisible : on réécrit les noms */ }
  for (const [voie, nom] of Object.entries(r.noms)) {
    if (!ligne || anciensNoms[voie] !== nom) {
      ordres.push(env.DB.prepare(
        "INSERT INTO voies VALUES (?,?,?) ON CONFLICT(appareil, voie) DO UPDATE SET nom = excluded.nom")
        .bind(appareil, Number(voie), nom));
    }
  }
  ordres.push(env.DB.prepare(
    `INSERT INTO appareils VALUES (?,?,?,?,?)
     ON CONFLICT(appareil) DO UPDATE SET
       boot = excluded.boot, wh = excluded.wh, derniere = excluded.derniere, recu_a = excluded.recu_a`)
    .bind(appareil, r.boot, JSON.stringify(r.wh), JSON.stringify(msg), maintenant));
  await env.DB.batch(ordres);   // une seule transaction
  return json(200, { ok: true, voies: r.minutes.length, rejets: r.rejets });
}

// ---------------------------------------------------------------------------
//  Contrôle d'accès de l'API de lecture
// ---------------------------------------------------------------------------
let clesAccess = { equipe: null, jwks: null, lues_a: 0 };

async function controlerAcces(req, env) {
  if (env.AUTH_LOCALE === "1") {
    // essai sur le PC uniquement (fichier .dev.vars, jamais envoyé chez Cloudflare)
    const hote = new URL(req.url).hostname;
    if (hote === "localhost" || hote === "127.0.0.1") return null;
    return json(403, { erreur: "AUTH_LOCALE n'est permis qu'en local" });
  }
  const equipe = String(env.ACCESS_EQUIPE || "").trim(), aud = String(env.ACCESS_AUD || "").trim();
  if (!equipe || !aud) {
    return json(503, { erreur: "accès non configuré : régler ACCESS_EQUIPE et ACCESS_AUD (README, partie 5)" });
  }
  const jeton = req.headers.get("cf-access-jwt-assertion");
  if (!jeton) return json(401, { erreur: "connexion requise (Cloudflare Access)" });
  const maintenant = Date.now() / 1000;
  try {
    if (clesAccess.equipe !== equipe || maintenant - clesAccess.lues_a > 3600) {
      const r = await fetch(`https://${equipe}.cloudflareaccess.com/cdn-cgi/access/certs`);
      if (!r.ok) throw new Error(`clés Access illisibles (${r.status})`);
      clesAccess = { equipe, jwks: await r.json(), lues_a: maintenant };
    }
    try {
      await verifierJetonAccess(jeton, clesAccess.jwks, { equipe, aud, maintenant });
    } catch (e) {
      if (e.message !== "clé inconnue") throw e;
      clesAccess.lues_a = 0;   // clés renouvelées par Cloudflare : relire une fois
      const r = await fetch(`https://${equipe}.cloudflareaccess.com/cdn-cgi/access/certs`);
      clesAccess = { equipe, jwks: await r.json(), lues_a: maintenant };
      await verifierJetonAccess(jeton, clesAccess.jwks, { equipe, aud, maintenant });
    }
    return null;
  } catch (e) {
    return json(403, { erreur: `accès refusé : ${e.message}` });
  }
}

// ---------------------------------------------------------------------------
//  API de lecture (mêmes réponses que le collecteur Python)
// ---------------------------------------------------------------------------
async function routerApi(req, env, url) {
  const q = url.searchParams;
  const routesGet = {
    "/api/live": () => apiLive(env),
    "/api/sante": () => apiSante(env),
    "/api/minutes": () => apiMinutes(env, q),
    "/api/jours": () => apiJours(env, q),
    "/api/heures": () => apiHeures(env, q),
    "/api/tarif": () => apiTarif(env),
    "/api/voies": () => apiVoies(env),
    "/api/export": () => apiExport(env, q),
  };
  const routesPost = {
    "/api/voies": async () => apiRenommer(env, await lireJson(req)),
    "/api/effacer": async () => apiEffacer(env, await lireJson(req)),
  };
  const routes = req.method === "POST" ? routesPost : req.method === "GET" ? routesGet : {};
  if (!routes[url.pathname]) {
    return json(404, { erreur: "inconnu", routes: Object.keys(routesGet).concat(Object.keys(routesPost)) });
  }
  return json(200, await routes[url.pathname]());
}

async function tout(env, sql, ...params) {
  const r = await env.DB.prepare(sql).bind(...params).all();
  return r.results || [];
}

async function noms(env) {
  const res = new Map();
  const cle = (a, v) => `${a}/${v}`;
  for (const r of await tout(env, "SELECT * FROM voies")) {
    res.set(cle(r.appareil, r.voie), { appareil: r.appareil, voie: r.voie, boitier: r.nom, perso: null });
  }
  for (const r of await tout(env, "SELECT * FROM voies_perso")) {
    const d = res.get(cle(r.appareil, r.voie)) || { appareil: r.appareil, voie: r.voie, boitier: null, perso: null };
    d.perso = r.nom;
    res.set(cle(r.appareil, r.voie), d);
  }
  for (const d of res.values()) d.nom = d.perso || d.boitier;
  return res;
}

async function apiVoies(env) {
  const liste = [...(await noms(env)).values()]
    .sort((x, y) => (x.appareil < y.appareil ? -1 : x.appareil > y.appareil ? 1 : x.voie - y.voie));
  return { voies: liste };
}

async function apiRenommer(env, corps) {
  const appareil = String(corps.appareil || "").slice(0, 32);
  const voie = parseInt(corps.voie, 10);
  const nom = String(corps.nom || "").trim().slice(0, 32);
  if (!appareil || !(voie >= 1 && voie <= 64)) throw new ErreurRequete("appareil ou voie invalide");
  if (nom) {
    await env.DB.prepare("INSERT INTO voies_perso VALUES (?,?,?) ON CONFLICT(appareil, voie) DO UPDATE SET nom = excluded.nom")
      .bind(appareil, voie, nom).run();
  } else {
    await env.DB.prepare("DELETE FROM voies_perso WHERE appareil = ? AND voie = ?").bind(appareil, voie).run();
  }
  return apiVoies(env);
}

async function apiLive(env) {
  const maintenant = Date.now() / 1000;
  const appareils = {};
  for (const r of await tout(env, "SELECT appareil, derniere, recu_a FROM appareils")) {
    let mesures = null;
    try { mesures = JSON.parse(r.derniere); } catch { /* ignoré */ }
    appareils[r.appareil] = {
      en_ligne: maintenant - r.recu_a <= HORS_LIGNE_APRES_S ? "en_ligne" : "hors_ligne",
      recu_a: r.recu_a,
      mesures,
    };
  }
  const n = {};
  for (const [cle, d] of await noms(env)) n[cle] = d.nom;
  return { maintenant, appareils, noms: n };
}

async function apiSante(env) {
  const r = await env.DB.prepare("SELECT count(*) AS n, max(recu_a) AS dernier FROM appareils").first();
  return { version: VERSION, appareils: r ? r.n : 0, dernier_message: r ? r.dernier : null, stockage: "Cloudflare D1" };
}

function entier(valeur, defaut) {
  if (valeur == null || valeur === "") return defaut;
  const n = Number(valeur);
  if (!Number.isFinite(n)) throw new ErreurRequete(`nombre invalide : ${String(valeur).slice(0, 20)}`);
  return Math.trunc(n);
}

async function lireMinutes(env, depuis, jusqua, appareil, voie) {
  let sql = "SELECT * FROM mesures_minute WHERE ts >= ? AND ts < ?";
  const params = [depuis, jusqua];
  if (appareil) { sql += " AND appareil = ?"; params.push(appareil); }
  if (voie) { sql += " AND voie = ?"; params.push(voie); }
  sql += " ORDER BY appareil, voie, ts";
  return tout(env, sql, ...params);
}

async function apiMinutes(env, q) {
  const maintenant = Date.now() / 1000;
  const depuis = entier(q.get("depuis"), Math.floor(maintenant - 86400));
  const jusqua = entier(q.get("jusqua"), Math.floor(maintenant + 60));
  return { minutes: await lireMinutes(env, depuis, jusqua, q.get("appareil"), entier(q.get("voie"), null)) };
}

async function apiJours(env, q) {
  const tarif = Tarif.depuisEnv(env);
  const aujourdhui = local(Date.now() / 1000, tarif.fuseau).date;
  const depuis = verifierDate(q.get("depuis") || decalerJours(aujourdhui, -31));
  const jusqua = verifierDate(q.get("jusqua") || "9999-12-31");
  const n = await noms(env);
  const jours = await tout(env,
    "SELECT * FROM energie_jour WHERE jour >= ? AND jour <= ? ORDER BY jour, appareil, voie", depuis, jusqua);
  for (const j of jours) j.nom = (n.get(`${j.appareil}/${j.voie}`) || {}).nom || null;
  return { jours, note: "énergie à jour à chaque message du boîtier" };
}

async function apiHeures(env, q) {
  const tarif = Tarif.depuisEnv(env);
  const jour = verifierDate(q.get("jour") || local(Date.now() / 1000, tarif.fuseau).date);
  const debut = minuitLocal(jour, tarif.fuseau);
  const fin = minuitLocal(lendemain(jour), tarif.fuseau);
  const minutes = await lireMinutes(env, debut, fin, q.get("appareil"), entier(q.get("voie"), null));
  const n = await noms(env);
  const heures = new Map();
  for (const m of minutes) {
    const l = local(m.ts, tarif.fuseau);
    const tsH = m.ts - l.minute * 60 - l.seconde;
    const cle = `${m.appareil}\u0000${String(m.voie).padStart(3, "0")}\u0000${tsH}`;
    let h = heures.get(cle);
    if (!h) {
      h = { appareil: m.appareil, voie: m.voie, ts: tsH, heure: `${String(l.heure).padStart(2, "0")}:00`,
        wh_hp: 0, wh_hc: 0, somme_p: 0, n: 0, p_max: null, minutes: 0 };
      heures.set(cle, h);
    }
    h[tarif.estCreuse(m.ts) ? "wh_hc" : "wh_hp"] += m.wh || 0;
    h.somme_p += (m.p_moy || 0) * (m.n || 1);
    h.n += m.n || 1;
    if (m.p_max != null) h.p_max = h.p_max == null ? m.p_max : Math.max(h.p_max, m.p_max);
    h.minutes += 1;
  }
  const lignes = [...heures.keys()].sort().map((cle) => {
    const h = heures.get(cle);
    h.p_moy = h.somme_p / h.n;
    delete h.somme_p; delete h.n;
    h.nom = (n.get(`${h.appareil}/${h.voie}`) || {}).nom || null;
    return h;
  });
  return { jour, debut, fin, heures: lignes };
}

function apiTarif(env) {
  const t = Tarif.depuisEnv(env);
  return {
    fuseau: t.fuseau, heures_creuses: t.textes,
    prix_kwh_hp: Number(env.PRIX_KWH_HP) || 0, prix_kwh_hc: Number(env.PRIX_KWH_HC) || 0,
  };
}

// ---------------------------------------------------------------------------
//  RGPD : droit d'accès (export) et droit à l'effacement
// ---------------------------------------------------------------------------
async function apiExport(env, q) {
  const appareil = q.get("appareil");
  if (!appareil) throw new ErreurRequete("paramètre appareil attendu");
  const tables = ["appareils", "voies", "voies_perso", "energie_jour", "mesures_minute"];
  const res = { appareil, exporte_le: new Date().toISOString(), version: VERSION };
  for (const t of tables) res[t] = await tout(env, `SELECT * FROM ${t} WHERE appareil = ?`, appareil);
  return res;
}

async function apiEffacer(env, corps) {
  const appareil = String(corps.appareil || "");
  if (!appareil || corps.confirmation !== `EFFACER ${appareil}`) {
    throw new ErreurRequete(`pour tout effacer, envoyer {"appareil":"…","confirmation":"EFFACER <appareil>"}`);
  }
  const tables = ["mesures_minute", "energie_jour", "voies", "voies_perso", "appareils"];
  const r = await env.DB.batch(tables.map((t) => env.DB.prepare(`DELETE FROM ${t} WHERE appareil = ?`).bind(appareil)));
  return { efface: appareil, lignes: r.reduce((s, x) => s + ((x.meta && x.meta.changes) || 0), 0) };
}

// ---------------------------------------------------------------------------
//  Ménage quotidien (durées de conservation)
// ---------------------------------------------------------------------------
async function menage(env, maintenant) {
  const tarif = Tarif.depuisEnv(env);
  const jMinutes = entier(env.CONSERVATION_MINUTES_JOURS, 90);
  const jJours = entier(env.CONSERVATION_JOURS_JOURS, 400);
  const limiteJour = decalerJours(local(maintenant, tarif.fuseau).date, -jJours);
  await env.DB.batch([
    env.DB.prepare("DELETE FROM mesures_minute WHERE ts < ?").bind(Math.floor(maintenant - jMinutes * 86400)),
    env.DB.prepare("DELETE FROM energie_jour WHERE jour < ?").bind(limiteJour),
  ]);
}
