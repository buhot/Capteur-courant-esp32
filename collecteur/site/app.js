/* Site d'analyse de la consommation : lit l'API du collecteur (même serveur, port 8080).
   Aucune dépendance externe : graphiques dessinés en SVG. */
"use strict";

const SVG = "http://www.w3.org/2000/svg";
const etat = {
  appareil: localStorage.getItem("appareil") || "",
  appareils: [],
  voies: [],          // [{appareil, voie, nom, boitier, perso}]
  tarif: null,
  jour: null,         // AAAA-MM-JJ affiché dans la vue Journée
  periode: 30,
  minuteurDirect: null,
  minuteurVoyants: null,
};

// ---------------------------------------------------------------------------
//  Outils
// ---------------------------------------------------------------------------
const $ = (id) => document.getElementById(id);
const nf = (dec) => new Intl.NumberFormat("fr-FR", { minimumFractionDigits: dec, maximumFractionDigits: dec });
const f0 = nf(0), f1 = nf(1), f2 = nf(2);
const kwh = (wh) => (wh / 1000 < 10 ? f2 : f1).format(wh / 1000);
const euros = (v) => new Intl.NumberFormat("fr-FR", { style: "currency", currency: "EUR" }).format(v);
const couleur = (voie) => `var(--voie-${((voie - 1) % 8) + 1})`;

function el(tag, attrs = {}, ...enfants) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k === "style") e.style.cssText = v;
    else e.setAttribute(k, v);
  }
  for (const c of enfants) if (c != null) e.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return e;
}
function s(tag, attrs = {}, texte) {
  const e = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (texte != null) e.textContent = texte;
  return e;
}
const pastille = (voie) => el("span", { class: "pastille", style: `background:${couleur(voie)}` });

async function api(chemin, options) {
  const r = await fetch(chemin, options);
  const corps = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(corps.erreur || `${chemin} : erreur ${r.status}`);
  return corps;
}
function afficherErreur(e) {
  const p = $("erreur");
  if (!e) { p.hidden = true; return; }
  p.textContent = `Impossible de joindre le collecteur (${e.message}).`;
  p.hidden = false;
}

function nomVoie(voie) {
  const v = etat.voies.find((x) => x.appareil === etat.appareil && x.voie === voie);
  return (v && v.nom) || `Voie ${voie}`;
}
function voiesAppareil() {
  return etat.voies.filter((v) => v.appareil === etat.appareil).map((v) => v.voie).sort((a, b) => a - b);
}

// dates locales dans le fuseau du contrat
function fuseau() { return (etat.tarif && etat.tarif.fuseau) || "Europe/Paris"; }
function dateLocale(ts) {
  return new Intl.DateTimeFormat("en-CA", { timeZone: fuseau(), year: "numeric", month: "2-digit", day: "2-digit" })
    .format(new Date(ts * 1000));
}
function heureLocale(ts) {
  return new Intl.DateTimeFormat("fr-FR", { timeZone: fuseau(), hour: "2-digit", minute: "2-digit" })
    .format(new Date(ts * 1000));
}
function decalerJour(jour, n) {
  const d = new Date(jour + "T12:00:00Z");
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}
function libelleJour(jour, court) {
  const d = new Date(jour + "T12:00:00Z");
  return new Intl.DateTimeFormat("fr-FR", court ? { day: "numeric", month: "short", timeZone: "UTC" }
    : { weekday: "long", day: "numeric", month: "long", year: "numeric", timeZone: "UTC" }).format(d);
}
function estCreuse(ts) {
  const plages = (etat.tarif && etat.tarif.heures_creuses) || [];
  const [h, m] = heureLocale(ts).split(":").map(Number);
  const x = h * 60 + m;
  return plages.some((p) => {
    const [a, b] = p.split("-").map((t) => { const [hh, mm] = t.trim().split(":").map(Number); return hh * 60 + mm; });
    return a <= b ? a <= x && x < b : x >= a || x < b;
  });
}
function cout(whHp, whHc) {
  const t = etat.tarif;
  if (!t || !(t.prix_kwh_hp > 0 || t.prix_kwh_hc > 0)) return null;
  return (whHp / 1000) * t.prix_kwh_hp + (whHc / 1000) * t.prix_kwh_hc;
}

