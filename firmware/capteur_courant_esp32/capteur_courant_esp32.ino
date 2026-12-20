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
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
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

#define VERSION_FW "0.2.0"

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
#if !ENVOI_MQTT
  return;                                   // version cloud seule : rien d'autre à maintenir
#endif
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

// ---------------------------------------------------------------------------
//  Envoi HTTPS vers le service cloud (version sans Raspberry)
// ---------------------------------------------------------------------------
//  Le certificat du serveur est vérifié avec les autorités racines utilisées par
//  Cloudflare pour ses certificats (Let's Encrypt, Google Trust Services, SSL.com,
//  liste https://developers.cloudflare.com/ssl/reference/certificate-authorities/).
//  Certificats copiés du magasin Mozilla (paquet certifi 2026.11.20).
static const char AUTORITES_RACINES[] = R"PEM(
// Certum Trusted Network CA
-----BEGIN CERTIFICATE-----
MIIDuzCCAqOgAwIBAgIDBETAMA0GCSqGSIb3DQEBBQUAMH4xCzAJBgNVBAYTAlBM
MSIwIAYDVQQKExlVbml6ZXRvIFRlY2hub2xvZ2llcyBTLkEuMScwJQYDVQQLEx5D
ZXJ0dW0gQ2VydGlmaWNhdGlvbiBBdXRob3JpdHkxIjAgBgNVBAMTGUNlcnR1bSBU
cnVzdGVkIE5ldHdvcmsgQ0EwHhcNMDgxMDIyMTIwNzM3WhcNMjkxMjMxMTIwNzM3
WjB+MQswCQYDVQQGEwJQTDEiMCAGA1UEChMZVW5pemV0byBUZWNobm9sb2dpZXMg
Uy5BLjEnMCUGA1UECxMeQ2VydHVtIENlcnRpZmljYXRpb24gQXV0aG9yaXR5MSIw
IAYDVQQDExlDZXJ0dW0gVHJ1c3RlZCBOZXR3b3JrIENBMIIBIjANBgkqhkiG9w0B
AQEFAAOCAQ8AMIIBCgKCAQEA4/t9o3K6wvDJFIf1awFO4W5AB7ptJ11/91sts1rH
UV+rpDKmYYe2bg+G0jACl/jXaVehGDldamR5xgFZrDwxSjh80gTSSyjoIF87B6LM
TXPb865Px1bVWqeWifrzq2jUI4ZZJ88JJ7ysbnKDHDBy3+Ci6dLhdHUZvSqeexVU
BBvXQzmtVSjF4hq79MDkrjhJM8x2hZ85RdKknvISjFH4fOQtf/WsX+sWn7Et0brM
kUJ3TCXJkDhv2/DM+44el1k+1WBO5gUo7Ul5E0u6SNsv+XLTOcr+H9g0cvW0QM8x
AcPs3hEtF10fuFDRXhmnad4HMyjKUJX5p1TLVIZQRan5SQIDAQABo0IwQDAPBgNV
HRMBAf8EBTADAQH/MB0GA1UdDgQWBBQIds3LB/8k9sXN7buQvOKEN0Z19zAOBgNV
HQ8BAf8EBAMCAQYwDQYJKoZIhvcNAQEFBQADggEBAKaorSLOAT2mo/9i0Eidi15y
sHhE49wcrwn9I0j6vSrEuVUEtRCjjSfeC4Jj0O7eDDd5QVsisrCaQVymcODU0HfL
I9MA4GxWL+FpDQ3Zqr8hgVDZBqWo/5U30Kr+4rP1mS1FhIrlQgnXdAIv94nYmem8
J9RHjboNRhx3zxSkHLmkMcScKHQDNP8zGSal6Q10tz6XxnboJ5ajZt3hrvJBW8qY
VoNzcOSGGtIxQbovvi0TWnZvTuhOgQ4/WwMioBK+ZlgRSssDxLQqKi2WF+A5VLxI
03YnnZotBqbJ7DnSq9ufmgsnAjUpsUCV5/nonFWIGUbWtzT1fs45mtk48VH3Tyw=
-----END CERTIFICATE-----
// ISRG Root X1
-----BEGIN CERTIFICATE-----
MIIFazCCA1OgAwIBAgIRAIIQz7DSQONZRGPgu2OCiwAwDQYJKoZIhvcNAQELBQAw
TzELMAkGA1UEBhMCVVMxKTAnBgNVBAoTIEludGVybmV0IFNlY3VyaXR5IFJlc2Vh
cmNoIEdyb3VwMRUwEwYDVQQDEwxJU1JHIFJvb3QgWDEwHhcNMTUwNjA0MTEwNDM4
WhcNMzUwNjA0MTEwNDM4WjBPMQswCQYDVQQGEwJVUzEpMCcGA1UEChMgSW50ZXJu
ZXQgU2VjdXJpdHkgUmVzZWFyY2ggR3JvdXAxFTATBgNVBAMTDElTUkcgUm9vdCBY
MTCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBAK3oJHP0FDfzm54rVygc
h77ct984kIxuPOZXoHj3dcKi/vVqbvYATyjb3miGbESTtrFj/RQSa78f0uoxmyF+
0TM8ukj13Xnfs7j/EvEhmkvBioZxaUpmZmyPfjxwv60pIgbz5MDmgK7iS4+3mX6U
A5/TR5d8mUgjU+g4rk8Kb4Mu0UlXjIB0ttov0DiNewNwIRt18jA8+o+u3dpjq+sW
T8KOEUt+zwvo/7V3LvSye0rgTBIlDHCNAymg4VMk7BPZ7hm/ELNKjD+Jo2FR3qyH
B5T0Y3HsLuJvW5iB4YlcNHlsdu87kGJ55tukmi8mxdAQ4Q7e2RCOFvu396j3x+UC
B5iPNgiV5+I3lg02dZ77DnKxHZu8A/lJBdiB3QW0KtZB6awBdpUKD9jf1b0SHzUv
KBds0pjBqAlkd25HN7rOrFleaJ1/ctaJxQZBKT5ZPt0m9STJEadao0xAH0ahmbWn
OlFuhjuefXKnEgV4We0+UXgVCwOPjdAvBbI+e0ocS3MFEvzG6uBQE3xDk3SzynTn
jh8BCNAw1FtxNrQHusEwMFxIt4I7mKZ9YIqioymCzLq9gwQbooMDQaHWBfEbwrbw
qHyGO0aoSCqI3Haadr8faqU9GY/rOPNk3sgrDQoo//fb4hVC1CLQJ13hef4Y53CI
rU7m2Ys6xt0nUW7/vGT1M0NPAgMBAAGjQjBAMA4GA1UdDwEB/wQEAwIBBjAPBgNV
HRMBAf8EBTADAQH/MB0GA1UdDgQWBBR5tFnme7bl5AFzgAiIyBpY9umbbjANBgkq
hkiG9w0BAQsFAAOCAgEAVR9YqbyyqFDQDLHYGmkgJykIrGF1XIpu+ILlaS/V9lZL
ubhzEFnTIZd+50xx+7LSYK05qAvqFyFWhfFQDlnrzuBZ6brJFe+GnY+EgPbk6ZGQ
3BebYhtF8GaV0nxvwuo77x/Py9auJ/GpsMiu/X1+mvoiBOv/2X/qkSsisRcOj/KK
NFtY2PwByVS5uCbMiogziUwthDyC3+6WVwW6LLv3xLfHTjuCvjHIInNzktHCgKQ5
ORAzI4JMPJ+GslWYHb4phowim57iaztXOoJwTdwJx4nLCgdNbOhdjsnvzqvHu7Ur
TkXWStAmzOVyyghqpZXjFaH3pO3JLF+l+/+sKAIuvtd7u+Nxe5AW0wdeRlN8NwdC
jNPElpzVmbUq4JUagEiuTDkHzsxHpFKVK7q4+63SM1N95R1NbdWhscdCb+ZAJzVc
oyi3B43njTOQ5yOf+1CceWxG1bQVs5ZufpsMljq4Ui0/1lvh+wjChP4kqKOJ2qxq
4RgqsahDYVvTH9w7jXbyLeiNdd8XM2w9U/t7y0Ff/9yi0GE44Za4rF2LN9d11TPA
mRGunUHBcnWEvgJBQl9nJEiU0Zsnvgc/ubhPgXRR4Xq37Z0j4r7g1SgEEzwxA57d
emyPxgcYxn/eR44/KJ4EBs+lVDR3veyJm+kXQ99b21/+jh5Xos1AnX5iItreGCc=
-----END CERTIFICATE-----
// SSL.com Root Certification Authority ECC
-----BEGIN CERTIFICATE-----
MIICjTCCAhSgAwIBAgIIdebfy8FoW6gwCgYIKoZIzj0EAwIwfDELMAkGA1UEBhMC
VVMxDjAMBgNVBAgMBVRleGFzMRAwDgYDVQQHDAdIb3VzdG9uMRgwFgYDVQQKDA9T
U0wgQ29ycG9yYXRpb24xMTAvBgNVBAMMKFNTTC5jb20gUm9vdCBDZXJ0aWZpY2F0
aW9uIEF1dGhvcml0eSBFQ0MwHhcNMTYwMjEyMTgxNDAzWhcNNDEwMjEyMTgxNDAz
WjB8MQswCQYDVQQGEwJVUzEOMAwGA1UECAwFVGV4YXMxEDAOBgNVBAcMB0hvdXN0
b24xGDAWBgNVBAoMD1NTTCBDb3Jwb3JhdGlvbjExMC8GA1UEAwwoU1NMLmNvbSBS
b290IENlcnRpZmljYXRpb24gQXV0aG9yaXR5IEVDQzB2MBAGByqGSM49AgEGBSuB
BAAiA2IABEVuqVDEpiM2nl8ojRfLliJkP9x6jh3MCLOicSS6jkm5BBtHllirLZXI
7Z4INcgn64mMU1jrYor+8FsPazFSY0E7ic3s7LaNGdM0B9y7xgZ/wkWV7Mt/qCPg
CemB+vNH06NjMGEwHQYDVR0OBBYEFILRhXMw5zUE044CkvvlpNHEIejNMA8GA1Ud
EwEB/wQFMAMBAf8wHwYDVR0jBBgwFoAUgtGFczDnNQTTjgKS++Wk0cQh6M0wDgYD
VR0PAQH/BAQDAgGGMAoGCCqGSM49BAMCA2cAMGQCMG/n61kRpGDPYbCWe+0F+S8T
kdzt5fxQaxFGRrMcIQBiu77D5+jNB5n5DQtdcj7EqgIwH7y6C+IwJPt8bYBVCpk+
gA0z5Wajs6O7pdWLjwkspl1+4vAHCGht0nxpbl/f5Wpl
-----END CERTIFICATE-----
// ISRG Root X2
-----BEGIN CERTIFICATE-----
MIICGzCCAaGgAwIBAgIQQdKd0XLq7qeAwSxs6S+HUjAKBggqhkjOPQQDAzBPMQsw
CQYDVQQGEwJVUzEpMCcGA1UEChMgSW50ZXJuZXQgU2VjdXJpdHkgUmVzZWFyY2gg
R3JvdXAxFTATBgNVBAMTDElTUkcgUm9vdCBYMjAeFw0yMDA5MDQwMDAwMDBaFw00
MDA5MTcxNjAwMDBaME8xCzAJBgNVBAYTAlVTMSkwJwYDVQQKEyBJbnRlcm5ldCBT
ZWN1cml0eSBSZXNlYXJjaCBHcm91cDEVMBMGA1UEAxMMSVNSRyBSb290IFgyMHYw
EAYHKoZIzj0CAQYFK4EEACIDYgAEzZvVn4CDCuwJSvMWSj5cz3es3mcFDR0HttwW
+1qLFNvicWDEukWVEYmO6gbf9yoWHKS5xcUy4APgHoIYOIvXRdgKam7mAHf7AlF9
ItgKbppbd9/w+kHsOdx1ymgHDB/qo0IwQDAOBgNVHQ8BAf8EBAMCAQYwDwYDVR0T
AQH/BAUwAwEB/zAdBgNVHQ4EFgQUfEKWrt5LSDv6kviejM9ti6lyN5UwCgYIKoZI
zj0EAwMDaAAwZQIwe3lORlCEwkSHRhtFcP9Ymd70/aTSVaYgLXTWNLxBo1BfASdW
tL4ndQavEi51mI38AjEAi/V3bNTIZargCyzuFJ0nN6T5U6VR5CmD1/iQMVtCnwr1
/q4AaOeMSQ+2b1tbFfLn
-----END CERTIFICATE-----
// GTS Root R1
-----BEGIN CERTIFICATE-----
MIIFVzCCAz+gAwIBAgINAgPlk28xsBNJiGuiFzANBgkqhkiG9w0BAQwFADBHMQsw
CQYDVQQGEwJVUzEiMCAGA1UEChMZR29vZ2xlIFRydXN0IFNlcnZpY2VzIExMQzEU
MBIGA1UEAxMLR1RTIFJvb3QgUjEwHhcNMTYwNjIyMDAwMDAwWhcNMzYwNjIyMDAw
MDAwWjBHMQswCQYDVQQGEwJVUzEiMCAGA1UEChMZR29vZ2xlIFRydXN0IFNlcnZp
Y2VzIExMQzEUMBIGA1UEAxMLR1RTIFJvb3QgUjEwggIiMA0GCSqGSIb3DQEBAQUA
A4ICDwAwggIKAoICAQC2EQKLHuOhd5s73L+UPreVp0A8of2C+X0yBoJx9vaMf/vo
27xqLpeXo4xL+Sv2sfnOhB2x+cWX3u+58qPpvBKJXqeqUqv4IyfLpLGcY9vXmX7w
Cl7raKb0xlpHDU0QM+NOsROjyBhsS+z8CZDfnWQpJSMHobTSPS5g4M/SCYe7zUjw
TcLCeoiKu7rPWRnWr4+wB7CeMfGCwcDfLqZtbBkOtdh+JhpFAz2weaSUKK0Pfybl
qAj+lug8aJRT7oM6iCsVlgmy4HqMLnXWnOunVmSPlk9orj2XwoSPwLxAwAtcvfaH
szVsrBhQf4TgTM2S0yDpM7xSma8ytSmzJSq0SPly4cpk9+aCEI3oncKKiPo4Zor8
Y/kB+Xj9e1x3+naH+uzfsQ55lVe0vSbv1gHR6xYKu44LtcXFilWr06zqkUspzBmk
MiVOKvFlRNACzqrOSbTqn3yDsEB750Orp2yjj32JgfpMpf/VjsPOS+C12LOORc92
wO1AK/1TD7Cn1TsNsYqiA94xrcx36m97PtbfkSIS5r762DL8EGMUUXLeXdYWk70p
aDPvOmbsB4om3xPXV2V4J95eSRQAogB/mqghtqmxlbCluQ0WEdrHbEg8QOB+DVrN
VjzRlwW5y0vtOUucxD/SVRNuJLDWcfr0wbrM7Rv1/oFB2ACYPTrIrnqYNxgFlQID
AQABo0IwQDAOBgNVHQ8BAf8EBAMCAYYwDwYDVR0TAQH/BAUwAwEB/zAdBgNVHQ4E
FgQU5K8rJnEaK0gnhS9SZizv8IkTcT4wDQYJKoZIhvcNAQEMBQADggIBAJ+qQibb
C5u+/x6Wki4+omVKapi6Ist9wTrYggoGxval3sBOh2Z5ofmmWJyq+bXmYOfg6LEe
QkEzCzc9zolwFcq1JKjPa7XSQCGYzyI0zzvFIoTgxQ6KfF2I5DUkzps+GlQebtuy
h6f88/qBVRRiClmpIgUxPoLW7ttXNLwzldMXG+gnoot7TiYaelpkttGsN/H9oPM4
7HLwEXWdyzRSjeZ2axfG34arJ45JK3VmgRAhpuo+9K4l/3wV3s6MJT/KYnAK9y8J
ZgfIPxz88NtFMN9iiMG1D53Dn0reWVlHxYciNuaCp+0KueIHoI17eko8cdLiA6Ef
MgfdG+RCzgwARWGAtQsgWSl4vflVy2PFPEz0tv/bal8xa5meLMFrUKTX5hgUvYU/
Z6tGn6D/Qqc6f1zLXbBwHSs09dR2CQzreExZBfMzQsNhFRAbd03OIozUhfJFfbdT
6u9AWpQKXCBfTkBdYiJ23//OYb2MI3jSNwLgjt7RETeJ9r/tSQdirpLsQBqvFAnZ
0E6yove+7u7Y/9waLd64NnHi/Hm3lCXRSHNboTXns5lndcEZOitHTtNCjv0xyBZm
2tIMPNuzjsmhDYAPexZ3FL//2wmUspO8IFgV6dtxQ/PeEMMA3KgqlbbC1j+Qa3bb
bP6MvPJwNQzcmRk13NfIRmPVNnGuV/u3gm3c
-----END CERTIFICATE-----
// GTS Root R4
-----BEGIN CERTIFICATE-----
MIICCTCCAY6gAwIBAgINAgPlwGjvYxqccpBQUjAKBggqhkjOPQQDAzBHMQswCQYD
VQQGEwJVUzEiMCAGA1UEChMZR29vZ2xlIFRydXN0IFNlcnZpY2VzIExMQzEUMBIG
A1UEAxMLR1RTIFJvb3QgUjQwHhcNMTYwNjIyMDAwMDAwWhcNMzYwNjIyMDAwMDAw
WjBHMQswCQYDVQQGEwJVUzEiMCAGA1UEChMZR29vZ2xlIFRydXN0IFNlcnZpY2Vz
IExMQzEUMBIGA1UEAxMLR1RTIFJvb3QgUjQwdjAQBgcqhkjOPQIBBgUrgQQAIgNi
AATzdHOnaItgrkO4NcWBMHtLSZ37wWHO5t5GvWvVYRg1rkDdc/eJkTBa6zzuhXyi
QHY7qca4R9gq55KRanPpsXI5nymfopjTX15YhmUPoYRlBtHci8nHc8iMai/lxKvR
HYqjQjBAMA4GA1UdDwEB/wQEAwIBhjAPBgNVHRMBAf8EBTADAQH/MB0GA1UdDgQW
BBSATNbrdP9JNqPV2Py1PsVq8JQdjDAKBggqhkjOPQQDAwNpADBmAjEA6ED/g94D
9J+uHXqnLrmvT/aDHQ4thQEd0dlq7A/Cr8deVl5c1RxYIigL9zC2L7F8AjEA8GE8
p/SgguMh1YQdc4acLa/KNJvxn7kjNuK8YAOdgLOaVsjh4rsUecrNIdSUtUlD
-----END CERTIFICATE-----
// SSL.com TLS RSA Root CA 2022
-----BEGIN CERTIFICATE-----
MIIFiTCCA3GgAwIBAgIQb77arXO9CEDii02+1PdbkTANBgkqhkiG9w0BAQsFADBO
MQswCQYDVQQGEwJVUzEYMBYGA1UECgwPU1NMIENvcnBvcmF0aW9uMSUwIwYDVQQD
DBxTU0wuY29tIFRMUyBSU0EgUm9vdCBDQSAyMDIyMB4XDTIyMDgyNTE2MzQyMloX
DTQ2MDgxOTE2MzQyMVowTjELMAkGA1UEBhMCVVMxGDAWBgNVBAoMD1NTTCBDb3Jw
b3JhdGlvbjElMCMGA1UEAwwcU1NMLmNvbSBUTFMgUlNBIFJvb3QgQ0EgMjAyMjCC
AiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBANCkCXJPQIgSYT41I57u9nTP
L3tYPc48DRAokC+X94xI2KDYJbFMsBFMF3NQ0CJKY7uB0ylu1bUJPiYYf7ISf5OY
t6/wNr/y7hienDtSxUcZXXTzZGbVXcdotL8bHAajvI9AI7YexoS9UcQbOcGV0ins
S657Lb85/bRi3pZ7QcacoOAGcvvwB5cJOYF0r/c0WRFXCsJbwST0MXMwgsadugL3
PnxEX4MN8/HdIGkWCVDi1FW24IBydm5MR7d1VVm0U3TZlMZBrViKMWYPHqIbKUBO
L9975hYsLfy/7PO0+r4Y9ptJ1O4Fbtk085zx7AGL0SDGD6C1vBdOSHtRwvzpXGk3
R2azaPgVKPC506QVzFpPulJwoxJF3ca6TvvC0PeoUidtbnm1jPx7jMEWTO6Af77w
dr5BUxIzrlo4QqvXDz5BjXYHMtWrifZOZ9mxQnUjbvPNQrL8VfVThxc7wDNY8VLS
+YCk8OjwO4s4zKTGkH8PnP2L0aPP2oOnaclQNtVcBdIKQXTbYxE3waWglksejBYS
d66UNHsef8JmAOSqg+qKkK3ONkRN0VHpvB/zagX9wHQfJRlAUW7qglFA35u5CCoG
AtUjHBPW6dvbxrB6y3snm/vg1UYk7RBLY0ulBY+6uB0rpvqR4pJSvezrZ5dtmi2f
gTIFZzL7SAg/2SW4BCUvAgMBAAGjYzBhMA8GA1UdEwEB/wQFMAMBAf8wHwYDVR0j
BBgwFoAU+y437uOEeicuzRk1sTN8/9REQrkwHQYDVR0OBBYEFPsuN+7jhHonLs0Z
NbEzfP/UREK5MA4GA1UdDwEB/wQEAwIBhjANBgkqhkiG9w0BAQsFAAOCAgEAjYlt
hEUY8U+zoO9opMAdrDC8Z2awms22qyIZZtM7QbUQnRC6cm4pJCAcAZli05bg4vsM
QtfhWsSWTVTNj8pDU/0quOr4ZcoBwq1gaAafORpR2eCNJvkLTqVTJXojpBzOCBvf
R4iyrT7gJ4eLSYwfqUdYe5byiB0YrrPRpgqU+tvT5TgKa3kSM/tKWTcWQA673vWJ
DPFs0/dRa1419dvAJuoSc06pkZCmF8NsLzjUo3KUQyxi4U5cMj29TH0ZR6LDSeeW
P4+a0zvkEdiLA9z2tmBVGKaBUfPhqBVq6+AL8BQx1rmMRTqoENjwuSfr98t67wVy
lrXEj5ZzxOhWc5y8aVFjvO9nHEMaX3cZHxj4HCUp+UmZKbaSPaKDN7EgkaibMOlq
bLQjk2UEqxHzDh1TJElTHaE/nUiSEeJ9DU/1172iWD54nR4fK/4huxoTtrEoZP2w
AgDHbICivRZQIA9ygV/MlP+7mea6kMvq+cYMwq7FGc4zoWtcu358NFcXrfA/rs3q
r5nsLFR+jM4uElZI7xc7P0peYNLcdDa8pUNjyw9bowJWCZ4kLOGGgYz+qxcs+sji
Mho6/4UIyYOf8kpIEFR3N+2ivEC+5BB09+Rbu7nzifmPQdjH5FCQNYA+HLhNkNPU
98OwoX6EyneSMSy4kLGCenROmxMmtNVQZlR4rmA=
-----END CERTIFICATE-----
// SSL.com TLS ECC Root CA 2022
-----BEGIN CERTIFICATE-----
MIICOjCCAcCgAwIBAgIQFAP1q/s3ixdAW+JDsqXRxDAKBggqhkjOPQQDAzBOMQsw
CQYDVQQGEwJVUzEYMBYGA1UECgwPU1NMIENvcnBvcmF0aW9uMSUwIwYDVQQDDBxT
U0wuY29tIFRMUyBFQ0MgUm9vdCBDQSAyMDIyMB4XDTIyMDgyNTE2MzM0OFoXDTQ2
MDgxOTE2MzM0N1owTjELMAkGA1UEBhMCVVMxGDAWBgNVBAoMD1NTTCBDb3Jwb3Jh
dGlvbjElMCMGA1UEAwwcU1NMLmNvbSBUTFMgRUNDIFJvb3QgQ0EgMjAyMjB2MBAG
ByqGSM49AgEGBSuBBAAiA2IABEUpNXP6wrgjzhR9qLFNoFs27iosU8NgCTWyJGYm
acCzldZdkkAZDsalE3D07xJRKF3nzL35PIXBz5SQySvOkkJYWWf9lCcQZIxPBLFN
SeR7T5v15wj4A4j3p8OSSxlUgaNjMGEwDwYDVR0TAQH/BAUwAwEB/zAfBgNVHSME
GDAWgBSJjy+j6CugFFR781a4Jl9nOAuc0DAdBgNVHQ4EFgQUiY8vo+groBRUe/NW
uCZfZzgLnNAwDgYDVR0PAQH/BAQDAgGGMAoGCCqGSM49BAMDA2gAMGUCMFXjIlbp
15IkWE8elDIPDAI2wv2sdDJO4fscgIijzPvX6yv/N33w7deedWo1dlJF4AIxAMeN
b0Igj762TVntd00pxCAgRWSGOlDGxK0tk/UYfXLtqc/ErFc2KAhl3zx5Zn6g6g==
-----END CERTIFICATE-----
)PEM";

