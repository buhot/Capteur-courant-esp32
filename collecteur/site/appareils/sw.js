/* Service worker de l'appli « Mes appareils » : garde l'habillage pour l'ouvrir sans réseau.
   Les mesures et les états (/api/) ne sont JAMAIS mis en cache. Actif seulement en HTTPS. */
"use strict";
const CACHE = "mes-appareils-v3";
const COQUILLE = ["./", "../app/app.css", "appareils.css", "appareils.js", "manifest.webmanifest",
  "icones/icone-180.png", "icones/icone-192.png", "icones/icone-512.png",
  "icones/icone-maskable-512.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(COQUILLE)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys()
    .then((cles) => Promise.all(cles.filter((k) => k.startsWith("mes-appareils-") && k !== CACHE)
      .map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/")) return;
  e.respondWith(fetch(e.request)
    .then((r) => {
      if (r.ok) { const copie = r.clone(); caches.open(CACHE).then((c) => c.put(e.request, copie)); }
      return r;
    })
    .catch(() => caches.match(e.request)));
});
