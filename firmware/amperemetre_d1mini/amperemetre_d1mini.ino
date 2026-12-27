// Exemple : ampèremètre à aiguille piloté par un D1 mini, qui lit le courant total de la
// maison sur le Raspberry (http://<raspberry>:8080/api/courant).
// Pour un montage qui fonctionne déjà, reprendre seulement lireCourant().
//
// Câblage supposé : D5 -> résistance -> ampèremètre -> GND. La résistance dépend de
// l'appareil : R = 3,3 V / courant de pleine échelle (1 mA -> 3,3 kΩ). Jamais de 230 V ici.
#include <ESP8266HTTPClient.h>
#include <ESP8266WiFi.h>

const char *WIFI_NOM = "nom_du_wifi";
const char *WIFI_CLE = "mot_de_passe_wifi";
const char *ADRESSE  = "http://192.168.1.13:8080/api/courant";
const int   BROCHE = D5;
const float PLEINE_ECHELLE_A = 30.0;   // valeur du dernier trait du cadran
const int   PWM_MAX = 1023;            // à baisser si l'aiguille dépasse le dernier trait

// Courant total en ampères, ou -1 si le Raspberry ne répond pas ou si la mesure est ancienne.
float lireCourant() {
  WiFiClient client;
  HTTPClient http;
  http.setTimeout(2000);
  if (WiFi.status() != WL_CONNECTED || !http.begin(client, ADRESSE)) return -1;
  float valeur = -1;
  if (http.GET() == 200) {             // {"ok": true, "i": 12.34, "w": 2838, "age": 1, ...}
    const String r = http.getString();
    const int p = r.indexOf("\"i\": ");
    if (r.indexOf("\"ok\": true") >= 0 && p >= 0) valeur = r.substring(p + 5).toFloat();
  }
  http.end();
  return valeur;
}

void setup() {
  analogWriteRange(1023);
  pinMode(BROCHE, OUTPUT);
  analogWrite(BROCHE, 0);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_NOM, WIFI_CLE);
}

void loop() {
  static float aiguille = 0, cible = 0;
  static uint32_t derniereLecture = 0;
  if (millis() - derniereLecture >= 2000) {
    derniereLecture = millis();
    cible = max(0.0f, lireCourant());  // sans mesure valable, l'aiguille retombe à zéro
  }
  aiguille += (cible - aiguille) * 0.05f;                        // mouvement doux
  analogWrite(BROCHE, (int)(constrain(aiguille / PLEINE_ECHELLE_A, 0.0f, 1.0f) * PWM_MAX));
  delay(20);
}
