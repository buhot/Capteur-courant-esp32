// =============================================================================
//  Capteur de courant ESP32 : 3 pinces SCT-013-030, OLED 64x48, envoi MQTT
// =============================================================================
//  Carte : « ESP32 Dev Module » (cœur Arduino ESP32 d'Espressif, version 3.x)
//  Bibliothèques (gestionnaire de bibliothèques Arduino) :
//    - PubSubClient (Nick O'Leary)
//    - U8g2 (oliver / olikraus)
//  Réglages : config.h. Identifiants : secrets.h (copie de secrets.example.h).
//
//  Principe de mesure
//  - Chaque pince est polarisée autour de VMID (~1,32 V avec R1 = 15 k / R2 = 10 k).
//  - À chaque tour d'échantillonnage on lit VMID, la tension (si câblée) et les
//    3 pinces, puis on retire VMID. Une seconde correction retire la moyenne de
//    la fenêtre (composante continue résiduelle).
//  - Valeur efficace = racine de la variance sur 10 périodes secteur (200 ms).
//  - Puissance active = moyenne de v x i (si l'entrée tension est câblée),
//    sinon puissance apparente estimée = 230 V x I.
//
//  Sécurité : ce programme ne touche qu'à la basse tension. Le transfo 9 V CA
//  se branche EN DERNIER, après vérification du câblage, boîtier fermé.
// =============================================================================

#include <WiFi.h>
#include <PubSubClient.h>
#include <U8g2lib.h>
#include <Wire.h>
#include <Preferences.h>
#include <math.h>
#include "config.h"
#include "types.h"   // structures (dans un .h pour que l'IDE Arduino les voie avant les fonctions)

#if __has_include("secrets.h")
  #include "secrets.h"
#else
  #warning "secrets.h absent : copie de secrets.example.h utilisée (le Wi-Fi ne se connectera pas)"
  #include "secrets.example.h"
#endif

#define VERSION_FW "0.1.4"

// ---------------------------------------------------------------------------
//  Calibrage courant (modifiable par le moniteur série, gardé en NVS)
// ---------------------------------------------------------------------------
struct Calibrage {
  float ical[NB_VOIES];
  float vcal;
  float phasecal;
  float bruitA[NB_VOIES];        // bruit propre de chaque voie, pince vide (A efficaces)
};
Calibrage cal;
Preferences prefs;

void calibrageParDefaut() {
  const float ic[NB_VOIES] = ICAL_DEFAUT;
  for (int k = 0; k < NB_VOIES; k++) cal.ical[k] = ic[k];
  cal.vcal = VCAL_DEFAUT;
  cal.phasecal = PHASECAL_DEFAUT;
  for (int k = 0; k < NB_VOIES; k++) cal.bruitA[k] = BRUIT_DEFAUT_A;
}

void chargerCalibrage() {
  calibrageParDefaut();
  prefs.begin("calib", true);
  if (prefs.isKey("ok")) {
    for (int k = 0; k < NB_VOIES; k++) {
      char cle[8]; snprintf(cle, sizeof(cle), "i%d", k + 1);
      cal.ical[k] = prefs.getFloat(cle, cal.ical[k]);
    }
    cal.vcal = prefs.getFloat("v", cal.vcal);
    cal.phasecal = prefs.getFloat("ph", cal.phasecal);
    const float bruitCommun = prefs.getFloat("bruit", BRUIT_DEFAUT_A);   // ancien réglage (v0.1.x)
    for (int k = 0; k < NB_VOIES; k++) {
      char cle[8]; snprintf(cle, sizeof(cle), "b%d", k + 1);
      cal.bruitA[k] = prefs.getFloat(cle, bruitCommun);
    }
  }
  prefs.end();
}

