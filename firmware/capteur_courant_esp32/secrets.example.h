// Copier ce fichier en « secrets.h » (même dossier) puis remplir.
// secrets.h est exclu du dépôt Git (.gitignore) : ne jamais le publier.
#pragma once

#define WIFI_SSID      "nom_du_wifi"
#define WIFI_MDP       "mot_de_passe_wifi"

// --- Version Raspberry (ENVOI_MQTT) ---
#define MQTT_SERVEUR   "192.168.1.10"   // adresse IP du Raspberry Pi
#define MQTT_UTIL      "capteur"        // utilisateur créé sur Mosquitto
#define MQTT_MDP       "mot_de_passe_mqtt"

// --- Version cloud (ENVOI_HTTPS) ---
// Adresse complète de la route d'envoi du service Cloudflare (toujours en https://).
#define CLOUD_URL      "https://capteur-courant.exemple.workers.dev/api/mesures"
// Clé propre à CE boîtier (32 caractères ou plus, tirée au hasard), la même que
// celle déclarée côté Cloudflare dans le secret CLES_BOITIERS (voir README, partie 5).
#define CLOUD_CLE      "cle_du_boitier"
// Facultatif : jeton de service Cloudflare Access, seulement si la route d'envoi
// est protégée par Access au lieu d'être exclue (voir README). Laisser vide sinon.
#define CLOUD_ACCESS_ID      ""
#define CLOUD_ACCESS_SECRET  ""
