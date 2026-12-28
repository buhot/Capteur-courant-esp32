/* Appli smartphone « Ma conso » : vue compacte de l'API du collecteur (même serveur).
   Aucune dépendance. Direct toutes les 10 s, journée toutes les minutes,
   en pause quand l'appli n'est pas à l'écran. */
"use strict";

const SVG = "http://www.w3.org/2000/svg";
const $ = (id) => document.getElementById(id);
const nf = (dec) => new Intl.NumberFormat("fr-FR", { minimumFractionDigits: dec, maximumFractionDigits: dec });
const f0 = nf(0), f1 = nf(1), f2 = nf(2);
const kwh = (wh) => (Math.abs(wh) / 1000 < 10 ? f2 : f1).format(wh / 1000);
const euros = (v) => new Intl.NumberFormat("fr-FR", { style: "currency", currency: "EUR" }).format(v);
const couleur = (voie) => `var(--voie-${((voie - 1) % 8) + 1})`;

const etat = { appareil: localStorage.getItem("appareil") || "", tarif: null, live: null, jour: null,
  minuteurs: [] };

function el(tag, attrs = {}, ...enfants) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v; else if (k === "style") e.style.cssText = v; else e.setAttribute(k, v);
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

async function api(chemin) {
  const r = await fetch(chemin, { cache: "no-store" });
  const corps = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(corps.erreur || `erreur ${r.status}`);
  return corps;
}

function erreur(e) {
  const p = $("erreur");
  if (!e) { p.hidden = true; return; }
  p.textContent = "Collecteur injoignable. Hors de la maison, vérifiez que le VPN est activé sur le téléphone.";
  p.hidden = false;
  const st = $("statut");
  st.className = "statut hs";
  st.textContent = "Hors ligne";
}

