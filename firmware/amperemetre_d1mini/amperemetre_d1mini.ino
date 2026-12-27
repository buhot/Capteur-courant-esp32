// =============================================================================
//  Ampèremètre vintage : l'aiguille est déplacée par un servomoteur
// =============================================================================
//  D1 mini + petit servomoteur (SG90 ou équivalent). Signal sur D5, + sur 5V, - sur G.
//  Lit le courant total de la maison sur le Raspberry. Aucun 230 V dans ce montage.
//  Cadran : table CADRAN dans cadran.h. Wi-Fi : secrets.h (copie de secrets.example.h).
//
//  Moniteur série à 115200 bauds : taper un angle (0 à 180) pour y placer l'aiguille,
//  « auto » pour revenir à la mesure. Régler d'abord avec l'aiguille démontée.
// =============================================================================
#include <ESP8266HTTPClient.h>
#include <ESP8266WiFi.h>
#include <Servo.h>
#include "cadran.h"
#if __has_include("secrets.h")
  #include "secrets.h"
#else
  #warning "secrets.h absent : le Wi-Fi ne se connectera pas"
  #include "secrets.example.h"
#endif

// « maison » = DEVICE_ID du D1 mini de la pince à afficher (config.h du détecteur)
const char *ADRESSE = "http://192.168.1.13:8080/api/courant?capteur=maison";
const int BROCHE_SERVO = D5;
const float PAS_DEGRES = 1.0;          // vitesse : degrés toutes les 20 ms
const float JEU_DEGRES = 1.0;          // plus petit déplacement, évite que l'aiguille tremble

Servo servo;
float position, cible;                 // degrés
bool manuel = false;
uint32_t dernierMouvement = 0;

// Courant total en ampères, ou -1 si le Raspberry ne répond pas ou si la mesure est ancienne.
float lireCourant() {
  WiFiClient client;
  HTTPClient http;
  http.setTimeout(1000);
  if (WiFi.status() != WL_CONNECTED || !http.begin(client, ADRESSE)) return -1;
  float valeur = -1;
  if (http.GET() == 200) {             // {"ok": true, "i": 12.34, "w": 2789, "age": 1, ...}
    const String r = http.getString();
    const int p = r.indexOf("\"i\": ");
    if (r.indexOf("\"ok\": true") >= 0 && p >= 0) valeur = r.substring(p + 5).toFloat();
  }
  http.end();
  return valeur;
}

void bouger() {
  if (fabsf(cible - position) >= JEU_DEGRES || (servo.attached() && cible != position)) {
    if (!servo.attached()) servo.attach(BROCHE_SERVO, 500, 2400);
    position += constrain(cible - position, -PAS_DEGRES, PAS_DEGRES);
    servo.writeMicroseconds(500 + (int)(position / 180.0f * 1900));
    dernierMouvement = millis();
  } else if (servo.attached() && millis() - dernierMouvement > 500) {
    servo.detach();                    // arrivé : on coupe la commande, le moteur ne grogne plus
  }
}

void lireCommande() {
  if (!Serial.available()) return;
  String c = Serial.readStringUntil('\n');
  c.trim();
  if (c == "auto") {
    manuel = false;
    Serial.println("retour a la mesure");
  } else if (c.length() && isDigit(c[0])) {
    manuel = true;
    cible = constrain(c.toFloat(), 0.0f, 180.0f);
    Serial.printf("aiguille a %.0f degres\n", cible);
  } else if (c.length()) {
    Serial.println("taper un angle (0 a 180) ou auto");
  }
}

void setup() {
  Serial.begin(115200);
  Serial.setTimeout(50);
  cible = anglePour(0);
  position = cible + JEU_DEGRES;       // force un premier placement sur le zéro
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_MDP);
}

void loop() {
  static uint32_t derniereLecture = 0;
  lireCommande();
  // on ne lit le Raspberry qu'à l'arrêt : l'attente du réseau ferait saccader l'aiguille
  if (!manuel && !servo.attached() && millis() - derniereLecture >= 2000) {
    derniereLecture = millis();
    const float a = lireCourant();
    cible = anglePour(a);              // sans mesure valable (-1), l'aiguille revient à zéro
    Serial.printf("%.2f A -> %.0f degres\n", a, cible);
  }
  bouger();
  delay(20);
}
