/* Page « Mes appareils » : état marche/arrêt, étalonnage guidé, historique corrigeable.
   Tout le calcul est fait par le collecteur (detecteur.py) ; la page affiche et envoie les choix. */
"use strict";

const SVG = "http://www.w3.org/2000/svg";
const $ = (id) => document.getElementById(id);
const nf = (dec) => new Intl.NumberFormat("fr-FR", { minimumFractionDigits: dec, maximumFractionDigits: dec });
const f1 = nf(1), f2 = nf(2);
const ETATS = { marche: "En marche", arret: "Arrêté", pause: "En pause (cycle)", incertain: "Incertain" };

let donnees = null, capteur = "", minuteur = null, ouvert = null;   // ouvert : ligne dépliée

function el(tag, attrs = {}, ...enfants) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v != null) e.setAttribute(k, v);
  }
  for (const c of enfants) if (c != null) e.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return e;
}

async function api(chemin, corps) {
  const r = await fetch(chemin, corps === undefined ? { cache: "no-store" }
    : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corps) });
  const lu = await r.json().catch(() => ({}));
  if (!r.ok) { const e = new Error(lu.erreur || `erreur ${r.status}`); e.reponse = true; throw e; }
  return lu;
}

function erreur(texte) { $("erreur").textContent = texte || ""; $("erreur").hidden = !texte; }

async function agir(chemin, corps) {
  try { donnees = await api(chemin, corps); ouvert = null; erreur(""); afficher(); }
  catch (e) { erreur(e.reponse ? `Refusé : ${e.message}.` : "Collecteur injoignable."); }
}

function heure(ts) {
  const d = new Date(ts * 1000), h = d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === new Date().toDateString() ? h
    : `${d.toLocaleDateString("fr-FR", { day: "numeric", month: "short" })} à ${h}`;
}
const bouton = (texte, action, classe) => el("button", { type: "button", class: classe, onclick: action }, texte);

// -- blocs ------------------------------------------------------------------
function afficherDirect() {
  const noms = donnees.capteurs.map((c) => c.id), sel = $("capteur");
  if (!noms.includes(capteur)) capteur = noms[0] || "";
  sel.hidden = noms.length < 2;
  if (sel.options.length !== noms.length) sel.replaceChildren(...noms.map((n) => el("option", { value: n }, n)));
  sel.value = capteur;

  const c = donnees.capteurs.find((x) => x.id === capteur), st = $("statut");
  const direct = c && c.age <= 10;
  st.className = `statut ${direct ? "ok" : "retard"}`;
  st.textContent = !c ? "Aucune mesure reçue du capteur" : direct ? "En direct"
    : `Capteur silencieux depuis ${c.age < 120 ? `${Math.round(c.age)} s` : `${Math.round(c.age / 60)} min`}`;
  $("courant").textContent = direct ? f1.format(c.i) : "–";
  $("ecretage").hidden = !(c && c.ecretage);
}

function afficherGuide() {
  const et = donnees.etalonnage;
  $("etalonnage").hidden = !et;
  $("nouveau").hidden = !!et;
  if (!et) return;
  const consigne = {
    attendre: "Attends que le courant soit stable. Ne démarre rien d'autre.",
    demarrer: `Démarre « ${et.nom} » maintenant.`,
    arreter: `« ${et.nom} » est détecté. Laisse-le tourner 30 secondes, puis arrête-le.`,
    fini: "Les trois essais sont faits.",
  }[et.etape];
  const g = et.signature;
  const enfants = [
    el("p", { class: "consigne" }, consigne),
    et.message ? el("p", { class: "avis" }, et.message) : null,
    el("ol", { class: "essais" }, ...et.essais.map((e) =>
      el("li", {}, `+${f2.format(e.on)} A au démarrage, −${f2.format(e.off)} A à l'arrêt`))),
    g ? null : el("p", { class: "detail" }, `Essai ${et.essais.length + 1} sur ${et.total}`),
    g ? el("p", { class: "detail" }, `Signature : ${f2.format(g.saut_on)} A, à ${f2.format(g.ecart)} A près.`) : null,
    g && !et.stable ? el("p", { class: "avis" }, "Les essais sont trop différents. Mieux vaut recommencer au calme.") : null,
    g && et.semblables.length ? el("p", { class: "avis" },
      `Cette signature ressemble à : ${et.semblables.join(", ")}. L'appli affichera parfois « incertain ».`) : null,
    el("div", { class: "actions" },
      g ? bouton("Enregistrer", () => agir("/api/etalonnage", { action: "enregistrer" })) : null,
      bouton("Annuler", () => agir("/api/etalonnage", { action: "annuler" }), "discret")),
  ];
  $("guide").replaceChildren(...enfants.filter(Boolean));
}