// -- fuseau et heures creuses (même logique que le collecteur) --------------
const fuseau = () => (etat.tarif && etat.tarif.fuseau) || "Europe/Paris";
function minutesLocales(ts) {
  const p = new Intl.DateTimeFormat("fr-FR", { timeZone: fuseau(), hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
    .formatToParts(new Date(ts * 1000));
  const v = (t) => Number(p.find((x) => x.type === t).value);
  return v("hour") * 60 + v("minute");
}
function estCreuse(ts) {
  const m = minutesLocales(ts);
  return ((etat.tarif && etat.tarif.heures_creuses) || []).some((plage) => {
    const [a, b] = plage.split("-").map((h) => { const [hh, mm] = h.split(":").map(Number); return hh * 60 + mm; });
    return a <= b ? m >= a && m < b : m >= a || m < b;
  });
}
function cout(whHp, whHc) {
  const t = etat.tarif;
  if (!t || !(t.prix_kwh_hp > 0 || t.prix_kwh_hc > 0)) return null;
  return (whHp / 1000) * t.prix_kwh_hp + (whHc / 1000) * t.prix_kwh_hc;
}

// -- choix du boîtier (partagé avec le site complet) ------------------------
function majAppareils(noms) {
  const sel = $("appareil");
  if (!noms.includes(etat.appareil)) etat.appareil = noms[0] || "";
  sel.hidden = noms.length < 2;
  if (sel.options.length !== noms.length) {
    sel.replaceChildren(...noms.map((a) => el("option", { value: a }, a)));
  }
  sel.value = etat.appareil;
}

// -- direct -----------------------------------------------------------------
async function direct() {
  const live = await api("/api/live");
  etat.live = live;
  majAppareils(Object.keys(live.appareils).sort());
  const a = live.appareils[etat.appareil];
  const st = $("statut");
  erreur(null);
  if (!a || !a.mesures) {
    st.className = "statut retard";
    st.textContent = "Aucune mesure reçue du boîtier";
    $("total").textContent = "–"; $("tension").textContent = ""; $("voies").replaceChildren();
    return;
  }
  const m = a.mesures, age = Math.max(0, Math.round(live.maintenant - a.recu_a));
  const enRetard = age > 60 || a.en_ligne === "hors_ligne";
  st.className = `statut ${enRetard ? "retard" : "ok"}`;
  st.textContent = `${enRetard ? "Boîtier silencieux" : "En direct"} · il y a ${age < 120 ? `${age} s` : `${Math.round(age / 60)} min`}`;

  const voies = m.voies.slice().sort((x, y) => x.n - y.n);
  const total = voies.reduce((acc, v) => acc + Math.max(0, v.p || 0), 0);
  $("total").textContent = f0.format(total);
  $("tension").textContent = m.v_mesuree ? `Tension mesurée ${f1.format(m.v || 0)} V`
    : "Puissance estimée (230 V × courant) : entrée tension non branchée";
  const max = Math.max(1, ...voies.map((v) => v.p || 0));
  const parVoie = jourParVoie();
  $("voies").replaceChildren(...voies.map((v) => {
    const nom = live.noms[`${etat.appareil}/${v.n}`] || v.nom || `Voie ${v.n}`;
    const j = parVoie.get(v.n);
    const part = total > 0 ? Math.round((Math.max(0, v.p) / total) * 100) : 0;
    return el("li", { class: "voie" },
      el("div", { class: "ligne" },
        el("span", { class: "pastille", style: `background:${couleur(v.n)}` }),
        el("span", { class: "nom" }, nom),
        el("span", { class: "w" }, f0.format(Math.max(0, v.p)), el("small", {}, "W"))),
      el("div", { class: "jauge" }, el("span", { style: `width:${(Math.max(0, v.p) / max) * 100}%;background:${couleur(v.n)}` })),
      el("div", { class: "sous" }, `${part} % du total · ${f2.format(v.i)} A`
        + (j ? ` · aujourd'hui ${kwh(j.hp + j.hc)} kWh` : "")));
  }));
}

// -- journée ----------------------------------------------------------------
function jourParVoie() {
  const res = new Map();
  for (const h of (etat.jour && etat.jour.heures) || []) {
    const t = res.get(h.voie) || { hp: 0, hc: 0 };
    t.hp += h.wh_hp || 0; t.hc += h.wh_hc || 0;
    res.set(h.voie, t);
  }
  return res;
}

async function journee() {
  if (!etat.appareil) return;
  etat.jour = await api(`/api/heures?appareil=${encodeURIComponent(etat.appareil)}`);
  const parVoie = jourParVoie();
  let hp = 0, hc = 0;
  for (const t of parVoie.values()) { hp += t.hp; hc += t.hc; }
  const chiffre = (val, unite, lib) => el("div", { class: "chiffre" },
    el("div", { class: "val" }, val, unite ? el("small", {}, unite) : null), el("div", { class: "lib" }, lib));
  const c = cout(hp, hc);
  $("chiffres-jour").replaceChildren(
    chiffre(kwh(hp + hc), "kWh", "Total"),
    chiffre(kwh(hc), "kWh", `Heures creuses (${hp + hc > 0 ? Math.round((hc / (hp + hc)) * 100) : 0} %)`),
    c != null ? chiffre(euros(c), "", "Coût estimé") : chiffre(kwh(hp), "kWh", "Heures pleines"));
  graphique();
}

function graphique() {
  const j = etat.jour, zone = $("graph-jour");
  if (!j) return;
  const heures = [];
  for (let ts = j.debut; ts < j.fin; ts += 3600) heures.push(ts);
  const parHeure = new Map();
  for (const h of j.heures) parHeure.set(h.ts, (parHeure.get(h.ts) || 0) + (h.wh_hp || 0) + (h.wh_hc || 0));
  const L = 320, H = 120, bas = 16, n = heures.length, larg = L / n;
  const max = Math.max(100, ...parHeure.values());
  const svg = s("svg", { viewBox: `0 0 ${L} ${H}`, preserveAspectRatio: "none" });
  heures.forEach((ts, i) => {
    if (estCreuse(ts + 1800)) svg.append(s("rect", { x: i * larg, y: 0, width: larg, height: H - bas, fill: "var(--bande-hc)" }));
  });
  heures.forEach((ts, i) => {
    const wh = Math.max(0, parHeure.get(ts) || 0);
    const h = (wh / max) * (H - bas - 6);
    if (h > 0) {
      const r = s("rect", { x: i * larg + 1.5, y: H - bas - h, width: Math.max(1, larg - 3), height: h, rx: 2, fill: "var(--accent)" });
      r.append(s("title", {}, `${String(Math.floor(minutesLocales(ts) / 60)).padStart(2, "0")} h : ${kwh(wh)} kWh`));
      svg.append(r);
    }
    const hh = Math.floor(minutesLocales(ts) / 60);
    if (hh % 6 === 0) svg.append(s("text", { x: i * larg + 1, y: H - 3 }, `${hh} h`));
  });
  zone.replaceChildren(svg);
}

// -- boucle -----------------------------------------------------------------
async function tour(fn) {
  try { await fn(); } catch (e) { erreur(e); }
}
function demarrerMinuteurs() {
  arreterMinuteurs();
  tour(direct).then(() => tour(journee)).then(() => tour(direct));
  etat.minuteurs.push(setInterval(() => tour(direct), 10000), setInterval(() => tour(journee), 60000));
}
function arreterMinuteurs() { etat.minuteurs.forEach(clearInterval); etat.minuteurs = []; }

async function demarrer() {
  $("appareil").addEventListener("change", (e) => {
    etat.appareil = e.target.value; localStorage.setItem("appareil", etat.appareil);
    etat.jour = null; demarrerMinuteurs();
  });
  document.addEventListener("visibilitychange", () => (document.hidden ? arreterMinuteurs() : demarrerMinuteurs()));
  try { etat.tarif = await api("/api/tarif"); } catch (e) { erreur(e); }
  // lien affiché seulement si le collecteur sait reconnaître les appareils (pas la version cloud)
  api("/api/equipements").then(() => { $("lien-appareils").hidden = false; }).catch(() => {});
  demarrerMinuteurs();
  // Le service worker (appli hors ligne, installation complète) n'existe qu'en HTTPS ou sur localhost :
  // en HTTP par le VPN, le navigateur ne le propose pas et l'appli marche quand même.
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => {});
}
demarrer();
