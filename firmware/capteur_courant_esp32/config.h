// =============================================================================
//  config.h : réglages du boîtier capteur de courant (ESP32 + 3 pinces SCT-013-030)
// =============================================================================
//  Tout ce qui est marqué « À RÉGLER » dépend de VOTRE montage et doit être
//  ajusté pendant le calibrage (voir README.md, section « Calibrage »).
//  Les valeurs ci-dessous sont des valeurs de départ théoriques, calculées à
//  partir des fiches techniques et du schéma : elles ne remplacent pas une
//  mesure de comparaison avec une pince ampèremétrique et un multimètre.
//
//  Les coefficients peuvent aussi être réglés SANS recompiler, par le moniteur
//  série (commandes « cal ... », voir README). Ils sont alors gardés en mémoire
//  flash (NVS) et prennent le pas sur les valeurs de ce fichier.
// =============================================================================
#pragma once

// ---------------------------------------------------------------------------
//  Identité du boîtier (sert dans les sujets MQTT et dans la base du Raspberry)
// ---------------------------------------------------------------------------
#define DEVICE_ID        "proto1"          // lettres, chiffres, tiret : pas d'espace

// ---------------------------------------------------------------------------
//  Broches (toutes sur l'ADC1 : l'ADC2 est inutilisable quand le Wi-Fi tourne)
// ---------------------------------------------------------------------------
//  Correspondance avec le schéma schema-cablage-esp32-oled :
//    GPIO36 = « SP » (VP) : tension (point ADC_V, via R5)
//    GPIO39 = « SN » (VN) : pince 1   GPIO34 = « G34 » : pince 2   GPIO35 = « G35 » : pince 3
//  VMID n'est relié à aucune broche de l'ESP32 dans le schéma : la composante
//  continue est retirée par calcul. Mettre une broche ADC1 libre ici seulement
//  si VMID est câblé dessus (affichage de diagnostic dans « etat »).
#define PIN_VMID         -1
#define NB_VOIES         3
//  Pince 1 : GPIO39 (SN) ou GPIO32 selon votre choix final de câblage.
static const int PIN_CT[NB_VOIES] = { 39, 34, 35 };

//  Entrée tension (transfo CA via R3/R4, point ADC_V du schéma) : GPIO36 (SP).
//  Transfo débranché, la tension est automatiquement remplacée par
//  TENSION_NOMINALE (puissance estimée). -1 désactive complètement l'entrée.
#define PIN_TENSION      36

//  Noms courts affichés sur l'OLED (10 caractères max) et envoyés au Raspberry
static const char* NOM_VOIE[NB_VOIES] = { "PAC", "Cuisine", "Eclairage" };

//  Inverser le signe de la puissance d'une voie si la pince est posée à
//  l'envers (puissance active négative). Uniquement utile avec l'entrée tension.
static const bool INVERSER_VOIE[NB_VOIES] = { false, false, false };

// ---------------------------------------------------------------------------
//  OLED 0,66" 64 x 48 (contrôleur SSD1306), I2C
// ---------------------------------------------------------------------------
#define PIN_SDA          21
#define PIN_SCL          22
#define OLED_ADRESSE     0x3C   // 0x3C ou 0x3D selon le pont au dos de l'écran
#define OLED_PAGE_MS     3000   // durée d'affichage de chaque page

// ---------------------------------------------------------------------------
//  Échantillonnage
// ---------------------------------------------------------------------------
#define FREQ_RESEAU_HZ   50
#define NB_PERIODES      10     // fenêtre de mesure = 10 périodes = 200 ms
#define PERIODE_ECH_US   500    // 1 tour (VMID + tension + 3 pinces) toutes les 500 µs
                                // => 40 tours par période secteur. Si le moniteur
                                // série signale des « retards », augmenter à 600-800.
#define MESURE_TOUTES_MS 1000   // une fenêtre de mesure par seconde

