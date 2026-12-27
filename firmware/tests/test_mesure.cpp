// g++ -O2 -Wall -o /tmp/test_mesure firmware/tests/test_mesure.cpp && /tmp/test_mesure
#include <cassert>
#include <cstdio>
#include <initializer_list>
#include "../detecteur_d1mini/config.h"
#include "../detecteur_d1mini/mesure.h"

// sinus de `ampere` efficaces vu par A0 (centre à mi-échelle), arrondi comme le vrai
static Fenetre simuler(double ampere) {
  Fenetre f;
  for (double t = 0; t < FENETRE_US; t += PERIODE_ECH_US) {
    double v = VOLTS_PLEINE_ECHELLE / 2 + ampere / ICAL_DEFAUT * sqrt(2) * sin(2 * M_PI * 50 * t / 1e6);
    int brut = (int)(v / VOLTS_PLEINE_ECHELLE * 1023);
    f.ajouter(brut < 0 ? 0 : brut > 1023 ? 1023 : brut);
  }
  return f;
}

int main() {
  const double k = VOLTS_PLEINE_ECHELLE / 1023 * ICAL_DEFAUT;
  for (double a : {0.5, 1.0, 4.3, 8.7, 20.0, 30.0}) {
    const Fenetre f = simuler(a);
    const double lu = f.efficace() * k;
    printf("%5.1f A -> %6.3f A%s\n", a, lu, f.ecretee() ? " (ecrete)" : "");
    assert(fabs(lu - a) < 0.05 + 0.005 * a);
    assert(!f.ecretee());
  }
  assert(simuler(36).ecretee());
  const float v[] = {9, 1, 3, 2};
  const Seconde s = resumer(v, 4);
  assert(s.mediane == 2.5f && s.maxi == 9);
  assert(retirerBruit(0.1f, 0.1f, 1.2f) == 0 && fabsf(retirerBruit(0.5f, 0.3f, 1.2f) - 0.4f) < 1e-6);
  puts("ok");
}