void sauverCalibrage() {
  prefs.begin("calib", false);
  for (int k = 0; k < NB_VOIES; k++) {
    char cle[8]; snprintf(cle, sizeof(cle), "i%d", k + 1);
    prefs.putFloat(cle, cal.ical[k]);
  }
  prefs.putFloat("v", cal.vcal);
  prefs.putFloat("ph", cal.phasecal);
  for (int k = 0; k < NB_VOIES; k++) {
    char cle[8]; snprintf(cle, sizeof(cle), "b%d", k + 1);
    prefs.putFloat(cle, cal.bruitA[k]);
  }
  prefs.putBool("ok", true);
  prefs.end();
}

// ---------------------------------------------------------------------------
//  Résultats de mesure
// ---------------------------------------------------------------------------
Fenetre derniere;
Cumul cumul;

double energieWh[NB_VOIES] = {0};   // énergie cumulée depuis le démarrage
uint32_t idDemarrage;               // change à chaque redémarrage (le Raspberry gère les remises à zéro)
uint32_t numeroEnvoi = 0;
bool diagSerie = false;

// ---------------------------------------------------------------------------
//  Mesure : une fenêtre de NB_PERIODES périodes secteur
// ---------------------------------------------------------------------------
void mesurerFenetre(Fenetre &f) {
  const bool avecTension = (PIN_TENSION >= 0);
  const uint32_t dureeUs = (uint32_t)NB_PERIODES * 1000000UL / FREQ_RESEAU_HZ;

  double sV = 0, sV2 = 0;
  double sI[NB_VOIES] = {0}, sI2[NB_VOIES] = {0}, sVI[NB_VOIES] = {0};
  double sMid = 0;
  int n = 0, retards = 0;
  float vPrec = 0;
  for (int k = 0; k <= NB_VOIES; k++) { f.minMv[k] = 99999; f.maxMv[k] = -99999; }

  const uint32_t t0 = micros();
  uint32_t prochain = t0;
  while ((uint32_t)(micros() - t0) < dureeUs) {
    // attente du prochain instant d'échantillonnage (cadence régulière)
    while ((int32_t)(micros() - prochain) < 0) { }
    prochain += PERIODE_ECH_US;
    if ((int32_t)(micros() - prochain) > 0) retards++;   // on n'arrive pas à suivre

    if (PIN_VMID >= 0) sMid += analogReadMilliVolts(PIN_VMID);   // diagnostic seulement

    float v = 0, vCorr = 0;
    if (avecTension) {
      const int brut = analogReadMilliVolts(PIN_TENSION);
      if (brut < f.minMv[0]) f.minMv[0] = brut;
      if (brut > f.maxMv[0]) f.maxMv[0] = brut;
      v = (float)brut;   // la composante continue est retirée par la variance
      // correction de déphasage par interpolation (méthode EmonLib)
      if (n == 0) vPrec = v;   // premier échantillon : pas de précédent
      vCorr = vPrec + cal.phasecal * (v - vPrec);
      vPrec = v;
      sV += vCorr; sV2 += (double)vCorr * vCorr;
    }
    for (int k = 0; k < NB_VOIES; k++) {
      const int brut = analogReadMilliVolts(PIN_CT[k]);
      if (brut < f.minMv[k + 1]) f.minMv[k + 1] = brut;
      if (brut > f.maxMv[k + 1]) f.maxMv[k + 1] = brut;
      // On ne retire PAS VMID échantillon par échantillon : sa lecture ajoute son
      // propre bruit d'ADC. La moyenne de la fenêtre (variance) retire le continu.
      const float i = (float)brut;
      sI[k] += i; sI2[k] += (double)i * i;
      if (avecTension) sVI[k] += (double)vCorr * i;
    }
    n++;
  }

  f.nbEch = n;
  f.nbRetards = retards;
  f.vmidMv = (n && PIN_VMID >= 0) ? (int)(sMid / n) : -1;   // -1 = VMID non relié à l'ESP32
  if (n == 0) return;

  // tension efficace (mV à l'ADC -> V secteur)
  double moyV = sV / n;
  double vRmsMv = avecTension ? sqrt(fmax(0.0, sV2 / n - moyV * moyV)) : 0.0;
  float vrms = (float)(vRmsMv / 1000.0 * cal.vcal);
  f.vrmsBrut = vrms;
  f.vMesuree = avecTension && vrms >= TENSION_MIN_VALIDE;
  f.vrms = f.vMesuree ? vrms : TENSION_NOMINALE;

  for (int k = 0; k < NB_VOIES; k++) {
    double moyI = sI[k] / n;
    double iRmsMv = sqrt(fmax(0.0, sI2[k] / n - moyI * moyI));
    const float brutA = (float)(iRmsMv / 1000.0 * cal.ical[k]);
    f.irmsBrut[k] = brutA;
    // Le bruit s'ajoute en quadrature (valeurs efficaces de signaux indépendants) :
    // I_reel = racine(I_mesure^2 - I_bruit^2). Juste au-dessus du bruit, on affiche 0.
    const float b = cal.bruitA[k];
    float irms = brutA;
    if (b > 0) irms = (brutA <= b * SEUIL_BRUIT) ? 0.0f : sqrtf(brutA * brutA - b * b);
    f.irms[k] = irms;
    f.s[k] = f.vrms * irms;
    if (f.vMesuree && irms > 0) {
      double pMv2 = sVI[k] / n - moyV * moyI;             // mV x mV
      float p = (float)(pMv2 / 1.0e6 * cal.vcal * cal.ical[k]);
      if (INVERSER_VOIE[k]) p = -p;
      f.p[k] = p;
    } else {
      f.p[k] = f.s[k];                                    // estimation (apparente)
    }
  }
}

