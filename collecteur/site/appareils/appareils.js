/* Appli « Mes appareils » : ce qui tourne, nouveaux appareils à nommer, étalonnage, historique.
   Tout le calcul est fait par le collecteur (detecteur.py) ; la page affiche et envoie les choix. */
"use strict";

const SVG = "http://www.w3.org/2000/svg";
const $ = (id) => document.getElementById(id);
const nf = (dec) => new Intl.NumberFormat("fr-FR", { minimumFractionDigits: dec, maximumFractionDigits: dec });
const f1 = nf(1), f2 = nf(2);
const ETATS = { marche: "En marche", arret: "Arrêté", pause: "En pause (cycle)", incertain: "Incertain" };
const IDEES = ["Four", "Bouilloire", "Chauffe-eau", "Lave-linge", "Lave-vaisselle", "Sèche-linge", "Micro-ondes", "Radiateur"];

let donnees = null, capteur = "", minuteur = null, ouvert = null, toutVoir = false;   // ouvert : ligne dépliée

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
function duree(ts) {
  const min = Math.max(0, Math.floor((donnees.maintenant - ts) / 60));
  return min < 1 ? "à l'instant" : min < 60 ? `depuis ${min} min`
    : min < 1440 ? `depuis ${Math.floor(min / 60)} h ${String(min % 60).padStart(2, "0")}` : `depuis le ${heure(ts)}`;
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
  document.body.classList.toggle("perime", !direct);      // sans mesure, les états affichés datent
  $("courant").textContent = direct ? f1.format(c.i) : "–";
  $("ecretage").hidden = !(c && c.ecretage);
}

function afficherGuide() {
  const et = donnees.etalonnage;
  $("etalonnage").hidden = !et;
  $("ajout").hidden = !!et;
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
    g && !et.stable ? el("p", { class: "avis" }, "Les essais sont trop différents pour être enregistrés. Recommence, sans rien allumer d'autre.") : null,
    g && et.semblables.length ? el("p", { class: "avis" },
      `Cette signature ressemble à : ${et.semblables.join(", ")}. L'appli affichera parfois « incertain ».`) : null,
    el("div", { class: "actions" },
      !g ? null : et.stable ? bouton("Enregistrer", () => agir("/api/etalonnage", { action: "enregistrer" }))
        : bouton("Recommencer", () => agir("/api/etalonnage", { action: "demarrer", capteur: et.capteur, nom: et.nom, equipement: et.equipement })),
      bouton("Annuler", () => agir("/api/etalonnage", { action: "annuler" }), "discret")),
  ];
  $("guide").replaceChildren(...enfants.filter(Boolean));
}

