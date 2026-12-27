// =============================================================================
//  Détecteur d'équipement : D1 mini + 1 pince SCT-013-030, une mesure par seconde
// =============================================================================
//  Carte : « LOLIN(WEMOS) D1 R2 & mini » (cœur ESP8266).
//  Bibliothèques : PubSubClient, et selon l'écran LiquidCrystal_I2C ou U8g2.
//  Réglages : config.h. Identifiants : secrets.h (copie de secrets.example.h).
//
//  AVANT de téléverser : sauvegarder l'ancien programme (README, partie 7).
//  Ne téléverser par USB que boîtier sorti du tableau et débranché de son alimentation.
//
//  Moniteur série à 115200 bauds, commandes :
//    etat        tout afficher
//    cal 8.70    régler le courant (valeur lue sur une pince ampèremétrique)
//    bruit       mesurer le bruit, pince ouverte ou débranchée du câble
//    reset       revenir aux réglages de config.h
// =============================================================================
#include <ArduinoOTA.h>
#include <EEPROM.h>
#include <ESP8266WiFi.h>
#include <PubSubClient.h>
#include <Wire.h>
#include "config.h"
#include "mesure.h"
#if ECRAN_LCD_I2C
  #include <LiquidCrystal_I2C.h>
#elif ECRAN_OLED_64X48
  #include <U8g2lib.h>
#endif
#if __has_include("secrets.h")
  #include "secrets.h"
#else
  #warning "secrets.h absent : le Wi-Fi ne se connectera pas"
  #include "secrets.example.h"
#endif

#define VERSION_FW "0.2.0"

struct Reglages { uint32_t marque; float ical, bruit; };
const uint32_t MARQUE = 0xDE7EC701;
Reglages reglages;

WiFiClient clientWifi;
PubSubClient mqtt(clientWifi);
char sujet[48];
uint32_t numeroDemarrage, sequence = 0, dernierEssaiMqtt = 0;
float courant = 0, pic = 0, courantBrut = 0;
int brutMin = 0, brutMax = 0;
bool ecretage = false, otaPret = false;

// -- réglages gardés en mémoire ------------------------------------------------
void sauver() { EEPROM.put(0, reglages); EEPROM.commit(); }
void parDefaut() { reglages = { MARQUE, ICAL_DEFAUT, 0 }; }

// -- mesure ----------------------------------------------------------------------
void servirReseau() {
  yield();
  if (mqtt.connected()) mqtt.loop();
  if (otaPret) ArduinoOTA.handle();
}

void mesurerUneSeconde() {
  float valeurs[NB_FENETRES];
  brutMin = 1023; brutMax = 0; ecretage = false;
  const float ampereParPoint = VOLTS_PLEINE_ECHELLE / 1023.0f * reglages.ical;
  for (int f = 0; f < NB_FENETRES; f++) {
    Fenetre fenetre;
    const uint32_t t0 = micros();
    uint32_t prochain = t0;
    while ((uint32_t)(micros() - t0) < FENETRE_US) {
      while ((int32_t)(micros() - prochain) < 0) { }
      prochain += PERIODE_ECH_US;
      fenetre.ajouter(analogRead(A0));
    }
    valeurs[f] = fenetre.efficace() * ampereParPoint;
    brutMin = min(brutMin, fenetre.mini);
    brutMax = max(brutMax, fenetre.maxi);
    ecretage = ecretage || fenetre.ecretee();
    servirReseau();
  }
  const Seconde s = resumer(valeurs, NB_FENETRES);
  courantBrut = s.mediane;
  courant = retirerBruit(s.mediane, reglages.bruit, SEUIL_BRUIT);
  pic = retirerBruit(s.maxi, reglages.bruit, SEUIL_BRUIT);
}

// -- écran -----------------------------------------------------------------------
#if ECRAN_LCD_I2C
LiquidCrystal_I2C lcd(LCD_ADRESSE, LCD_COLONNES, 2);
#elif ECRAN_OLED_64X48
U8G2_SSD1306_64X48_ER_F_HW_I2C oled(U8G2_R0, U8X8_PIN_NONE);
#endif

void demarrerEcran() {
  Wire.begin();                                   // D2 = SDA, D1 = SCL
  for (uint8_t a = 8; a < 120; a++) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) Serial.printf("[ecran] composant I2C trouve en 0x%02X\n", a);
  }
#if ECRAN_LCD_I2C
  lcd.init();
  lcd.backlight();
#elif ECRAN_OLED_64X48
  oled.begin();
#endif
}

void afficher() {
  const char *lien = ecretage ? "MAX!" : mqtt.connected() ? "ok" : "--";
#if ECRAN_LCD_I2C
  char l1[24], l2[24];
  snprintf(l1, sizeof(l1), "Courant : %.2fA", courant);
  snprintf(l2, sizeof(l2), "%.0f W  %s", courant * TENSION_ESTIMEE, lien);
  char ligne[LCD_COLONNES + 1];
  lcd.setCursor(0, 0); snprintf(ligne, sizeof(ligne), "%-*s", LCD_COLONNES, l1); lcd.print(ligne);
  lcd.setCursor(0, 1); snprintf(ligne, sizeof(ligne), "%-*s", LCD_COLONNES, l2); lcd.print(ligne);
#elif ECRAN_OLED_64X48
  char l1[24], l2[24];
  snprintf(l1, sizeof(l1), "%.2f A", courant);
  snprintf(l2, sizeof(l2), "%.0f W %s", courant * TENSION_ESTIMEE, lien);
  oled.clearBuffer();
  oled.setFont(u8g2_font_7x13B_tf); oled.drawStr(0, 18, l1);
  oled.setFont(u8g2_font_6x10_tf);  oled.drawStr(0, 38, l2);
  oled.sendBuffer();
#else
  (void)lien;
#endif
}