// ---------------------------------------------------------------------------
//  OLED
// ---------------------------------------------------------------------------
U8G2_SSD1306_64X48_ER_F_HW_I2C oled(U8G2_R0, U8X8_PIN_NONE, PIN_SCL, PIN_SDA);
int pageOled = 0;
uint32_t dernierePageMs = 0;

void afficher() {
  if (millis() - dernierePageMs >= OLED_PAGE_MS) {
    dernierePageMs = millis();
    pageOled = (pageOled + 1) % (NB_VOIES + 1);
  }
  char ligne[16];
  oled.clearBuffer();
  oled.setFont(u8g2_font_6x10_tf);
  if (pageOled == 0) {
    float total = 0;
    for (int k = 0; k < NB_VOIES; k++) total += derniere.p[k];
    oled.drawStr(0, 9, "Total");
    oled.setFont(u8g2_font_7x13B_tf);
    snprintf(ligne, sizeof(ligne), "%.0f W", total);
    oled.drawStr(0, 25, ligne);
    oled.setFont(u8g2_font_6x10_tf);
    snprintf(ligne, sizeof(ligne), "%.0fV%s", derniere.vrms, derniere.vMesuree ? "" : "*");
    oled.drawStr(0, 37, ligne);
    oled.drawStr(0, 47, WiFi.status() == WL_CONNECTED ? "WiFi ok" : "WiFi --");
  } else {
    const int k = pageOled - 1;
    oled.drawStr(0, 9, NOM_VOIE[k]);
    oled.setFont(u8g2_font_7x13B_tf);
    snprintf(ligne, sizeof(ligne), "%.0f W", derniere.p[k]);
    oled.drawStr(0, 25, ligne);
    oled.setFont(u8g2_font_6x10_tf);
    snprintf(ligne, sizeof(ligne), "%.2f A", derniere.irms[k]);
    oled.drawStr(0, 37, ligne);
    snprintf(ligne, sizeof(ligne), "%.2fkWh", energieWh[k] / 1000.0);
    oled.drawStr(0, 47, ligne);
  }
  oled.sendBuffer();
}

