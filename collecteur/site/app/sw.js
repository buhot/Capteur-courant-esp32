/* Service worker de l'appli « Ma conso ».
   Garde l'habillage de l'appli (pages, styles, icônes) pour qu'elle s'ouvre même sans réseau,
   mais ne met JAMAIS les mesures (/api/) en cache : elles viennent toujours du collecteur. */
"use strict";
const CACHE = "ma-conso-v3";
const COQUILLE = ["./", "index.html", "app.css", "app.js", "appareils.html", "appareils.js", "manifest.webmanifest",
  "icones/icone.svg", "icones/icone-180.png", "icones/icone-192.png", "icones/icone-512.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(COQUILLE)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys()
    .then((cles) => Promise.all(cles.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/")) return;
  // réseau d'abord (toujours la dernière version), cache si le collecteur est injoignable
  e.respondWith(fetch(e.request)
    .then((r) => { const copie = r.clone(); caches.open(CACHE).then((c) => c.put(e.request, copie)); return r; })
    .catch(() => caches.match(e.request)));
});