// ---------------------------------------------------------------------------
//  Calibrage : valeurs de départ (À RÉGLER)
// ---------------------------------------------------------------------------
//  Courant : la SCT-013-030 (YHDC) a sa résistance de charge intégrée et sort
//  1 V efficace pour 30 A (fiche YHDC). Coefficient théorique = 30 A par volt.
//  Les pinces réelles s'écartent de quelques % : régler voie par voie avec
//  « cal i1 <ampères lus sur la pince ampèremétrique> ».
#define ICAL_DEFAUT      { 30.0f, 30.0f, 30.0f }    // A par V efficace — À RÉGLER

//  Tension : V_secteur = V_adc x (R3+R4)/R4 x (230 / V_secondaire).
//  Avec R3 = 82 kΩ, R4 = 10 kΩ et un secondaire à 9 V pile :
//  9,2 x 230/9 = 235,1. Pour un autre transfo : 9,2 x 230 / (tension du
//  secondaire). Un adaptateur CA à vide sort souvent plus que sa tension
//  nominale : la seule valeur fiable vient de « cal v <volts du multimètre> ».
//  NB : si un calibrage a déjà été enregistré, la valeur en mémoire flash
//  prime sur celle-ci ; « cal v » la corrige dans tous les cas.
#define VCAL_DEFAUT      235.1f                      // V secteur par V à l'ADC — À RÉGLER

//  Déphasage tension/courant (transfo + lecture séquentielle). 1,0 = aucune
//  correction. Régler avec une charge purement résistive (bouilloire, radiateur
//  à résistance) : le facteur de puissance affiché doit être ~1,00.
#define PHASECAL_DEFAUT  1.0f                        // À RÉGLER (si entrée tension)

//  Bruit propre de chaque voie (A efficaces mesurés pince vide). Il est retiré
//  en quadrature : I = racine(I_mesure^2 - bruit^2), et 0 est affiché tant que
//  la mesure reste sous bruit x SEUIL_BRUIT. Valeur de départ 0 = pas de
//  correction. Se règle pinces vides avec la commande « cal bruit auto ».
#define BRUIT_DEFAUT_A   0.0f                        // À RÉGLER
#define SEUIL_BRUIT      1.2f

//  Sans entrée tension, la puissance est estimée = TENSION_NOMINALE x I
//  (puissance apparente, facteur de puissance inconnu).
#define TENSION_NOMINALE 230.0f
//  Avec entrée tension, en dessous de ce seuil on considère le transfo absent.
#define TENSION_MIN_VALIDE 100.0f

// ---------------------------------------------------------------------------
//  Réseau : envoi vers le Raspberry (MQTT) et/ou vers le cloud (HTTPS)
// ---------------------------------------------------------------------------
//  ENVOI_MQTT  : version maison actuelle, vers le Raspberry (réseau local).
//  ENVOI_HTTPS : version sans Raspberry, vers le service Cloudflare (dossier cloud/).
//                L'adresse et la clé du boîtier sont dans secrets.h.
//  Les deux peuvent être actifs en même temps.
#define ENVOI_MQTT       true
#define ENVOI_HTTPS      false

#define MQTT_PORT        1883
#define MQTT_PREFIXE     "capteur"  // sujets : capteur/<DEVICE_ID>/mesures et /etat
//  Moyenne et envoi toutes les 10 s vers le Raspberry. En HTTPS seul, 30 s :
//  chaque envoi coûte des écritures dans la base cloud (quota gratuit journalier).
#if ENVOI_HTTPS && !ENVOI_MQTT
  #define ENVOI_TOUTES_S 30
#else
  #define ENVOI_TOUTES_S 10
#endif
#define HTTPS_DELAI_MS   8000       // abandon d'un envoi HTTPS au-delà (la mesure reprend ensuite)
#define HA_DISCOVERY     true       // annonce les capteurs à Home Assistant (MQTT discovery)
#define HA_PREFIXE       "homeassistant"

// Identifiants Wi-Fi, MQTT et cloud : dans secrets.h (non versionné).
// Copier secrets.example.h en secrets.h puis le remplir.