// ---------------------------------------------------------------------------
//  Wi-Fi et MQTT (non bloquants : la mesure continue sans réseau)
// ---------------------------------------------------------------------------
WiFiClient clientWifi;
PubSubClient mqtt(clientWifi);
char sujetMesures[64], sujetEtat[64];
uint32_t dernierEssaiWifiMs = 0, dernierEssaiMqttMs = 0;

void annoncerHomeAssistant() {
#if HA_DISCOVERY
  char sujet[128], charge[640];
  // un capteur de puissance et un d'énergie par voie, plus la tension
  for (int k = 0; k < NB_VOIES; k++) {
    for (int type = 0; type < 2; type++) {
      const bool energie = (type == 1);
      char tpl[64];
      if (energie) snprintf(tpl, sizeof(tpl), "(value_json.voies[%d].wh / 1000) | round(3)", k);
      else         snprintf(tpl, sizeof(tpl), "value_json.voies[%d].p", k);
      snprintf(sujet, sizeof(sujet), "%s/sensor/%s_v%d_%s/config",
               HA_PREFIXE, DEVICE_ID, k + 1, energie ? "e" : "p");
      snprintf(charge, sizeof(charge),
        "{\"name\":\"%s %s\",\"uniq_id\":\"%s_v%d_%s\",\"stat_t\":\"%s\","
        "\"avty_t\":\"%s\",\"pl_avail\":\"en_ligne\",\"pl_not_avail\":\"hors_ligne\","
        "\"unit_of_meas\":\"%s\",\"dev_cla\":\"%s\",\"stat_cla\":\"%s\","
        "\"val_tpl\":\"{{ %s }}\","
        "\"dev\":{\"ids\":[\"%s\"],\"name\":\"Capteur courant %s\",\"mf\":\"Prototype\",\"sw\":\"%s\"}}",
        NOM_VOIE[k], energie ? "energie" : "puissance", DEVICE_ID, k + 1, energie ? "e" : "p",
        sujetMesures, sujetEtat,
        energie ? "kWh" : "W", energie ? "energy" : "power",
        energie ? "total_increasing" : "measurement",
        tpl,
        DEVICE_ID, DEVICE_ID, VERSION_FW);
      mqtt.publish(sujet, charge, true);
    }
  }
  snprintf(sujet, sizeof(sujet), "%s/sensor/%s_tension/config", HA_PREFIXE, DEVICE_ID);
  snprintf(charge, sizeof(charge),
    "{\"name\":\"Tension\",\"uniq_id\":\"%s_tension\",\"stat_t\":\"%s\","
    "\"avty_t\":\"%s\",\"pl_avail\":\"en_ligne\",\"pl_not_avail\":\"hors_ligne\","
    "\"unit_of_meas\":\"V\",\"dev_cla\":\"voltage\",\"stat_cla\":\"measurement\","
    "\"val_tpl\":\"{{ value_json.v }}\",\"dev\":{\"ids\":[\"%s\"]}}",
    DEVICE_ID, sujetMesures, sujetEtat, DEVICE_ID);
  mqtt.publish(sujet, charge, true);
#endif
}

void gererReseau() {
  if (WiFi.status() != WL_CONNECTED) {
    if (millis() - dernierEssaiWifiMs > 15000) {
      dernierEssaiWifiMs = millis();
      Serial.println("[wifi] connexion...");
      WiFi.disconnect();
      WiFi.begin(WIFI_SSID, WIFI_MDP);
    }
    return;
  }
  if (!mqtt.connected()) {
    if (millis() - dernierEssaiMqttMs > 10000) {
      dernierEssaiMqttMs = millis();
      Serial.printf("[mqtt] connexion a %s:%d...\n", MQTT_SERVEUR, MQTT_PORT);
      if (mqtt.connect(DEVICE_ID, MQTT_UTIL, MQTT_MDP, sujetEtat, 1, true, "hors_ligne")) {
        Serial.println("[mqtt] connecte");
        mqtt.publish(sujetEtat, "en_ligne", true);
        annoncerHomeAssistant();
      } else {
        Serial.printf("[mqtt] echec, code %d\n", mqtt.state());
      }
    }
    return;
  }
  mqtt.loop();
}