#if ENVOI_HTTPS
WiFiClientSecure clientTls;
uint32_t nbEnvoisHttpsOk = 0, nbEnvoisHttpsEchec = 0;
int dernierCodeHttps = 0;

void envoyerHttps(const char *charge) {
  if (WiFi.status() != WL_CONNECTED) return;
  HTTPClient http;
  http.setReuse(true);                       // garde la connexion TLS entre deux envois
  http.setTimeout(HTTPS_DELAI_MS);
  http.setConnectTimeout(HTTPS_DELAI_MS);
  if (!http.begin(clientTls, CLOUD_URL)) {
    Serial.println("[https] adresse CLOUD_URL invalide");
    nbEnvoisHttpsEchec++;
    return;
  }
  http.addHeader("Content-Type", "application/json");
  http.addHeader("Authorization", String("Bearer ") + CLOUD_CLE);
  if (strlen(CLOUD_ACCESS_ID) > 0) {
    http.addHeader("CF-Access-Client-Id", CLOUD_ACCESS_ID);
    http.addHeader("CF-Access-Client-Secret", CLOUD_ACCESS_SECRET);
  }
  dernierCodeHttps = http.POST((uint8_t *)charge, strlen(charge));
  if (dernierCodeHttps >= 200 && dernierCodeHttps < 300) {
    nbEnvoisHttpsOk++;
  } else {
    nbEnvoisHttpsEchec++;
    Serial.printf("[https] echec, code %d %s\n", dernierCodeHttps,
                  dernierCodeHttps < 0 ? http.errorToString(dernierCodeHttps).c_str() : "");
    clientTls.stop();                        // repartir d'une connexion propre au prochain envoi
  }
  http.end();
}
#endif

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

#if ENVOI_MQTT
  if (mqtt.connected()) {
    if (!mqtt.publish(sujetMesures, charge)) Serial.println("[mqtt] envoi refuse (taille ?)");
  }
#endif
#if ENVOI_HTTPS
  envoyerHttps(charge);
#endif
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
#if ENVOI_HTTPS
  Serial.printf("Cloud : %lu envois OK, %lu echecs, dernier code %d\n",
    (unsigned long)nbEnvoisHttpsOk, (unsigned long)nbEnvoisHttpsEchec, dernierCodeHttps);
#endif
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
#if ENVOI_MQTT
  mqtt.setServer(MQTT_SERVEUR, MQTT_PORT);
  mqtt.setBufferSize(1024);                 // messages JSON et annonces Home Assistant
#endif
#if ENVOI_HTTPS
  clientTls.setCACert(AUTORITES_RACINES);
  Serial.printf("Envoi HTTPS vers %s toutes les %d s\n", CLOUD_URL, ENVOI_TOUTES_S);
#endif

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
