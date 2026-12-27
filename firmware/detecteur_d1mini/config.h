// Réglages du détecteur d'équipement (D1 mini + 1 pince SCT-013-030, 30 A / 1 V)
#pragma once

// Un nom différent par pince. L'ampèremètre lit celle qui s'appelle « maison ».
#define DEVICE_ID        "maison"     // sujet MQTT : capteur/maison/rapide (pas d'espace)

// Afficheur : mettre 1 sur la ligne de VOTRE écran, 0 sur l'autre (0 partout = pas d'écran).
#define ECRAN_LCD_I2C    1            // cristal liquide 2 lignes avec module I2C au dos
#define ECRAN_OLED_64X48 0            // petit écran OLED 0,66" empilé sur le D1 mini
#define LCD_ADRESSE      0x27         // 0x27 ou 0x3F : le moniteur série liste les adresses trouvées
#define LCD_COLONNES     16

// Réglage repris de l'ancien programme : EmonLib, calibration 29, pleine échelle comptée à 3,3 V.
// Chaque pince diffère un peu : la régler avec « cal 8.70 » (courant réel lu ailleurs).
#define VOLTS_PLEINE_ECHELLE 3.3f
#define ICAL_DEFAUT      29.0f        // A par volt
#define TENSION_ESTIMEE  226.0f       // V, pour les watts affichés (valeur de l'ancien programme)

// Une seconde = 4 fenêtres de 200 ms (10 périodes du secteur). On envoie la médiane,
// insensible à une lecture parasitée par le Wi-Fi, et la plus forte fenêtre (pic de démarrage).
#define NB_FENETRES      4
#define FENETRE_US       200000UL
#define PERIODE_ECH_US   700          // trop rapide, la lecture de A0 perturbe le Wi-Fi
#define SEUIL_BRUIT      1.2f

// Envoi vers la page PHP du Raspberry (base MySQL) de l'ancien programme.
// 0 pour une pince AJOUTÉE : l'ancien D1 mini continue d'y écrire, les deux mesures se mélangeraient.
// 1 seulement si ce programme remplace celui de l'ancien D1 mini.
#define ANCIEN_ENVOI     0
#define ANCIEN_HOTE      "192.168.1.13"
#define ANCIEN_PORT      80
#define ANCIEN_CHEMIN    "/courants.php/?courant1="
#define ANCIEN_TOUTES_S  10

#define MQTT_PORT        1883
#define MQTT_PREFIXE     "capteur"