void envoyer() {
  if (cumul.n == 0) return;
  numeroEnvoi++;
  char charge[700];
  int len = snprintf(charge, sizeof(charge),
    "{\"id\":\"%s\",\"fw\":\"%s\",\"boot\":%lu,\"seq\":%lu,\"up\":%lu,"
    "\"v\":%.1f,\"v_mesuree\":%s,\"rssi\":%d,\"voies\":[",
    DEVICE_ID, VERSION_FW, (unsigned long)idDemarrage, (unsigned long)numeroEnvoi,
    (unsigned long)(millis() / 1000), cumul.v / cumul.n, cumul.vMesuree ? "true" : "false",
    WiFi.RSSI());
  for (int k = 0; k < NB_VOIES; k++) {
    const double i = cumul.i[k] / cumul.n, p = cumul.p[k] / cumul.n, s = cumul.s[k] / cumul.n;
    const double pf = (cumul.vMesuree && s > 1) ? p / s : -1;   // -1 = inconnu
    len += snprintf(charge + len, sizeof(charge) - len,
      "%s{\"n\":%d,\"nom\":\"%s\",\"i\":%.3f,\"p\":%.1f,\"s\":%.1f,\"pf\":%.2f,\"wh\":%.2f}",
      k ? "," : "", k + 1, NOM_VOIE[k], i, p, s, pf, energieWh[k]);
  }
  snprintf(charge + len, sizeof(charge) - len, "]}");

  if (mqtt.connected()) {
    if (!mqtt.publish(sujetMesures, charge)) Serial.println("[mqtt] envoi refuse (taille ?)");
  }
  if (diagSerie) Serial.println(charge);
  memset(&cumul, 0, sizeof(cumul));
}

// ---------------------------------------------------------------------------
//  Commandes série (115200 bauds, fin de ligne « Nouvelle ligne »)
// ---------------------------------------------------------------------------
void afficherAide() {
  Serial.println(F(
    "Commandes :\n"
    "  aide              cette aide\n"
    "  etat              valeurs et coefficients actuels\n"
    "  diag              active/coupe l'affichage detaille chaque seconde\n"
    "  cal i1 4.20       pince 1 : courant de reference lu (A) -> ajuste ICAL\n"
    "  cal v 231.5       tension de reference lue au multimetre (V) -> ajuste VCAL\n"
    "  cal ph 1.10       fixe PHASECAL (1.0 = sans correction)\n"
    "  cal bruit auto    pinces VIDES : mesure le bruit de chaque voie (2 s)\n"
    "  cal bruit 0       supprime la correction de bruit (toutes les voies)\n"
    "  cal set i2 29.4   fixe directement un coefficient (i1..i3, v)\n"
    "  cal reset         revient aux valeurs de config.h\n"
    "  zero              remet les compteurs d'energie a zero"));
}