// -- réseau ----------------------------------------------------------------------
void gererReseau() {
  if (WiFi.status() != WL_CONNECTED) return;      // reconnexion automatique du cœur ESP8266
  if (!otaPret && strlen(OTA_MDP) > 0) {
    ArduinoOTA.setHostname("detecteur-" DEVICE_ID);
    ArduinoOTA.setPassword(OTA_MDP);
    ArduinoOTA.begin();
    otaPret = true;
  }
  if (mqtt.connected() || (dernierEssaiMqtt && millis() - dernierEssaiMqtt < 15000)) return;
  dernierEssaiMqtt = millis();
  if (mqtt.connect("detecteur-" DEVICE_ID, MQTT_UTIL, MQTT_MDP)) Serial.println("[mqtt] connecte");
  else Serial.printf("[mqtt] echec, code %d\n", mqtt.state());
}

void envoyer() {
  if (!mqtt.connected()) return;
  char msg[160];
  snprintf(msg, sizeof(msg), "{\"fw\":\"%s\",\"boot\":%u,\"seq\":%u,\"i\":%.3f,\"max\":%.3f,\"ecr\":%d}",
           VERSION_FW, numeroDemarrage, ++sequence, courant, pic, ecretage ? 1 : 0);
  mqtt.publish(sujet, msg);
}

// Même requête que l'ancien programme. Délais courts : une panne de la page PHP ne doit pas
// ralentir la mesure ; après un échec on attend une minute avant de réessayer.
void envoyerAncien() {
#if ANCIEN_ENVOI
  static uint32_t dernier = 0, attente = 0;
  if (WiFi.status() != WL_CONNECTED || millis() - dernier < attente) return;
  dernier = millis();
  WiFiClient client;
  client.setTimeout(300);
  if (!client.connect(ANCIEN_HOTE, ANCIEN_PORT)) {
    attente = 60000;
    Serial.println("[php] page injoignable");
    return;
  }
  attente = ANCIEN_TOUTES_S * 1000UL;
  client.printf("GET %s%.2f HTTP/1.1\r\nHost: %s\r\nConnection: close\r\n\r\n",
                ANCIEN_CHEMIN, courant, ANCIEN_HOTE);
  const uint32_t t0 = millis();                    // laisse la page finir avant de raccrocher
  while (client.connected() && !client.available() && millis() - t0 < 150) delay(5);
  client.stop();
#endif
}

// -- moniteur série ----------------------------------------------------------------
void etat() {
  Serial.printf("detecteur %s | %.3f A (brut %.3f) | pic %.3f A\n", VERSION_FW, courant, courantBrut, pic);
  Serial.printf("ical %.3f A/V | bruit %.3f A | A0 de %d a %d sur 1023%s\n", reglages.ical, reglages.bruit,
                brutMin, brutMax, ecretage ? " : SIGNAL AU MAXIMUM" : "");
  Serial.printf("wifi %s (%d dBm) | mqtt %s\n", WiFi.status() == WL_CONNECTED ? "ok" : "non", WiFi.RSSI(),
                mqtt.connected() ? "ok" : "non");
}

void lireCommande() {
  if (!Serial.available()) return;
  String c = Serial.readStringUntil('\n');
  c.trim();
  if (c == "etat") {
    etat();
  } else if (c.startsWith("cal ")) {
    const float reel = c.substring(4).toFloat();
    if (reel < 1 || courantBrut < 0.5f) { Serial.println("il faut au moins 1 A pour regler"); return; }
    reglages.ical *= sqrtf(reel * reel + reglages.bruit * reglages.bruit) / courantBrut;
    sauver();
    Serial.printf("regle : ical = %.3f\n", reglages.ical);
  } else if (c == "bruit") {
    if (courantBrut > 1) { Serial.println("trop de courant : retirer la pince du cable d'abord"); return; }
    reglages.bruit = courantBrut;
    sauver();
    Serial.printf("bruit = %.3f A\n", reglages.bruit);
  } else if (c == "reset") {
    parDefaut();
    sauver();
    Serial.println("reglages de config.h remis");
  } else if (c.length()) {
    Serial.println("commandes : etat | cal 8.70 | bruit | reset");
  }
}

void setup() {
  Serial.begin(115200);
  Serial.setTimeout(50);
  EEPROM.begin(sizeof(Reglages));
  EEPROM.get(0, reglages);
  if (reglages.marque != MARQUE || !(reglages.ical > 1 && reglages.ical < 1000)) parDefaut();
  numeroDemarrage = ESP.random();
  snprintf(sujet, sizeof(sujet), "%s/%s/rapide", MQTT_PREFIXE, DEVICE_ID);
  demarrerEcran();
  WiFi.mode(WIFI_STA);
  WiFi.persistent(false);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_MDP);
  clientWifi.setTimeout(1500);
  mqtt.setServer(MQTT_SERVEUR, MQTT_PORT);
  mqtt.setSocketTimeout(2);
}

void loop() {
  static uint32_t prochain = millis();
  mesurerUneSeconde();                 // environ 0,8 s ; le reste sert à l'écran et au réseau
  envoyer();
  envoyerAncien();
  afficher();
  lireCommande();
  gererReseau();
  prochain += 1000;
  if ((int32_t)(millis() - prochain) > 0) prochain = millis();   // retard : on ne rattrape pas
  while ((int32_t)(millis() - prochain) < 0) { servirReseau(); delay(5); }
}