// ---------------------------------------------------------------------------
//  Infobulle commune
// ---------------------------------------------------------------------------
function montrerInfobulle(evt, titre, lignes) {
  const ib = $("infobulle");
  ib.replaceChildren(el("div", { class: "ib-titre" }, titre),
    ...lignes.map(([voie, libelle, valeur]) => el("div", { class: "ib-ligne" },
      el("span", {}, voie ? pastille(voie) : null, libelle), el("strong", {}, valeur))));
  ib.hidden = false;
  const marge = 14, l = ib.offsetWidth, h = ib.offsetHeight;
  let x = evt.clientX + marge, y = evt.clientY + marge;
  if (x + l > innerWidth) x = evt.clientX - l - marge;
  if (y + h > innerHeight) y = evt.clientY - h - marge;
  ib.style.left = `${Math.max(4, x)}px`;
  ib.style.top = `${Math.max(4, y)}px`;
}
function cacherInfobulle() { $("infobulle").hidden = true; }

function legende(conteneur, voies) {
  conteneur.replaceChildren(...(voies.length > 1
    ? voies.map((v) => el("span", {}, pastille(v), nomVoie(v))) : []));
}

// ---------------------------------------------------------------------------
//  Graphiques SVG
// ---------------------------------------------------------------------------
function echelleNette(max) {
  if (!(max > 0)) return { max: 1, pas: 0.25 };
  const brut = max / 4, p10 = 10 ** Math.floor(Math.log10(brut));
  const pas = [1, 2, 2.5, 5, 10].map((k) => k * p10).find((k) => k >= brut);
  return { max: Math.ceil(max / pas) * pas, pas };
}

/* Barres empilées. cats : [{libelle, titre}], series : [{voie, valeurs[]}],
   bandes : [[x0, x1] en fraction de largeur] (heures creuses), fmt : valeur -> texte */