void afficherEtat() {
  Serial.printf("FW %s  id=%s  ech/fenetre=%d  retards=%d  VMID=%d mV\n",
    VERSION_FW, DEVICE_ID, derniere.nbEch, derniere.nbRetards, derniere.vmidMv);
  Serial.printf("Tension %.1f V (%s)  VCAL=%.3f  PHASECAL=%.3f\n",
    derniere.vrms, derniere.vMesuree ? "mesuree" : "nominale, estimee", cal.vcal, cal.phasecal);
  if (PIN_TENSION >= 0) {
    Serial.printf("  tension calculee %.1f V (valide au-dessus de %.0f V)\n", derniere.vrmsBrut, TENSION_MIN_VALIDE);
    for (int k = 0; k < NB_VOIES; k++)
      if (derniere.s[k] > 1) Serial.printf("  voie %d : facteur de puissance %.2f\n", k + 1, derniere.p[k] / derniere.s[k]);
  }
  if (PIN_TENSION >= 0)
  {
    Serial.printf("  entree tension brute min/max = %d / %d mV\n", derniere.minMv[0], derniere.maxMv[0]);
    if (derniere.minMv[0] < 150 || derniere.maxMv[0] > 3000)
      Serial.println("  /!\\ tension proche des limites de l'ADC : risque d'ecretage, la mesure sera fausse");
  }
  for (int k = 0; k < NB_VOIES; k++) {
    Serial.printf("Voie %d %-10s I=%.3f A (brut %.3f, bruit %.3f)  P=%.1f W  S=%.1f VA  ICAL=%.3f  ADC %d..%d mV  E=%.1f Wh\n",
      k + 1, NOM_VOIE[k], derniere.irms[k], derniere.irmsBrut[k], cal.bruitA[k], derniere.p[k], derniere.s[k], cal.ical[k],
      derniere.minMv[k + 1], derniere.maxMv[k + 1], energieWh[k]);
    if (derniere.minMv[k + 1] < 150 || derniere.maxMv[k + 1] > 3000)
      Serial.println("  /!\\ signal proche des limites de l'ADC : risque d'ecretage");
  }
}

void traiterCommande(String l) {
  l.trim();
  l.toLowerCase();
  if (l.length() == 0) return;
  if (l == "aide" || l == "help" || l == "?") { afficherAide(); return; }
  if (l == "etat") { afficherEtat(); return; }
  if (l == "diag") { diagSerie = !diagSerie; Serial.printf("diag %s\n", diagSerie ? "on" : "off"); return; }
  if (l == "zero") { for (int k = 0; k < NB_VOIES; k++) energieWh[k] = 0; Serial.println("energie remise a zero"); return; }
  if (l == "cal reset") {
    calibrageParDefaut(); sauverCalibrage();
    Serial.println("calibrage remis aux valeurs de config.h"); return;
  }
  if (l == "cal bruit auto") {
    Serial.println("mesure du bruit, pinces vides, 2 s...");
    double somme[NB_VOIES] = {0};
    Fenetre f;
    for (int r = 0; r < 10; r++) {
      mesurerFenetre(f);
      for (int k = 0; k < NB_VOIES; k++) somme[k] += (double)f.irmsBrut[k] * f.irmsBrut[k];
    }
    for (int k = 0; k < NB_VOIES; k++) {
      cal.bruitA[k] = (float)sqrt(somme[k] / 10);    // moyenne quadratique
      Serial.printf("bruit voie %d = %.3f A\n", k + 1, cal.bruitA[k]);
      if (cal.bruitA[k] > 0.5f)
        Serial.println("  /!\\ bruit eleve : pince vraiment vide ? alimentation USB du PC ? fils de pince le long de cables secteur ?");
    }
    sauverCalibrage();
    Serial.println("enregistre en memoire flash");
    return;
  }
  char a[8] = {0}, b[8] = {0}; float x = 0;
  if (sscanf(l.c_str(), "cal set %7s %f", a, &x) == 2 && x > 0) {
    if (a[0] == 'i' && a[1] >= '1' && a[1] < '1' + NB_VOIES) cal.ical[a[1] - '1'] = x;
    else if (strcmp(a, "v") == 0) cal.vcal = x;
    else { Serial.println("coefficient inconnu"); return; }
    sauverCalibrage(); afficherEtat(); return;
  }
  if (sscanf(l.c_str(), "cal %7s %f", b, &x) == 2) {
    if (b[0] == 'i' && b[1] >= '1' && b[1] < '1' + NB_VOIES) {
      const int k = b[1] - '1';
      // on calibre sur la valeur AVANT plancher de bruit : un plancher trop haut ne bloque pas
      if (derniere.irmsBrut[k] < 0.2f) {
        Serial.printf("courant mesure trop faible (%.3f A) : pince fermee autour d'UN seul fil ? charge d'au moins 1 A ?\n", derniere.irmsBrut[k]);
        return;
      }
      cal.ical[k] *= x / derniere.irmsBrut[k];
      Serial.printf("ICAL voie %d = %.3f\n", k + 1, cal.ical[k]);
    } else if (strcmp(b, "v") == 0) {
      // calibrage sur la valeur brute : marche même si le coefficient de départ est très faux
      if (PIN_TENSION < 0 || derniere.vrmsBrut < 1.0f) {
        Serial.println("pas de tension mesuree : PIN_TENSION = -1 ou transfo non branche");
        return;
      }
      cal.vcal *= x / derniere.vrmsBrut;
      Serial.printf("VCAL = %.3f\n", cal.vcal);
    } else if (strcmp(b, "ph") == 0) {
      cal.phasecal = x;
    } else if (strcmp(b, "bruit") == 0) {
      for (int k = 0; k < NB_VOIES; k++) cal.bruitA[k] = x;
    } else { Serial.println("commande inconnue, taper : aide"); return; }
    sauverCalibrage();
    Serial.println("enregistre en memoire flash");
    return;
  }
  Serial.println("commande inconnue, taper : aide");
}

