// Calculs sans dépendance (testés avec « node --test ») : heures creuses, heure locale,
// énergie à partir des cumuls de l'ESP32, vérification des clés et des jetons Access.

export class ErreurRequete extends Error {}

// ---------------------------------------------------------------------------
//  Heure locale et heures creuses (même règle que le collecteur Python)
// ---------------------------------------------------------------------------
const formats = new Map();
function format(fuseau) {
  if (!formats.has(fuseau)) {
    formats.set(fuseau, new Intl.DateTimeFormat("en-GB", {
      timeZone: fuseau, hourCycle: "h23",
      year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit",
    }));
  }
  return formats.get(fuseau);
}

/** Composantes locales d'un instant (secondes Unix). */
export function local(ts, fuseau) {
  const p = {};
  for (const { type, value } of format(fuseau).formatToParts(new Date(ts * 1000))) p[type] = value;
  return {
    annee: +p.year, mois: +p.month, jour: +p.day,
    heure: +p.hour, minute: +p.minute, seconde: +p.second,
    date: `${p.year}-${p.month}-${p.day}`,
  };
}

/** Décalage du fuseau à cet instant, en secondes (Paris : 3600 ou 7200). */
function decalage(ts, fuseau) {
  const l = local(ts, fuseau);
  return Date.UTC(l.annee, l.mois - 1, l.jour, l.heure, l.minute, l.seconde) / 1000 - Math.floor(ts);
}

/** Instant (secondes Unix) du minuit local d'une date AAAA-MM-JJ. */
export function minuitLocal(date, fuseau) {
  const [a, m, j] = verifierDate(date).split("-").map(Number);
  const naif = Date.UTC(a, m - 1, j) / 1000;
  let ts = naif - decalage(naif, fuseau);
  ts = naif - decalage(ts, fuseau);
  return ts;
}

export function lendemain(date) {
  const [a, m, j] = date.split("-").map(Number);
  return new Date(Date.UTC(a, m - 1, j + 1)).toISOString().slice(0, 10);
}

export function decalerJours(date, n) {
  const [a, m, j] = date.split("-").map(Number);
  return new Date(Date.UTC(a, m - 1, j + n)).toISOString().slice(0, 10);
}

export function verifierDate(texte) {
  if (typeof texte !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(texte)) {
    throw new ErreurRequete(`date invalide : ${String(texte).slice(0, 20)} (AAAA-MM-JJ attendu)`);
  }
  const d = new Date(texte + "T00:00:00Z");
  if (Number.isNaN(d.getTime()) || d.toISOString().slice(0, 10) !== texte) {
    throw new ErreurRequete(`date invalide : ${texte}`);
  }
  return texte;
}

export class Tarif {
  constructor(fuseau, plages) {
    this.fuseau = fuseau;
    this.textes = plages;
    this.plages = plages.map((p) => {
      const [debut, fin] = p.split("-").map((x) => {
        const [h, m] = x.trim().split(":").map(Number);
        return h * 60 + m;
      });
      return [debut, fin];
    });
  }

  static depuisEnv(env) {
    const plages = String(env.HEURES_CREUSES || "").split(",").map((s) => s.trim()).filter(Boolean);
    return new Tarif(env.FUSEAU || "Europe/Paris", plages);
  }

  estCreuse(ts) {
    const l = local(ts, this.fuseau);
    const m = l.heure * 60 + l.minute;
    return this.plages.some(([d, f]) => (d <= f ? d <= m && m < f : m >= d || m < f));
  }

  jour(ts) {
    return local(ts, this.fuseau).date;
  }
}

// ---------------------------------------------------------------------------
//  Message de l'ESP32 -> lignes à écrire
// ---------------------------------------------------------------------------
/**
 * Lit un message du boîtier (même JSON qu'en MQTT) et calcule l'énergie de
 * l'intervalle à partir des cumuls, comme le collecteur Python :
 *  - pas de référence connue (premier message) : 0, on n'invente rien ;
 *  - nouveau démarrage de l'ESP32 : le cumul repart de 0, énergie = cumul reçu ;
 *  - sinon : différence des cumuls (0 si le cumul a reculé).
 * @param {object} msg     message reçu
 * @param {object|null} etat  {boot, wh: {voie: cumul}} ou null
 * @param {number} maintenant secondes Unix
 */