function barresEmpilees(conteneur, { cats, series, bandes = [], fmt, unite, pasEtiquette = 1 }) {
  conteneur.replaceChildren();
  const totaux = cats.map((_, i) => series.reduce((acc, se) => acc + (se.valeurs[i] || 0), 0));
  if (!cats.length || !totaux.some((t) => t > 0)) {
    conteneur.append(el("div", { class: "vide" }, "Pas de données pour cette période."));
    return;
  }
  const L = Math.max(320, conteneur.clientWidth || 800), H = 240;
  const g = { h: 8, d: 8, b: 24, gauche: 44 };
  const lp = L - g.gauche - g.d, hp = H - g.h - g.b;
  const { max, pas } = echelleNette(Math.max(...totaux));
  const y = (v) => g.h + hp - (v / max) * hp;
  const svg = s("svg", { viewBox: `0 0 ${L} ${H}`, role: "img", "aria-label": `graphique en barres, ${unite}` });
  for (const [a, b] of bandes) svg.append(s("rect", { class: "bande-hc", x: g.gauche + a * lp, y: g.h, width: (b - a) * lp, height: hp }));
  for (let v = 0; v <= max + 1e-9; v += pas) {
    svg.append(s("line", { class: v === 0 ? "axe" : "grille", x1: g.gauche, x2: L - g.d, y1: y(v), y2: y(v) }));
    svg.append(s("text", { x: g.gauche - 6, y: y(v) + 4, "text-anchor": "end" }, fmt(v)));
  }
  const pasX = lp / cats.length, lb = Math.max(2, Math.min(28, pasX - 2));
  cats.forEach((c, i) => {
    const x = g.gauche + i * pasX + (pasX - lb) / 2;
    let base = 0;
    const segs = series.filter((se) => (se.valeurs[i] || 0) > 0);
    segs.forEach((se, k) => {
      const v = se.valeurs[i];
      const y0 = y(base), y1 = y(base + v);
      const haut = Math.max(0, y0 - y1 - (k < segs.length - 1 ? 0 : 0));
      // 2 px d'écart entre segments (couleur de fond), extrémité haute arrondie
      const ecart = k > 0 ? 2 : 0;
      const hh = Math.max(0, haut - ecart);
      if (hh > 0) {
        const r = k === segs.length - 1 ? Math.min(4, hh, lb / 2) : 0;
        svg.append(s("path", { d: rectArrondiHaut(x, y1, lb, hh, r), fill: couleur(se.voie) }));
      }
      base += v;
    });
    if (i % pasEtiquette === 0) {
      svg.append(s("text", { x: x + lb / 2, y: H - 6, "text-anchor": "middle" }, c.libelle));
    }
    const zone = s("rect", { x: g.gauche + i * pasX, y: g.h, width: pasX, height: hp, fill: "transparent" });
    zone.addEventListener("mousemove", (e) => montrerInfobulle(e, c.titre,
      [...series.filter((se) => se.valeurs[i] > 0).reverse().map((se) => [se.voie, nomVoie(se.voie), `${fmt(se.valeurs[i])} ${unite}`]),
        [null, "Total", `${fmt(totaux[i])} ${unite}`], ...(c.extra || [])]));
    zone.addEventListener("mouseleave", cacherInfobulle);
    svg.append(zone);
  });
  conteneur.append(svg);
}
function rectArrondiHaut(x, y, l, h, r) {
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + l - r}Q${x + l},${y} ${x + l},${y + r}V${y + h}Z`;
}

/* Courbes. debut/fin en secondes Unix ; series : [{voie, points:[[ts, valeur]]}] */
function courbes(conteneur, { debut, fin, series, bandes = [], fmt, unite }) {
  conteneur.replaceChildren();
  if (!series.some((se) => se.points.length)) {
    conteneur.append(el("div", { class: "vide" }, "Pas de données pour cette période."));
    return;
  }
  const L = Math.max(320, conteneur.clientWidth || 800), H = 240;
  const g = { h: 8, d: 8, b: 24, gauche: 44 };
  const lp = L - g.gauche - g.d, hp = H - g.h - g.b;
  const maxV = Math.max(...series.flatMap((se) => se.points.map((p) => p[1])));
  const { max, pas } = echelleNette(maxV);
  const x = (ts) => g.gauche + ((ts - debut) / (fin - debut)) * lp;
  const y = (v) => g.h + hp - (v / max) * hp;
  const svg = s("svg", { viewBox: `0 0 ${L} ${H}`, role: "img", "aria-label": `courbe, ${unite}` });
  for (const [a, b] of bandes) svg.append(s("rect", { class: "bande-hc", x: g.gauche + a * lp, y: g.h, width: (b - a) * lp, height: hp }));
  for (let v = 0; v <= max + 1e-9; v += pas) {
    svg.append(s("line", { class: v === 0 ? "axe" : "grille", x1: g.gauche, x2: L - g.d, y1: y(v), y2: y(v) }));
    svg.append(s("text", { x: g.gauche - 6, y: y(v) + 4, "text-anchor": "end" }, fmt(v)));
  }
  for (let ts = debut; ts <= fin; ts += 3 * 3600) {
    svg.append(s("text", { x: x(ts), y: H - 6, "text-anchor": "middle" }, heureLocale(ts).slice(0, 2) + " h"));
  }
  for (const se of series) {
    let d = "", prec = null;
    for (const [ts, v] of se.points) {
      d += `${prec === null || ts - prec > 180 ? "M" : "L"}${x(ts).toFixed(1)},${y(v).toFixed(1)}`;
      prec = ts;
    }
    svg.append(s("path", { d, fill: "none", stroke: couleur(se.voie), "stroke-width": 2, "stroke-linejoin": "round" }));
  }
  const curseur = s("line", { class: "curseur", y1: g.h, y2: g.h + hp, visibility: "hidden" });
  svg.append(curseur);
  const zone = s("rect", { x: g.gauche, y: g.h, width: lp, height: hp, fill: "transparent" });
  zone.addEventListener("mousemove", (e) => {
    const r = svg.getBoundingClientRect();
    const px = ((e.clientX - r.left) / r.width) * L;
    const ts = debut + ((px - g.gauche) / lp) * (fin - debut);
    const lignes = [];
    let tsProche = null;
    for (const se of series) {
      const p = plusProche(se.points, ts);
      if (p && Math.abs(p[0] - ts) < 300) { lignes.push([se.voie, nomVoie(se.voie), `${fmt(p[1])} ${unite}`]); tsProche = p[0]; }
    }
    if (tsProche === null) { cacherInfobulle(); curseur.setAttribute("visibility", "hidden"); return; }
    curseur.setAttribute("x1", x(tsProche)); curseur.setAttribute("x2", x(tsProche));
    curseur.setAttribute("visibility", "visible");
    montrerInfobulle(e, heureLocale(tsProche) + (estCreuse(tsProche) ? " · heures creuses" : ""), lignes.reverse());
  });
  zone.addEventListener("mouseleave", () => { cacherInfobulle(); curseur.setAttribute("visibility", "hidden"); });
  svg.append(zone);
  conteneur.append(svg);
}
function plusProche(points, ts) {
  let lo = 0, hi = points.length - 1;
  if (hi < 0) return null;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (points[m][0] < ts) lo = m; else hi = m; }
  return Math.abs(points[lo][0] - ts) <= Math.abs(points[hi][0] - ts) ? points[lo] : points[hi];
}

/* Plages d'heures creuses d'un jour, en fractions [0..1] de la durée du jour */
function bandesCreuses(debut, fin) {
  const bandes = [];
  let ouverte = null;
  for (let ts = debut; ts < fin; ts += 900) {
    const hc = estCreuse(ts);
    if (hc && ouverte === null) ouverte = ts;
    if (!hc && ouverte !== null) { bandes.push([ouverte, ts]); ouverte = null; }
  }
  if (ouverte !== null) bandes.push([ouverte, fin]);
  return bandes.map(([a, b]) => [(a - debut) / (fin - debut), (b - debut) / (fin - debut)]);
}

function tuile(titre, valeur, unite, detail, voie) {
  return el("div", { class: "tuile" },
    el("div", { class: "titre" }, voie ? pastille(voie) : null, titre),
    el("div", { class: "valeur" }, valeur, unite ? el("small", {}, unite) : null),
    detail ? el("div", { class: "detail" }, detail) : null);
}

// ---------------------------------------------------------------------------
//  Vue « En direct »
// ---------------------------------------------------------------------------
async function vueDirect() {
  const live = await api("/api/live");
  const a = live.appareils[etat.appareil];
  const zone = $("tuiles-direct");
  if (!a || !a.mesures) {
    $("etat-boitier").textContent = "Aucun message reçu de ce boîtier depuis le démarrage du collecteur.";
    zone.replaceChildren(); $("note-direct").textContent = "";
    return;
  }
  const m = a.mesures, age = Math.round(live.maintenant - a.recu_a);
  const enRetard = age > 60;
  $("etat-boitier").replaceChildren("Boîtier ", el("strong", {}, etat.appareil), ` · ${a.en_ligne === "en_ligne" ? "en ligne" : a.en_ligne}`,
    ` · dernière mesure il y a ${age < 120 ? `${age} s` : `${Math.round(age / 60)} min`}`,
    m.rssi != null ? ` · Wi-Fi ${m.rssi} dBm` : "", m.fw ? ` · firmware ${m.fw}` : "");
  const total = m.voies.reduce((acc, v) => acc + (v.p || 0), 0);
  zone.replaceChildren(
    tuile("Total", f0.format(total), "W", `${m.v_mesuree ? "tension mesurée" : "tension estimée"} ${f1.format(m.v || 0)} V`),
    ...m.voies.map((v) => tuile(nomVoie(v.n), f0.format(v.p), "W",
      `${f2.format(v.i)} A${v.pf >= 0 ? ` · cos φ ${f2.format(v.pf)}` : ""}`, v.n)));
  $("note-direct").textContent = (enRetard ? "Attention : plus de message depuis plus d'une minute. " : "")
    + (m.v_mesuree ? "" : "Sans entrée tension, la puissance est estimée (230 V × courant). ")
    + "Mise à jour toutes les 10 secondes.";
}

// Voyants des appareils enregistrés (calcul fait par detecteur.py). Sans mesure récente, aucun ne reste allumé.
const ETATS = { marche: "En marche", arret: "Arrêté", pause: "En pause (cycle)", incertain: "Incertain", inconnu: "État inconnu" };
async function voyants() {
  let r;
  try { r = await api("/api/equipements", { cache: "no-store" }); } catch {
    document.querySelectorAll("#voyants li").forEach((li) => {
      li.firstChild.className = "voyant"; li.lastChild.textContent = ETATS.inconnu;
    });
    $("note-voyants").textContent = "Collecteur injoignable.";
    return;
  }
  const direct = new Set(r.capteurs.filter((c) => c.age <= 10).map((c) => c.id));
  const enDoute = new Set(r.doutes.flatMap((d) => d.candidats));
  const noms = new Map(r.equipements.map((e) => [e.id, e.nom]));
  const lignes = [
    ...r.doutes.map((d) => ({ nom: d.candidats.map((i) => noms.get(i)).filter(Boolean).join(" ou "),
      capteur: d.capteur, etat: "incertain", texte: "L'un des deux en marche", nb: d.candidats.length })),
    ...r.equipements.filter((e) => !(e.etat === "incertain" && enDoute.has(e.id))),
  ];
  $("carte-appareils").hidden = !lignes.length;
  $("voyants").replaceChildren(...lignes.map((e) => {
    const sur = direct.has(e.capteur);
    return el("li", {},
      el("span", { class: `voyant v-${sur ? e.etat : "inconnu"}` }),
      el("span", { class: "nom" }, e.nom),
      el("span", { class: "etat" }, !sur ? ETATS.inconnu : e.nb > 2 ? "L'un d'eux en marche" : e.texte || ETATS[e.etat]));
  }));
  $("note-voyants").textContent = lignes.every((e) => direct.has(e.capteur)) ? "" : "Le capteur ne répond plus.";
}

// ---------------------------------------------------------------------------
//  Vue « Journée »
// ---------------------------------------------------------------------------
async function vueJour() {
  if (!etat.jour) etat.jour = dateLocale(Date.now() / 1000);
  $("jour-date").value = etat.jour;
  const q = `jour=${etat.jour}&appareil=${encodeURIComponent(etat.appareil)}`;
  const h = await api(`/api/heures?${q}`);
  const minutes = await api(`/api/minutes?depuis=${h.debut}&jusqua=${h.fin}&appareil=${encodeURIComponent(etat.appareil)}`);
  const voies = [...new Set([...voiesAppareil(), ...h.heures.map((x) => x.voie)])].sort((a, b) => a - b);
  const slots = [];
  for (let ts = h.debut; ts < h.fin; ts += 3600) slots.push(ts);
  const idx = new Map(slots.map((ts, i) => [ts, i]));
  const series = voies.map((voie) => ({ voie, valeurs: slots.map(() => 0) }));
  const parVoie = Object.fromEntries(voies.map((v) => [v, { hp: 0, hc: 0, pmax: 0 }]));
  for (const x of h.heures) {
    const i = idx.get(x.ts), se = series.find((z) => z.voie === x.voie);
    if (i !== undefined && se) se.valeurs[i] += (x.wh_hp + x.wh_hc) / 1000;
    const pv = parVoie[x.voie];
    pv.hp += x.wh_hp; pv.hc += x.wh_hc; pv.pmax = Math.max(pv.pmax, x.p_max || 0);
  }
  const hp = voies.reduce((a, v) => a + parVoie[v].hp, 0), hc = voies.reduce((a, v) => a + parVoie[v].hc, 0);
  const c = cout(hp, hc);
  $("tuiles-jour").replaceChildren(
    tuile(libelleJour(etat.jour), kwh(hp + hc), "kWh", c != null ? `≈ ${euros(c)}` : null),
    tuile("Heures pleines", kwh(hp), "kWh"),
    tuile("Heures creuses", kwh(hc), "kWh", hp + hc > 0 ? `${f0.format((100 * hc) / (hp + hc))} % du jour` : null));
  legende($("legende-jour"), voies);
  barresEmpilees($("graph-heures"), {
    cats: slots.map((ts) => ({ libelle: heureLocale(ts).slice(0, 2), titre: `${heureLocale(ts)} – ${heureLocale(ts + 3600)}${estCreuse(ts) ? " · heures creuses" : ""}` })),
    series, bandes: bandesCreuses(h.debut, h.fin), fmt: (v) => f2.format(v), unite: "kWh", pasEtiquette: 2,
  });
  legende($("legende-courbe"), voies);
  courbes($("graph-courbe"), {
    debut: h.debut, fin: h.fin, bandes: bandesCreuses(h.debut, h.fin), fmt: (v) => f0.format(v), unite: "W",
    series: voies.map((voie) => ({ voie, points: minutes.minutes.filter((m) => m.voie === voie).map((m) => [m.ts, m.p_moy]) })),
  });
  tableVoies($("table-jour"), voies.map((v) => ({ voie: v, ...parVoie[v] })), true);
}

function tableVoies(conteneur, lignes, avecPmax) {
  const total = lignes.reduce((a, l) => a + l.hp + l.hc, 0);
  const avecCout = cout(1, 1) != null;
  const entete = ["Voie", "Heures pleines", "Heures creuses", "Total", "Part", "% en HC"];
  if (avecPmax) entete.push("Pointe");
  if (avecCout) entete.push("Coût");
  const tr = (cellules) => el("tr", {}, ...cellules.map((x) => el("td", {}, x)));
  const corps = lignes.map((l) => {
    const t = l.hp + l.hc;
    const cel = [el("span", { class: "nom-voie" }, pastille(l.voie), nomVoie(l.voie)), `${kwh(l.hp)} kWh`, `${kwh(l.hc)} kWh`,
      `${kwh(t)} kWh`, total > 0 ? `${f0.format((100 * t) / total)} %` : "–", t > 0 ? `${f0.format((100 * l.hc) / t)} %` : "–"];
    if (avecPmax) cel.push(`${f0.format(l.pmax)} W`);
    if (avecCout) cel.push(euros(cout(l.hp, l.hc)));
    return tr(cel);
  });
  const hp = lignes.reduce((a, l) => a + l.hp, 0), hc = lignes.reduce((a, l) => a + l.hc, 0);
  const pied = ["Total", `${kwh(hp)} kWh`, `${kwh(hc)} kWh`, `${kwh(total)} kWh`, "100 %", total > 0 ? `${f0.format((100 * hc) / total)} %` : "–"];
  if (avecPmax) pied.push("");
  if (avecCout) pied.push(euros(cout(hp, hc)));
  conteneur.replaceChildren(el("table", {},
    el("thead", {}, el("tr", {}, ...entete.map((x) => el("th", {}, x)))),
    el("tbody", {}, ...corps), el("tfoot", {}, tr(pied))));
}

// ---------------------------------------------------------------------------
//  Vue « Historique »
// ---------------------------------------------------------------------------
async function vueHistorique() {
  const aujourdhui = dateLocale(Date.now() / 1000);
  const depuis = decalerJour(aujourdhui, -(etat.periode - 1));
  const hier = decalerJour(aujourdhui, -1);
  const [res, hHier] = await Promise.all([
    api(`/api/jours?depuis=${depuis}`),
    api(`/api/heures?jour=${hier}&appareil=${encodeURIComponent(etat.appareil)}`),
  ]);
  const lignes = res.jours.filter((j) => j.appareil === etat.appareil);
  const voies = [...new Set([...voiesAppareil(), ...lignes.map((j) => j.voie)])].sort((a, b) => a - b);
  const jours = [];
  for (let j = depuis; j <= aujourdhui; j = decalerJour(j, 1)) jours.push(j);
  const idx = new Map(jours.map((j, i) => [j, i]));
  const series = voies.map((voie) => ({ voie, valeurs: jours.map(() => 0) }));
  const parVoie = Object.fromEntries(voies.map((v) => [v, { hp: 0, hc: 0 }]));
  const parJour = jours.map(() => ({ hp: 0, hc: 0 }));
  for (const l of lignes) {
    const i = idx.get(l.jour);
    if (i === undefined) continue;
    series.find((z) => z.voie === l.voie).valeurs[i] += (l.wh_hp + l.wh_hc) / 1000;
    parVoie[l.voie].hp += l.wh_hp; parVoie[l.voie].hc += l.wh_hc;
    parJour[i].hp += l.wh_hp; parJour[i].hc += l.wh_hc;
  }
  const hp = parJour.reduce((a, d) => a + d.hp, 0), hc = parJour.reduce((a, d) => a + d.hc, 0);
  const joursMesures = parJour.filter((d) => d.hp + d.hc > 0).length;
  const c = cout(hp, hc);
  $("tuiles-histo").replaceChildren(
    tuile(`${etat.periode} derniers jours`, kwh(hp + hc), "kWh", c != null ? `≈ ${euros(c)}` : `${joursMesures} jour(s) avec mesures`),
    tuile("Moyenne par jour mesuré", joursMesures ? kwh((hp + hc) / joursMesures) : "–", "kWh"),
    tuile("Part en heures creuses", hp + hc > 0 ? f0.format((100 * hc) / (hp + hc)) : "–", "%"));
  legende($("legende-histo"), voies);
  const pasEtiquette = Math.ceil(jours.length / 12);
  barresEmpilees($("graph-jours"), {
    cats: jours.map((j, i) => ({
      libelle: libelleJour(j, true), titre: libelleJour(j),
      extra: parJour[i].hp + parJour[i].hc > 0 ? [[null, "dont heures creuses", `${kwh(parJour[i].hc)} kWh`]] : [],
    })),
    series, fmt: (v) => (v < 10 ? f1 : f0).format(v), unite: "kWh", pasEtiquette,
  });
  tableVoies($("table-histo"), voies.map((v) => ({ voie: v, ...parVoie[v] })), false);
  reperes(voies, parVoie, parJour, jours, joursMesures, hHier.heures);
}

function reperes(voies, parVoie, parJour, jours, joursMesures, heuresHier) {
  const items = [];
  const total = voies.reduce((a, v) => a + parVoie[v].hp + parVoie[v].hc, 0);
  if (total > 0) {
    const top = [...voies].sort((a, b) => (parVoie[b].hp + parVoie[b].hc) - (parVoie[a].hp + parVoie[a].hc))[0];
    items.push(`${nomVoie(top)} représente ${f0.format((100 * (parVoie[top].hp + parVoie[top].hc)) / total)} % de l'énergie mesurée sur la période.`);
    let iMax = 0;
    parJour.forEach((d, i) => { if (d.hp + d.hc > parJour[iMax].hp + parJour[iMax].hc) iMax = i; });
    items.push(`Jour le plus consommateur : ${libelleJour(jours[iMax])} (${kwh(parJour[iMax].hp + parJour[iMax].hc)} kWh).`);
    const parAn = (total / joursMesures) * 365;
    const c = cout(voies.reduce((a, v) => a + parVoie[v].hp, 0) / joursMesures * 365, voies.reduce((a, v) => a + parVoie[v].hc, 0) / joursMesures * 365);
    items.push(`Au même rythme, ces voies consommeraient environ ${f0.format(parAn / 1000)} kWh par an${c != null ? ` (≈ ${euros(c)})` : ""}. Projection simple, sans effet des saisons.`);
  }
  for (const v of voies) {
    const nuit = heuresHier.filter((x) => x.voie === v && x.minutes >= 30);
    if (!nuit.length) continue;
    const talon = Math.min(...nuit.map((x) => x.p_moy));
    items.push(`${nomVoie(v)} : puissance minimale hier ${f0.format(talon)} W en moyenne horaire (talon de veille), soit ≈ ${f0.format((talon * 24 * 365) / 1000)} kWh/an si elle restait permanente.`);
  }
  if (!items.length) items.push("Pas encore assez de mesures.");
  $("reperes").replaceChildren(...items.map((t) => el("li", {}, t)));
}