function reglages(e) {
  return el("div", { class: "actions" },
    bouton("Renommer", () => {
      const champ = el("input", { maxlength: 32, value: e.nom, "aria-label": "Nouveau nom" });
      $("reglages").replaceChildren(champ,
        bouton("Valider", () => agir("/api/equipements", { action: "renommer", id: e.id, nom: champ.value })));
      champ.focus();
    }, "discret"),
    bouton("Refaire l'étalonnage", () => agir("/api/etalonnage", { action: "demarrer", capteur, equipement: e.id }), "discret"),
    bouton(e.cycle_min ? "Sans cycles" : "Appareil à cycles",
      () => agir("/api/equipements", { action: "cycle", id: e.id, minutes: e.cycle_min ? 0 : 15 }), "discret"),
    bouton("Supprimer", (clic) => {
      if (clic.target.dataset.sur) agir("/api/equipements", { action: "supprimer", id: e.id });
      else { clic.target.dataset.sur = "1"; clic.target.textContent = "Confirmer la suppression"; }
    }, "discret danger"));
}

function afficherAppareils() {
  const liste = donnees.equipements.filter((e) => e.capteur === capteur);
  $("appareils").replaceChildren(...(liste.length ? liste.map((e) => {
    const cle = `e${e.id}`;
    return el("li", { class: "voie" },
      el("button", { type: "button", class: "ligne pleine", "aria-expanded": ouvert === cle,
        onclick: () => { ouvert = ouvert === cle ? null : cle; afficher(); } },
        el("span", { class: `pastille etat-${e.etat}` }),
        el("span", { class: "nom" }, e.nom),
        el("span", { class: `etat texte-${e.etat}` }, ETATS[e.etat])),
      el("div", { class: "sous" }, `depuis ${heure(e.depuis)} · ${f1.format(e.saut_on)} A`
        + (e.semblables.length ? ` · ressemble à ${e.semblables.join(", ")}` : "")),
      ouvert === cle ? el("div", { id: "reglages", class: "actions" }, reglages(e)) : null);
  }) : [el("li", { class: "sous" }, "Aucun appareil pour l'instant. Donne un nom ci-dessous pour enregistrer le premier.")]));
}

function afficherEvenements() {
  const noms = new Map(donnees.equipements.map((e) => [e.id, e.nom]));
  const liste = donnees.evenements.filter((v) => v.capteur === capteur).slice(0, 30);
  $("evenements").replaceChildren(...(liste.length ? liste.map((v) => {
    const cle = `v${v.id}`;
    const titre = noms.get(v.equipement)
      || (v.candidats.length ? `${v.candidats.map((c) => noms.get(c)).filter(Boolean).join(" ou ")} ?` : "Appareil inconnu");
    const choix = donnees.equipements.filter((e) => e.capteur === capteur && e.id !== v.equipement);
    return el("li", { class: "voie" },
      el("button", { type: "button", class: "ligne pleine", "aria-expanded": ouvert === cle,
        onclick: () => { ouvert = ouvert === cle ? null : cle; afficher(); } },
        el("span", { class: "nom" }, titre),
        el("span", { class: "etat" }, v.saut > 0 ? "démarrage" : "arrêt")),
      el("div", { class: "sous" }, `${heure(v.ts)} · ${v.saut > 0 ? "+" : "−"}${f1.format(Math.abs(v.saut))} A`
        + (v.statut === "corrige" ? " · corrigé par toi" : "")),
      ouvert === cle ? el("div", { class: "actions" },
        el("span", { class: "sous" }, choix.length ? "C'était en fait :" : "Aucun autre appareil enregistré."),
        ...choix.map((e) => bouton(e.nom, () => agir("/api/evenements", { id: v.id, equipement: e.id }), "discret"))) : null);
  }) : [el("li", { class: "sous" }, "Rien pour l'instant.")]));
}