function reglages(e) {
  const poser = (etat) => () => agir("/api/equipements", { action: "etat", id: e.id, etat });
  return el("div", { class: "actions" },
    e.etat === "marche" ? null : bouton("Il est en marche", poser("marche"), "discret"),
    e.etat === "arret" || e.etat === "pause" ? null : bouton("Il est arrêté", poser("arret"), "discret"),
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

function basculer(cle) { return () => { ouvert = ouvert === cle ? null : cle; afficher(); }; }

function ligneAppareil(e) {
  const cle = `e${e.id}`;
  return el("li", { class: "voie" },
    el("button", { type: "button", class: "ligne pleine", "aria-expanded": String(ouvert === cle), onclick: basculer(cle) },
      el("span", { class: `voyant v-${e.etat}` }),
      el("span", { class: "nom" }, e.nom),
      el("span", { class: `etat texte-${e.etat}` }, ETATS[e.etat])),
    el("div", { class: "sous" }, `${duree(e.depuis)} · ${f1.format(e.saut_on)} A`
      + (e.semblables.length ? ` · ressemble à ${e.semblables.join(", ")}` : "")),
    ouvert === cle ? el("div", { id: "reglages", class: "actions" }, reglages(e)) : null);
}

// un seul appareil tourne, mais plusieurs conviennent : une ligne, un bouton pour chacun
function ligneDoute(d) {
  const possibles = d.candidats.map((id) => donnees.equipements.find((e) => e.id === id)).filter(Boolean);
  return el("li", { class: "voie" },
    el("div", { class: "ligne" },
      el("span", { class: "voyant v-incertain" }),
      el("span", { class: "nom" }, possibles.map((e) => e.nom).join(" ou ")),
      el("span", { class: "etat texte-marche" }, ETATS.marche)),
    el("div", { class: "sous" }, `${duree(d.depuis)} · ${f1.format(d.saut)} A · l'appli tranchera à l'arrêt, ou dis-le-lui :`),
    el("div", { class: "actions" }, ...possibles.map((e) =>
      bouton(e.nom, () => agir("/api/evenements", { id: d.id, equipement: e.id }), "discret"))));
}

function afficherAppareils() {
  const doutes = donnees.doutes.filter((d) => d.capteur === capteur);
  const enDoute = new Set(doutes.flatMap((d) => d.candidats));      // déjà montrés dans « En marche »
  const liste = donnees.equipements.filter((e) => e.capteur === capteur);
  const marche = liste.filter((e) => e.etat === "marche" || e.etat === "pause");
  const incertains = liste.filter((e) => e.etat === "incertain" && !enDoute.has(e.id));
  const arretes = liste.filter((e) => e.etat === "arret");
  $("t-marche").textContent = marche.length + doutes.length ? `En marche (${marche.length + doutes.length})` : "En marche";
  $("en-marche").replaceChildren(...(marche.length + doutes.length ? [...doutes.map(ligneDoute), ...marche.map(ligneAppareil)]
    : [el("li", { class: "sous" }, liste.length ? "Aucun appareil connu ne tourne en ce moment."
      : "Aucun appareil enregistré pour l'instant.")]));
  $("bloc-incertains").hidden = !incertains.length;
  $("incertains").replaceChildren(...incertains.map(ligneAppareil));
  $("bloc-arretes").hidden = !arretes.length;
  $("t-arretes").textContent = `Arrêtés (${arretes.length})`;
  $("arretes").replaceChildren(...arretes.map(ligneAppareil));
}

// -- nouveaux appareils : l'utilisateur leur donne un nom --------------------
function formulaireNouveau(g) {
  const pris = new Set(donnees.equipements.map((e) => e.nom.toLowerCase()));
  const nommer = (nom) => agir("/api/nouveaux", { action: "nommer", id: g.id, nom });
  const champ = el("input", { maxlength: 32, required: "", placeholder: "Son nom", "aria-label": "Nom du nouvel appareil", autocomplete: "off" });
  const connus = donnees.equipements.filter((e) => g.proches.includes(e.id));
  return el("div", {},
    el("form", { class: "saisie", onsubmit: (e) => { e.preventDefault(); nommer(champ.value); } },
      champ, el("button", { type: "submit" }, "Enregistrer")),
    el("div", { class: "actions" }, ...IDEES.filter((n) => !pris.has(n.toLowerCase()))
      .map((n) => bouton(n, () => { champ.value = n; champ.focus(); }, "discret"))),
    connus.length ? el("div", { class: "actions" }, el("span", { class: "sous" }, "Ou c'est un appareil déjà connu :"),
      ...connus.map((e) => bouton(e.nom, () => agir("/api/nouveaux", { action: "rattacher", id: g.id, equipement: e.id }), "discret"))) : null,
    el("div", { class: "actions" },
      bouton("Ne plus proposer", () => agir("/api/nouveaux", { action: "ignorer", id: g.id }), "discret danger")));
}

function afficherNouveaux() {
  const tous = donnees.nouveaux.filter((g) => g.capteur === capteur), autres = tous.filter((g) => !g.principal);
  const liste = toutVoir || autres.length === tous.length ? tous : tous.filter((g) => g.principal);
  $("bloc-nouveaux").hidden = !liste.length || !!donnees.etalonnage;
  $("nouveaux").replaceChildren(...liste.map((g) => {
    const cle = `n${g.id}`;
    return el("li", { class: "voie" },
      el("button", { type: "button", class: "ligne pleine", "aria-expanded": String(ouvert === cle), onclick: basculer(cle) },
        el("span", { class: `pastille etat-${g.marche ? "marche" : "arret"}` }),
        el("span", { class: "nom" }, `Appareil de ${f1.format(g.saut_on)} A`),
        el("span", { class: "etat plus" }, ouvert === cle ? "Fermer" : "Identifier")),
      el("div", { class: "sous" }, `${g.marche ? "En marche" : "Arrêté"} · ${g.vus > 1 ? `vu ${g.vus} fois, la dernière :` : "vu une fois :"} ${heure(g.dernier)}`),
      ouvert === cle ? formulaireNouveau(g) : null);
  }));
  if (autres.length && autres.length < tous.length) {
    $("nouveaux").append(el("li", {}, bouton(toutVoir ? "Masquer les petits et les rares" : `Voir ${autres.length} autres, petits ou rares`,
      () => { toutVoir = !toutVoir; vus.nouveaux = null; afficher(); }, "discret")));
  }
}

function afficherEvenements() {
  const noms = new Map(donnees.equipements.map((e) => [e.id, e.nom]));
  const liste = donnees.evenements.filter((v) => v.capteur === capteur).slice(0, 30);
  $("evenements").replaceChildren(...(liste.length ? liste.map((v) => {
    const cle = `v${v.id}`;
    const titre = noms.get(v.equipement)
      || (v.statut === "pac" ? "Pompe à chaleur" : "")
      || (v.candidats.length ? `${v.candidats.map((c) => noms.get(c)).filter(Boolean).join(" ou ")} ?` : "Appareil inconnu");
    const choix = donnees.equipements.filter((e) => e.capteur === capteur && e.id !== v.equipement);
    return el("li", { class: "voie" },
      el("button", { type: "button", class: "ligne pleine", "aria-expanded": String(ouvert === cle), onclick: basculer(cle) },
        el("span", { class: "nom" }, titre),
        el("span", { class: "etat" }, v.saut > 0 ? "démarrage" : "arrêt")),
      el("div", { class: "sous" }, `${heure(v.ts)} · ${v.saut > 0 ? "+" : "−"}${f1.format(Math.abs(v.saut))} A`
        + (v.statut === "corrige" ? " · identifié par toi" : "")),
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
    siChange("appareils", [donnees.equipements, donnees.doutes, Math.floor(donnees.maintenant / 60)], afficherAppareils);
  }
  // un formulaire ouvert reste tel quel tant que l'utilisateur ne le ferme pas
  const saisie = ouvert && ouvert[0] === "n" && document.querySelector("#nouveaux form");
  if (!saisie || vus.saisie !== ouvert) {
    siChange("nouveaux", [donnees.nouveaux, donnees.etalonnage, donnees.equipements.map((e) => e.nom)], afficherNouveaux);
  }
  vus.saisie = ouvert;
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
    document.body.classList.add("perime");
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
// refusé par les navigateurs en http (réseau local) : l'appli marche alors sans mode hors ligne
if ("serviceWorker" in navigator && window.isSecureContext) navigator.serviceWorker.register("sw.js").catch(() => {});
document.addEventListener("visibilitychange", () => (document.hidden ? clearInterval(minuteur) : demarrer()));
demarrer();
