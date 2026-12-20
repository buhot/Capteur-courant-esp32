// Structures de mesure partagées par le programme principal
#pragma once
#include "config.h"

struct Fenetre {                 // résultat d'une fenêtre de 200 ms
  float vrms;                    // tension efficace (V)
  float vrmsBrut;                // tension calculée avant test de validité (sert au calibrage)
  bool  vMesuree;                // true si l'entrée tension donne une valeur valide
  float irms[NB_VOIES];          // A (après plancher de bruit)
  float irmsBrut[NB_VOIES];      // A avant plancher de bruit (sert au calibrage)
  float p[NB_VOIES];             // W (active si vMesuree, sinon apparente estimée)
  float s[NB_VOIES];             // VA
  int   minMv[NB_VOIES + 1];     // diagnostic écrêtage : min/max brut en mV (0 = tension)
  int   maxMv[NB_VOIES + 1];
  int   vmidMv;
  int   nbEch;
  int   nbRetards;
};

struct Cumul {                   // moyenne sur l'intervalle d'envoi
  double v, i[NB_VOIES], p[NB_VOIES], s[NB_VOIES];
  int n;
  bool vMesuree;
};