// ---------------------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.printf("\nCapteur courant ESP32 - firmware %s\n", VERSION_FW);

  analogReadResolution(12);
  analogSetAttenuation(ADC_11db);           // plage ~0,15 a ~3,1 V
  idDemarrage = esp_random();

  chargerCalibrage();

  oled.setI2CAddress(OLED_ADRESSE * 2);     // U8g2 attend l'adresse sur 8 bits
  oled.begin();
  oled.clearBuffer();
  oled.setFont(u8g2_font_6x10_tf);
  oled.drawStr(0, 10, "Capteur");
  oled.drawStr(0, 22, "courant");
  oled.drawStr(0, 34, "v" VERSION_FW);
  oled.sendBuffer();

  snprintf(sujetMesures, sizeof(sujetMesures), "%s/%s/mesures", MQTT_PREFIXE, DEVICE_ID);
  snprintf(sujetEtat, sizeof(sujetEtat), "%s/%s/etat", MQTT_PREFIXE, DEVICE_ID);
  mqtt.setServer(MQTT_SERVEUR, MQTT_PORT);
  mqtt.setBufferSize(1024);                 // messages JSON et annonces Home Assistant

  WiFi.mode(WIFI_STA);
  WiFi.setHostname("capteur-" DEVICE_ID);
  WiFi.begin(WIFI_SSID, WIFI_MDP);
  dernierEssaiWifiMs = millis();

  memset(&cumul, 0, sizeof(cumul));
  afficherAide();
}

void loop() {
  static uint32_t derniereMesureMs = 0, dernierEnvoiMs = 0;
  static String tampon;

  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') { traiterCommande(tampon); tampon = ""; }
    else if (tampon.length() < 60) tampon += c;
  }

  gererReseau();

  const uint32_t maintenant = millis();
  if (maintenant - derniereMesureMs >= MESURE_TOUTES_MS) {
    const uint32_t dtMs = derniereMesureMs ? maintenant - derniereMesureMs : 0;
    derniereMesureMs = maintenant;
    mesurerFenetre(derniere);

    // énergie : la puissance de la fenêtre vaut pour toute la seconde écoulée
    for (int k = 0; k < NB_VOIES; k++) energieWh[k] += derniere.p[k] * dtMs / 3600000.0;

    cumul.v += derniere.vrms;
    cumul.vMesuree = derniere.vMesuree;
    for (int k = 0; k < NB_VOIES; k++) {
      cumul.i[k] += derniere.irms[k]; cumul.p[k] += derniere.p[k]; cumul.s[k] += derniere.s[k];
    }
    cumul.n++;

    if (diagSerie) afficherEtat();
    afficher();
  }

  if (maintenant - dernierEnvoiMs >= ENVOI_TOUTES_S * 1000UL) {
    dernierEnvoiMs = maintenant;
    envoyer();
  }
}
