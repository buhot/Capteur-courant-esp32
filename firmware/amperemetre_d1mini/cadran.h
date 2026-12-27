// Du courant à l'angle du servomoteur (testé aussi sur ordinateur, firmware/tests).
#pragma once

struct Trait { float ampere, angle; };

// Un cadran ancien est rarement régulier : une ligne par trait, dans l'ordre des ampères.
// Valeurs de DÉPART, à remplacer par les angles relevés sur votre cadran.
// Si l'aiguille part à l'envers, mettre des angles qui diminuent (150 -> 30).
static const Trait CADRAN[] = { {0, 30}, {10, 70}, {20, 110}, {30, 150} };
static const int NB_TRAITS = sizeof(CADRAN) / sizeof(CADRAN[0]);

inline float anglePour(float ampere) {
  if (!(ampere > CADRAN[0].ampere)) return CADRAN[0].angle;
  for (int k = 1; k < NB_TRAITS; k++) {
    if (ampere <= CADRAN[k].ampere) {
      const Trait &a = CADRAN[k - 1], &b = CADRAN[k];
      return a.angle + (ampere - a.ampere) / (b.ampere - a.ampere) * (b.angle - a.angle);
    }
  }
  return CADRAN[NB_TRAITS - 1].angle;     // au-delà du dernier trait : l'aiguille y reste
}
