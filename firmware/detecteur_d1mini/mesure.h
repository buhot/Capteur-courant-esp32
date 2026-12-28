// Calculs de mesure, sans rien d'Arduino : testés aussi sur ordinateur (firmware/tests).
#pragma once
#include <math.h>
#include <stdint.h>

struct Fenetre {                       // accumulateur d'une fenêtre de 200 ms
  uint32_t n = 0, somme = 0;
  uint64_t carres = 0;
  int mini = 1023, maxi = 0;

  void ajouter(int brut) {
    n++; somme += brut; carres += (uint32_t)brut * brut;
    if (brut < mini) mini = brut;
    if (brut > maxi) maxi = brut;
  }
  // valeur efficace autour de la moyenne, en points de l'entrée A0
  float efficace() const {
    if (n == 0) return 0;
    const double moyenne = (double)somme / n;
    return (float)sqrt(fmax(0.0, (double)carres / n - moyenne * moyenne));
  }
  bool ecretee() const { return mini <= 3 || maxi >= 1020; }   // le signal touche une limite
};

struct Seconde { float mediane, maxi; };

inline Seconde resumer(const float *valeurs, int nb) {
  float t[8];
  if (nb > 8) nb = 8;
  for (int k = 0; k < nb; k++) {                    // tri par insertion
    int j = k;
    while (j > 0 && t[j - 1] > valeurs[k]) { t[j] = t[j - 1]; j--; }
    t[j] = valeurs[k];
  }
  return { nb % 2 ? t[nb / 2] : (t[nb / 2 - 1] + t[nb / 2]) / 2, t[nb - 1] };
}

// Le bruit s'ajoute en quadrature : on le retire de même, et 0 juste au-dessus du bruit.
inline float retirerBruit(float a, float bruit, float seuil) {
  if (bruit <= 0) return a;
  return a <= bruit * seuil ? 0 : sqrtf(a * a - bruit * bruit);
}