// ---------------------------------------------------------------------------
//  Vue « Réglages »
// ---------------------------------------------------------------------------
async function vueReglages() {
  const sante = await api("/api/sante");
  const form = $("form-noms");
  const voies = etat.voies.filter((v) => v.appareil === etat.appareil);
  const message = el("span", { class: "note", role: "status" });
  form.replaceChildren(
    ...(voies.length ? voies.map((v) => el("div", { class: "ligne-nom" },
      el("label", { for: `nom-${v.voie}` }, pastille(v.voie), `Voie ${v.voie}`),
      el("input", { id: `nom-${v.voie}`, "data-voie": v.voie, maxlength: 32, value: v.perso || "", placeholder: v.boitier || `Voie ${v.voie}` }),
      el("span", { class: "boitier" }, v.boitier ? `nom dans le boîtier : ${v.boitier}` : "")))
      : [el("p", { class: "note" }, "Aucune voie connue pour ce boîtier.")]),
    voies.length ? el("div", { class: "actions" }, el("button", { type: "submit" }, "Enregistrer"), message) : null);
  form.onsubmit = async (e) => {
    e.preventDefault();
    try {
      for (const input of form.querySelectorAll("input[data-voie]")) {
        const voie = Number(input.dataset.voie);
        const avant = (etat.voies.find((v) => v.appareil === etat.appareil && v.voie === voie) || {}).perso || "";
        if (input.value.trim() === avant) continue;
        const r = await api("/api/voies", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ appareil: etat.appareil, voie, nom: input.value.trim() }),
        });
        etat.voies = r.voies;
      }
      message.textContent = "Noms enregistrés.";
    } catch (err) {
      message.textContent = `Échec : ${err.message}`;
    }
  };
  const t = etat.tarif;
  const dl = (paires) => el("dl", { class: "infos" }, ...paires.flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, v)]));
  $("infos-tarif").replaceChildren(dl([
    ["Heures creuses", t.heures_creuses.join(", ")],
    ["Fuseau", t.fuseau],
    ["Prix du kWh", t.prix_kwh_hp > 0 || t.prix_kwh_hc > 0
      ? `HP ${f2.format(t.prix_kwh_hp * 100)} c€ · HC ${f2.format(t.prix_kwh_hc * 100)} c€`
      : "non renseigné (prix_kwh_hp / prix_kwh_hc dans config.toml)"],
  ]), el("p", { class: "note" }, "Ces réglages se changent dans /etc/capteur-courant/config.toml sur le Raspberry."));
  const date = (ts) => (ts ? new Date(ts * 1000).toLocaleString("fr-FR", { timeZone: fuseau() }) : "jamais");
  $("infos-sante").replaceChildren(dl([
    ["Version du collecteur", sante.version],
    ["Démarré le", date(sante.demarre_a)],
    ["Dernière écriture sur la carte SD", date(sante.derniere_ecriture)],
    ["Messages reçus / rejetés", `${f0.format(sante.messages)} / ${f0.format(sante.rejets)}`],
    ["Minutes en mémoire", f0.format(sante.minutes_en_memoire)],
  ]));
}