// Ne redessine un bloc que si son contenu change : sinon un appui du doigt au mauvais moment se perd.
const vus = {};
function siChange(bloc, contenu, dessiner) {
  const cle = JSON.stringify([contenu, capteur, ouvert]);
  if (vus[bloc] === cle) return;
  vus[bloc] = cle;
  dessiner();
}

function afficher() {
  afficherDirect();
  siChange("guide", donnees.etalonnage, afficherGuide);
  // ne pas effacer une saisie ou une confirmation en cours
  if (ouvert === null || !document.querySelector("#reglages input, [data-sur]")) {
    siChange("appareils", donnees.equipements, afficherAppareils);
  }
  siChange("evenements", [donnees.evenements, donnees.equipements.map((e) => [e.id, e.nom])], afficherEvenements);
}

function tracer(points) {
  const L = 320, H = 120, bas = 14, gauche = 24, fin = donnees.maintenant;
  const max = Math.max(5, Math.ceil(Math.max(0, ...points.map((p) => p[1])) / 5) * 5);
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", `0 0 ${L} ${H}`);
  const ajouter = (tag, attrs, texte) => {
    const e = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (texte) e.textContent = texte;
    svg.append(e);
  };
  const y = (a) => 6 + (1 - a / max) * (H - bas - 6), x = (t) => gauche + (1 - (fin - t) / 300) * (L - gauche);
  for (const a of [0, max / 2, max]) {
    ajouter("line", { x1: gauche, x2: L, y1: y(a), y2: y(a), stroke: "var(--trait)" });
    ajouter("text", { x: 0, y: y(a) + 3 }, `${a.toLocaleString("fr-FR")} A`);
  }
  let d = "", avant = 0;
  for (const [t, a] of points) {
    if (fin - t > 300) continue;
    d += `${t - avant > 5 ? "M" : "L"}${x(t).toFixed(1)} ${y(a).toFixed(1)}`; avant = t;
  }
  ajouter("path", { d, fill: "none", stroke: "var(--accent)", "stroke-width": 1.5, "stroke-linejoin": "round" });
  ajouter("text", { x: gauche, y: H - 2 }, "il y a 5 min");
  ajouter("text", { x: L, y: H - 2, "text-anchor": "end" }, "maintenant");
  $("courbe").replaceChildren(svg);
}

// -- boucle -----------------------------------------------------------------
async function tour() {
  try {
    donnees = await api("/api/equipements");
    if ($("statut").classList.contains("hs")) erreur("");
    afficher();
    tracer((await api(`/api/courbe?duree=300&capteur=${encodeURIComponent(capteur)}`)).points);
  } catch (e) {
    $("statut").className = "statut hs";
    $("statut").textContent = "Hors ligne";
    erreur("Collecteur injoignable. Hors de la maison, vérifie que le VPN est activé sur le téléphone.");
  }
}
function demarrer() { clearInterval(minuteur); tour(); minuteur = setInterval(tour, 2000); }

$("capteur").addEventListener("change", (e) => { capteur = e.target.value; tour(); });
$("nouveau").addEventListener("submit", (e) => {
  e.preventDefault();
  if (!capteur) { erreur("Aucune mesure reçue du capteur : l'étalonnage est impossible."); return; }
  agir("/api/etalonnage", { action: "demarrer", capteur, nom: $("nom").value }).then(() => {
    if (donnees && donnees.etalonnage) { $("nom").value = ""; $("etalonnage").scrollIntoView({ block: "center" }); }
  });
});
document.addEventListener("visibilitychange", () => (document.hidden ? clearInterval(minuteur) : demarrer()));
demarrer();
