// Copier en « secrets.h » (même dossier) puis remplir. Ne jamais publier secrets.h.
#pragma once
#define WIFI_SSID      "nom_du_wifi"
#define WIFI_MDP       "mot_de_passe_wifi"
#define MQTT_SERVEUR   "192.168.1.13"        // le Raspberry
#define MQTT_UTIL      "capteur"             // même compte que le boîtier ESP32
#define MQTT_MDP       "mot_de_passe_mqtt"
#define OTA_MDP        ""                    // mot de passe des mises à jour par Wi-Fi ; vide = désactivées