// ---------------------------------------------------------------------------
//  Navigation
// ---------------------------------------------------------------------------
const VUES = { direct: vueDirect, jour: vueJour, historique: vueHistorique, reglages: vueReglages };

function vueCourante() { const v = location.hash.slice(1); return VUES[v] ? v : "direct"; }

async function afficher() {
  const nom = vueCourante();
  for (const k of Object.keys(VUES)) $(`vue-${k}`).hidden = k !== nom;
  document.querySelectorAll(".onglets a").forEach((a) => a.classList.toggle("actif", a.dataset.vue === nom));
  clearInterval(etat.minuteurDirect);
  clearInterval(etat.minuteurVoyants);
  if (nom === "direct") { voyants(); etat.minuteurVoyants = setInterval(voyants, 3000); }
  if (nom === "direct") etat.minuteurDirect = setInterval(() => vueDirect().then(() => afficherErreur(null), afficherErreur), 10000);
  try {
    await VUES[nom]();
    afficherErreur(null);
  } catch (e) {
    afficherErreur(e);
  }
}

async function demarrer() {
  try {
    const [tarif, voies, live] = await Promise.all([api("/api/tarif"), api("/api/voies"), api("/api/live")]);
    etat.tarif = tarif;
    etat.voies = voies.voies;
    etat.appareils = [...new Set([...Object.keys(live.appareils), ...voies.voies.map((v) => v.appareil)])].sort();
  } catch (e) {
    afficherErreur(e);
    return;
  }
  if (!etat.appareils.includes(etat.appareil)) etat.appareil = etat.appareils[0] || "";
  const sel = $("appareil");
  sel.replaceChildren(...etat.appareils.map((a) => el("option", { value: a }, a)));
  sel.value = etat.appareil;
  sel.addEventListener("change", () => { etat.appareil = sel.value; localStorage.setItem("appareil", sel.value); afficher(); });
  $("jour-date").addEventListener("change", (e) => { if (e.target.value) { etat.jour = e.target.value; vueJour().catch(afficherErreur); } });
  $("jour-avant").addEventListener("click", () => { etat.jour = decalerJour(etat.jour, -1); vueJour().catch(afficherErreur); });
  $("jour-apres").addEventListener("click", () => { etat.jour = decalerJour(etat.jour, 1); vueJour().catch(afficherErreur); });
  $("jour-auj").addEventListener("click", () => { etat.jour = null; vueJour().catch(afficherErreur); });
  document.querySelectorAll(".segmente button").forEach((b) => b.addEventListener("click", () => {
    etat.periode = Number(b.dataset.jours);
    document.querySelectorAll(".segmente button").forEach((x) => x.classList.toggle("actif", x === b));
    vueHistorique().catch(afficherErreur);
  }));
  let attente;
  addEventListener("resize", () => { clearTimeout(attente); attente = setTimeout(() => { if (vueCourante() !== "reglages") afficher(); }, 250); });
  addEventListener("hashchange", afficher);
  afficher();
}

demarrer();