export function traiterMessage(msg, etat, maintenant) {
  if (!msg || typeof msg !== "object" || !Array.isArray(msg.voies) || msg.voies.length > 16) {
    throw new ErreurRequete("message illisible : « voies » attendu");
  }
  const boot = Number(msg.boot);
  if (!Number.isFinite(boot)) throw new ErreurRequete("message illisible : « boot » attendu");
  const tsMin = Math.floor(maintenant / 60) * 60;
  const connu = etat && etat.boot != null;
  const nouveauBoot = connu && Number(etat.boot) !== boot;
  const ancienWh = (etat && etat.wh) || {};
  const v = Number(msg.v) || 0;
  const minutes = [], noms = {}, wh = {};
  let rejets = 0;
  for (const voie of msg.voies) {
    const n = parseInt(voie && voie.n, 10);
    const p = Number(voie && voie.p), i = Number(voie && voie.i), cumul = Number(voie && voie.wh);
    if (!(n >= 1 && n <= 64) || ![p, i, cumul].every(Number.isFinite)) { rejets++; continue; }
    if (voie.nom != null) noms[n] = String(voie.nom).slice(0, 32);
    const precedent = ancienWh[n];
    let delta = 0;
    if (!connu) delta = 0;
    else if (nouveauBoot) delta = Math.max(cumul, 0);
    else if (precedent != null && cumul >= precedent) delta = cumul - precedent;
    wh[n] = cumul;
    minutes.push({ voie: n, ts: tsMin, p, i, v, wh: delta });
  }
  return { boot, minutes, noms, wh, rejets };
}

// ---------------------------------------------------------------------------
//  Clés des boîtiers : secret CLES_BOITIERS = "proto1:cle1,ami1:cle2"
// ---------------------------------------------------------------------------
export function lireCles(texte) {
  const cles = new Map();
  for (const morceau of String(texte || "").split(",")) {
    const k = morceau.indexOf(":");
    if (k <= 0) continue;
    const id = morceau.slice(0, k).trim(), cle = morceau.slice(k + 1).trim();
    if (id && cle.length >= 16) cles.set(id, cle);
  }
  return cles;
}

async function empreinte(texte) {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(texte)));
}

/** Comparaison en temps constant (empreintes SHA-256 de même longueur). */
export async function egalSur(a, b) {
  const [x, y] = await Promise.all([empreinte(a), empreinte(b)]);
  let diff = 0;
  for (let k = 0; k < x.length; k++) diff |= x[k] ^ y[k];
  return diff === 0;
}

/** Renvoie l'identifiant du boîtier si la clé « Bearer » est bonne, sinon null. */
export async function boitierAutorise(entete, cles) {
  const m = /^Bearer\s+(\S+)$/.exec(entete || "");
  if (!m) return null;
  let trouve = null;
  for (const [id, cle] of cles) {
    if (await egalSur(m[1], cle)) trouve = id;   // pas d'arrêt anticipé
  }
  return trouve;
}

// ---------------------------------------------------------------------------
//  Jeton Cloudflare Access (en-tête Cf-Access-Jwt-Assertion), vérifié en plus
//  de la protection d'Access elle-même : si Access était mal réglé, l'API
//  refuserait quand même de répondre.
// ---------------------------------------------------------------------------
function b64url(texte) {
  const b = atob(texte.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((texte.length + 3) % 4));
  return Uint8Array.from(b, (c) => c.charCodeAt(0));
}

/**
 * @param {string} jeton  JWT reçu
 * @param {{keys: object[]}} jwks  clés publiques de l'équipe Access
 * @param {{equipe: string, aud: string, maintenant: number}} attendu
 * @returns {Promise<object>} contenu du jeton (lève une erreur si invalide)
 */
export async function verifierJetonAccess(jeton, jwks, attendu) {
  const morceaux = String(jeton || "").split(".");
  if (morceaux.length !== 3) throw new Error("jeton absent ou mal formé");
  const entete = JSON.parse(new TextDecoder().decode(b64url(morceaux[0])));
  const contenu = JSON.parse(new TextDecoder().decode(b64url(morceaux[1])));
  if (entete.alg !== "RS256") throw new Error("algorithme refusé");
  const jwk = (jwks.keys || []).find((k) => k.kid === entete.kid);
  if (!jwk) throw new Error("clé inconnue");
  const cle = await crypto.subtle.importKey("jwk", jwk, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"]);
  const ok = await crypto.subtle.verify("RSASSA-PKCS1-v1_5", cle, b64url(morceaux[2]),
    new TextEncoder().encode(`${morceaux[0]}.${morceaux[1]}`));
  if (!ok) throw new Error("signature invalide");
  const auds = Array.isArray(contenu.aud) ? contenu.aud : [contenu.aud];
  if (!auds.includes(attendu.aud)) throw new Error("audience refusée");
  if (contenu.iss !== `https://${attendu.equipe}.cloudflareaccess.com`) throw new Error("émetteur refusé");
  if (!(contenu.exp > attendu.maintenant)) throw new Error("jeton expiré");
  if (contenu.nbf && contenu.nbf > attendu.maintenant + 60) throw new Error("jeton pas encore valable");
  return contenu;
}
