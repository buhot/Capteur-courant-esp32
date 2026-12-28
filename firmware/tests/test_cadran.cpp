// g++ -O2 -Wall -o /tmp/test_cadran firmware/tests/test_cadran.cpp && /tmp/test_cadran
#include <cassert>
#include <cmath>
#include <cstdio>
#include "../amperemetre_d1mini/cadran.h"

int main() {
  for (int k = 0; k < NB_TRAITS; k++) assert(fabsf(anglePour(CADRAN[k].ampere) - CADRAN[k].angle) < 1e-3);
  const float milieu = anglePour((CADRAN[0].ampere + CADRAN[1].ampere) / 2);
  assert(fabsf(milieu - (CADRAN[0].angle + CADRAN[1].angle) / 2) < 1e-3);
  assert(anglePour(-1) == CADRAN[0].angle);
  assert(anglePour(NAN) == CADRAN[0].angle);
  assert(anglePour(99) == CADRAN[NB_TRAITS - 1].angle);
  puts("ok");
}
