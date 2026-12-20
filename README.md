# Capteur de courant ESP32 (prototype « Domotique compteur »)

Boîtier de mesure de la consommation électrique par circuit : un ESP32 lit
3 pinces ampèremétriques SCT-013-030, affiche les valeurs sur un mini écran OLED
et les envoie toutes les 10 s, en MQTT, au Raspberry Pi 4 de la maison.
Le Raspberry stocke les mesures (SQLite, écritures SD limitées), les expose
en JSON et sert un **site d'analyse** consultable depuis le réseau de la maison
(ordinateur ou téléphone). Coût logiciel : 0 €.

```
 pinces SCT-013-030 ──> ESP32 ──Wi-Fi/MQTT──> Raspberry Pi 4
                         │                     ├─ Mosquitto (broker)
                         └─ OLED 64x48          ├─ collecteur.py ──> SQLite
                                                └─ site + API JSON :8080 ──> navigateur / Home Assistant
                                                                          └─ appli smartphone /app/
                                                                             (dehors : par le VPN de la Freebox)
```

> **Sécurité.** Ce dépôt ne concerne que la basse tension. Aucune intervention
> sur le tableau électrique ou le secteur n'est décrite ici : elle relève d'un
> électricien. Le **transfo 9 V CA se branche en dernier**, une fois le câblage
> basse tension vérifié et le boîtier fermé. Ne jamais ouvrir un adaptateur secteur.

## Contenu

| Chemin | Rôle |
| --- | --- |
| `firmware/capteur_courant_esp32/capteur_courant_esp32.ino` | Programme ESP32 (mesure, OLED, MQTT, calibrage série) |
| `firmware/capteur_courant_esp32/config.h` | Broches, noms des voies, constantes de calibrage **à régler** |
| `firmware/capteur_courant_esp32/types.h` | Structures de mesure |
| `firmware/capteur_courant_esp32/secrets.example.h` | Modèle des identifiants Wi-Fi / MQTT (copier en `secrets.h`) |
| `collecteur/collecteur.py` | Service Raspberry : MQTT → mémoire → SQLite + API JSON + site |
| `collecteur/site/` | Site d'analyse (HTML, CSS, JavaScript sans dépendance), servi sur le port 8080 |
| `collecteur/site/app/` | Appli smartphone « Ma conso » (PWA à ajouter à l'écran d'accueil), icônes dans `app/icones/` |
| `collecteur/config.example.toml` | Configuration du service |
| `collecteur/deploiement/` | Script d'installation, service systemd, configuration Mosquitto |
| `collecteur/outils/simulateur.py` | Faux boîtier, pour tester le Raspberry sans le prototype |
| `collecteur/outils/generer_demo.py`, `demo.toml` | Base de démonstration (données simulées) pour essayer le site sur un PC |
| `collecteur/tests/` | Tests automatiques du collecteur |

## 1. Firmware ESP32

### Préparer l'IDE Arduino

1. Gestionnaire de cartes : installer **esp32 by Espressif Systems** (version 3.x),
   puis choisir la carte **ESP32 Dev Module**.
2. Gestionnaire de bibliothèques : installer **PubSubClient** (Nick O'Leary) et **U8g2** (olikraus).
3. Dans le dossier du croquis, copier `secrets.example.h` en `secrets.h` et le
   remplir (Wi-Fi, adresse IP du Raspberry, compte MQTT). `secrets.h` n'est pas versionné.
4. Ouvrir `config.h` et vérifier les broches (voir ci-dessous), puis téléverser.
   Moniteur série : **115200 bauds**, fin de ligne « Nouvelle ligne ».

### Broches (toutes sur l'ADC1, seul utilisable avec le Wi-Fi)

| Signal | Broche par défaut | Réglage |
| --- | --- | --- |
| Tension (point ADC_V, via R5) | GPIO36 (SP / VP) | `PIN_TENSION` |
| VMID (point milieu R1/R2) | non relié à l'ESP32 (continu retiré par calcul) | `PIN_VMID = -1` |
| Pince 1 (PAC) | GPIO39 (SN / VN) | `PIN_CT[0]` |
| Pince 2 (cuisine) | GPIO34 | `PIN_CT[1]` |
| Pince 3 (éclairage) | GPIO35 | `PIN_CT[2]` |
| OLED SDA / SCL | GPIO21 / GPIO22, adresse 0x3C (ou 0x3D) | `PIN_SDA`, `PIN_SCL`, `OLED_ADRESSE` |

Tant que `PIN_TENSION = -1` (ou que le transfo n'est pas branché), la puissance
affichée est une **estimation** : 230 V × courant (puissance apparente). L'OLED
affiche alors « 230V* ». Avec l'entrée tension, le firmware calcule la vraie
puissance active et le facteur de puissance.

### Fonctionnement

- Toutes les secondes, une fenêtre de 10 périodes secteur (200 ms) est échantillonnée
  (`analogReadMilliVolts`, calibrage d'usine de l'ADC). La composante continue (VMID) est
  retirée par la moyenne de la fenêtre ; VMID est lu à part pour le diagnostic seulement.
- Le bruit propre de chaque voie (mesuré pince vide) est retiré en quadrature :
  I = √(I_mesuré² − bruit²), et 0 est affiché juste au-dessus du bruit.
- Courant efficace, puissance et énergie cumulée (depuis le démarrage) par voie.
- Toutes les 10 s, la moyenne est publiée sur `capteur/<DEVICE_ID>/mesures` (JSON).
  L'état `en_ligne` / `hors_ligne` est sur `capteur/<DEVICE_ID>/etat`.
- La mesure et l'écran continuent sans Wi-Fi ; la reconnexion est automatique.
- Option Home Assistant (`HA_DISCOVERY`) : les capteurs s'annoncent tout seuls
  si un jour Home Assistant est branché sur le même broker.

Exemple de message :

```json
{"id":"proto1","fw":"0.1.0","boot":3141592653,"seq":42,"up":420,"v":230.0,"v_mesuree":false,
 "rssi":-61,"voies":[{"n":1,"nom":"PAC","i":3.512,"p":807.8,"s":807.8,"pf":-1.00,"wh":94.20}, ...]}
```

`pf = -1` signifie « facteur de puissance inconnu » (pas d'entrée tension).

## 2. Calibrage (constantes à régler)

Les valeurs de `config.h` sont des **points de départ théoriques**, pas des
mesures. Elles se règlent sans recompiler, par le moniteur série ; le résultat
est gardé en mémoire flash. Commande `aide` pour la liste, `etat` pour tout voir.

| Constante | Valeur de départ | D'où elle vient | Comment la régler |
| --- | --- | --- | --- |
| `ICAL` (par voie) | 30 A/V | Fiche YHDC : 30 A → 1 V | Charge connue sur la voie, lire le courant avec une pince ampèremétrique, taper `cal i1 4.20` (voie 1, 4,20 A lus) |
| `BRUIT` (par voie) | 0 A | — | Pinces fermées à vide, taper `cal bruit auto` : le bruit de chaque voie est mesuré puis retiré en quadrature |
| `VCAL` | 235,1 | 9,2 (pont 82 k/10 k) × 230/9 | Transfo branché (en dernier), mesurer la tension d'une prise au multimètre, taper `cal v 231.5` |
| `PHASECAL` | 1,0 (aucune correction) | — | Avec une charge résistive (bouilloire), ajuster `cal ph 1.05`, `1.10`… jusqu'à un facteur de puissance de ~1,00 |

Ordre conseillé : (1) sans transfo, régler `ICAL` de chaque voie, puis `BRUIT` en dernier ;
(2) brancher le transfo en dernier, mettre `PIN_TENSION`, régler `VCAL` puis `PHASECAL`.
`cal reset` revient aux valeurs de `config.h`.

### Limites à vérifier sur le prototype

- **Écrêtage.** VMID vaut environ 1,32 V (R1 = 15 kΩ, R2 = 10 kΩ sous 3,3 V) et
  l'ADC de l'ESP32 n'est fiable qu'entre ~0,15 V et ~3,1 V. Par le calcul, l'alternance
  basse écrête vers 1,17 V crête, soit ~25 A efficaces par pince. Calcul théorique,
  à confirmer : la commande `etat` affiche le min/max brut de chaque entrée et prévient
  quand le signal approche des limites.
- **Entrée tension.** Un adaptateur 9 V CA à vide sort souvent plus de 9 V ; vérifier
  avec `etat` que le min/max de l'entrée tension reste dans la plage avant de lui faire confiance.
- **Cadence.** `etat` affiche le nombre d'échantillons par fenêtre et les « retards ».
  S'il y a des retards, augmenter `PERIODE_ECH_US` (600 à 800).
- Le firmware a été compilé avec le cœur ESP32 2.0.9 (sans erreur ni avertissement) ;
  il n'utilise que des fonctions présentes aussi en 3.x, mais la compilation en 3.x reste à faire.

## 3. Collecteur sur le Raspberry Pi 4

### Installation

```bash
git clone <ce dépôt> && cd capteur-courant-esp32/collecteur
sudo ./deploiement/installer.sh
```

Le script installe Mosquitto, crée deux comptes MQTT (`capteur` pour l'ESP32,
`collecteur` pour le service), un utilisateur système `capteur`, un
environnement Python dans `/opt/capteur-courant`, puis active le service
`capteur-collecteur`. Mettre ensuite le mot de passe du compte `collecteur`
dans `/etc/capteur-courant/config.toml` et `sudo systemctl restart capteur-collecteur`.

Vérifier : `journalctl -u capteur-collecteur -f` et `curl http://localhost:8080/api/sante`.

Mettre à jour une installation existante (les données et `config.toml` sont gardés) :
`git pull && cd collecteur && sudo ./deploiement/installer.sh`.
Sans le prototype : `python3 outils/simulateur.py -u capteur -p <mot de passe>`.

### Ménagement de la carte SD

- Mesures gardées en mémoire vive, agrégées à la minute, écrites **par lots toutes les
  5 minutes** en une seule transaction SQLite (WAL, `synchronous=NORMAL`).
- En cas de coupure de courant, au plus les 5 dernières minutes sont perdues ;
  un arrêt normal du service écrit tout avant de quitter.
- Mosquitto sans persistance, journal limité aux erreurs (le script commente
  `persistence true` et `log_dest file` dans `/etc/mosquitto/mosquitto.conf`,
  copie de sauvegarde en `.orig`). Le service n'écrit pas de journal par message.
- Détail minute conservé 400 jours (réglable), totaux journaliers conservés sans limite.

### Base de données (`/var/lib/capteur-courant/mesures.sqlite`)

- `mesures_minute` : appareil, voie, minute (heure Unix UTC), puissance moyenne/max,
  courant et tension moyens, énergie de la minute (Wh), nombre de messages.
- `energie_jour` : énergie par jour (date locale) et par voie, séparée heures pleines /
  heures creuses (plages du fichier de config, 22:30-06:30 par défaut).
- `voies` : nom de chaque voie envoyé par le boîtier.
- `voies_perso` : nom choisi dans le site (prioritaire sur celui du boîtier).

L'énergie vient des cumuls envoyés par l'ESP32 (différence entre deux messages),
ce qui reste juste si un message se perd ; un redémarrage de l'ESP32 est détecté.

### API JSON (réseau local uniquement)

| Route | Contenu |
| --- | --- |
| `GET /api/live` | Dernier message de chaque boîtier, son état, et le nom affiché de chaque voie |
| `GET /api/minutes?depuis=<unix>&jusqua=<unix>&appareil=proto1&voie=1` | Mesures minute (24 h par défaut), y compris celles pas encore écrites |
| `GET /api/heures?jour=AAAA-MM-JJ&appareil=proto1` | Énergie (HP/HC) et puissance moyenne/max heure par heure d'un jour (aujourd'hui par défaut), y compris les minutes pas encore écrites |
| `GET /api/jours?depuis=AAAA-MM-JJ&jusqua=AAAA-MM-JJ` | Énergie journalière HP/HC par voie (31 jours par défaut) |
| `GET /api/voies` | Voies connues : nom du boîtier, nom choisi, nom affiché |
| `POST /api/voies` (JSON `{"appareil":"proto1","voie":2,"nom":"Four"}`) | Renomme une voie ; `nom` vide = revenir au nom du boîtier. Seule écriture de l'API |
| `GET /api/tarif` | Plages d'heures creuses et prix du kWh de la configuration |
| `GET /api/sante` | Version, messages reçus, dernière écriture |

Ne pas ouvrir le port 8080 sur la box internet (ni mettre le Raspberry en DMZ) : le site et l'API
n'ont pas de mot de passe. Pour y accéder de l'extérieur, passer par le VPN de la Freebox (section 5).

## 4. Site d'analyse

Ouvrir `http://<adresse du Raspberry>:8080/` dans un navigateur du réseau local
(PC ou téléphone). Le site est servi par le collecteur lui-même : rien d'autre à installer,
aucune bibliothèque chargée depuis internet. Il lit uniquement l'API ci-dessus.

| Vue | Contenu |
| --- | --- |
| **En direct** | Puissance et courant de chaque voie, total, tension, état du boîtier ; mise à jour toutes les 10 s |
| **Journée** | Choix du jour ; énergie heure par heure par voie (barres empilées, heures creuses grisées), courbe de puissance minute, tableau HP/HC, part et pointe par voie |
| **Historique** | 7 jours, 30 jours, 90 jours ou 1 an ; énergie par jour et par voie, répartition HP/HC, repères (voie la plus consommatrice, jour record, projection annuelle, talon de veille de la veille) |
| **Réglages** | **Renommer les pinces** (le nom choisi remplace celui du firmware partout, sans reflasher l'ESP32), contrat (heures creuses, prix), état du service |

Le boîtier affiché se choisit en haut à droite (utile quand il y aura plusieurs boîtiers,
ou pour séparer le simulateur du vrai prototype). Les coûts en euros n'apparaissent
que si `prix_kwh_hp` et `prix_kwh_hc` sont renseignés dans `config.toml` (prix TTC de la facture).
Les « repères » sont des calculs sur les mesures, pas encore des conseils d'optimisation.

### Essayer le site sur un PC, sans Raspberry

```bash
cd collecteur
python3 outils/generer_demo.py --base demo.sqlite --jours 30   # données SIMULÉES, boîtier « demo »
python3 collecteur.py --sans-mqtt -c outils/demo.toml
# puis ouvrir http://localhost:8080/
```

Sous Windows, remplacer `python3` par `python` (Python 3.11 ou plus récent ; aucune
bibliothèque à installer en mode `--sans-mqtt`).

`--sans-mqtt` sert aussi à consulter une copie de la base du Raspberry
(`/var/lib/capteur-courant/mesures.sqlite`) : mettre son chemin dans `demo.toml`.

### Tests

```bash
cd collecteur && python3 -m unittest discover -s tests
```

## 5. Appli smartphone et accès depuis l'extérieur

### L'appli « Ma conso »

Adresse : `http://<adresse du Raspberry>:8080/app/` (chez nous `http://192.168.1.13:8080/app/`).
C'est une page faite pour le téléphone, servie par le collecteur comme le site : rien à installer
sur le Raspberry, rien à publier dans un magasin d'applications.

| Bloc | Contenu |
| --- | --- |
| **Maintenant** | Puissance totale de la maison (somme des pinces), tension ; mise à jour toutes les 10 s |
| **Par équipement** | Puissance de chaque pince, part du total, courant, énergie consommée aujourd'hui |
| **Aujourd'hui** | kWh du jour, part en heures creuses, heures pleines (ou coût si les prix sont renseignés), barres heure par heure |

Le lien en bas ouvre le site complet (historique, renommage des pinces). Le boîtier choisi est
le même que dans le site. L'appli se met en pause quand elle n'est pas à l'écran.
Si le collecteur ne répond pas, un bandeau rappelle d'activer le VPN.

**L'ajouter à l'écran d'accueil**, une fois la page ouverte :

- **iPhone (Safari)** : bouton Partager, puis « Sur l'écran d'accueil ». L'appli s'ouvre en plein écran.
- **Android (Chrome)** : menu ⋮, puis « Ajouter à l'écran d'accueil ».

En HTTP (cas du VPN), le téléphone crée un raccourci : l'appli marche mais Chrome peut garder
sa barre d'adresse, et le mode hors ligne (service worker `sw.js`) reste inactif, car les navigateurs
ne l'autorisent qu'en HTTPS. Les mesures ne sont jamais mises en cache : elles viennent toujours du collecteur.

**Logo.** L'icône actuelle (éclair blanc sur bleu) est **provisoire**. Pour mettre le logo définitif,
remplacer dans `collecteur/site/app/icones/` : `icone.svg`, `icone-180.png` (iPhone), `icone-192.png`,
`icone-512.png` et `icone-maskable-512.png` (logo réduit à 80 % au centre, fond plein, pour Android),
puis changer `CACHE` dans `sw.js` (`ma-conso-v2`…) pour que les téléphones rechargent les icônes.

### Accès depuis l'extérieur : VPN WireGuard de la Freebox (choix du 20/12/2026)

Le téléphone se connecte d'abord à la Freebox par un tunnel chiffré, puis ouvre l'appli
exactement comme à la maison. **Aucun port n'est ouvert vers le Raspberry** : de l'extérieur,
seule la Freebox répond, et seulement aux téléphones qui ont la clé. Gratuit, rien à installer
sur le Raspberry.

Pourquoi pas une redirection de port vers le Raspberry : l'API n'a pas de mot de passe, n'importe
qui sur Internet pourrait lire la consommation (et donc savoir quand la maison est vide) et renommer
les pinces, et le Raspberry serait exposé aux robots qui scannent Internet en permanence.
**Supprimer toute redirection de port ou DMZ vers 192.168.1.13** qui ne sert pas à autre chose.

Mise en place (une fois). Les intitulés peuvent varier selon la version de Freebox OS :

1. Sur un PC de la maison, ouvrir Freebox OS (`http://mafreebox.freebox.fr`), puis
   Paramètres de la Freebox, mode avancé, **Serveur VPN**.
2. Onglet **WireGuard** : activer le serveur et enregistrer.
3. Onglet **Utilisateurs** : ajouter un utilisateur (par exemple `telephone-vincent`), type WireGuard.
4. Dans la liste, sur cet utilisateur : **afficher le QR code** de configuration (ou télécharger le fichier `.conf`).
5. Sur le téléphone, installer l'appli officielle **WireGuard** (App Store / Play Store),
   « + », « Scanner un code QR », puis activer le tunnel.
6. Test en 4G, Wi-Fi coupé : ouvrir `http://192.168.1.13:8080/app/`, puis l'ajouter à l'écran d'accueil.

Un utilisateur par téléphone : si un téléphone est perdu, supprimer son utilisateur dans Freebox OS
suffit à lui couper l'accès. Le QR code est une clé : ne pas l'envoyer par mail ni le photographier.

Si le tunnel ne monte pas :

- adresse du serveur : la Freebox a une **IPv4 fixe full-stack** et un **nom personnalisé Free**
  (`<nom>.hd.free.fr`, espace abonné Free, « Entrée DNS personnalisée », vérifié le 20/12/2026).
  Pas besoin de DynDNS. Dans l'appli WireGuard du téléphone, le champ « Point de terminaison »
  (Endpoint) peut garder l'IP ou prendre ce nom, avec le même port (`<nom>.hd.free.fr:<port>`).
  Vérifier d'abord, depuis un PC, que `nslookup <nom>.hd.free.fr` renvoie bien l'IP publique de la Freebox.
  Ce nom désigne la **Freebox**, pas le Raspberry : `http://<nom>.hd.free.fr:8080/` ne doit **pas**
  répondre depuis l'extérieur (sinon une redirection de port expose l'API). L'appli s'ouvre toujours,
  VPN activé, à l'adresse locale `http://192.168.1.13:8080/app/` ;
- le tunnel monte mais l'appli ne répond pas : un pare-feu sur le Raspberry (ufw, iptables) limité à
  `192.168.1.0/24` bloque les téléphones du VPN, qui ont une adresse d'un autre réseau ; autoriser
  aussi ce réseau (visible dans Freebox OS, onglet WireGuard) sur le port 8080.

Source : [assistance Free, réseau privé VPN sur la Freebox](https://assistance.free.fr/articles/1639).

## Suite prévue

- Calibrage sur le prototype, puis test en conditions réelles (pose tableau par un électricien).
- Site d'analyse : conseils d'optimisation (heures creuses, talon de veille), comparaison avec la facture,
  puis dans l'appli smartphone. Logo définitif de l'appli (fourni par Vincent).
- **Reste à faire sur la Freebox** (en attente du mot de passe administrateur de la Freebox, 20/12/2026) : activer le
  serveur VPN WireGuard, créer un utilisateur par téléphone, scanner le QR code, vérifier le nom
  `hd.free.fr` (`nslookup`), supprimer toute redirection de port ou DMZ vers le Raspberry, puis tester en 4G
  (section 5). Aucun serveur extérieur : tout reste sur le Raspberry de la maison.
- Passage à 8 voies (ESP32-S3 ou ATM90E32) après le test.

## Journal des changements

- **Collecteur 0.3.0 + appli smartphone 0.1 (20/12/2026)** : appli « Ma conso » sur `/app/` (PWA :
  manifeste, icônes provisoires, service worker actif seulement en HTTPS), redirection `/app` vers `/app/`,
  types MIME `.webmanifest` et `.js`. Accès extérieur documenté par le VPN WireGuard de la Freebox,
  sans port ouvert vers le Raspberry. L'API et le firmware ne changent pas.

- **Collecteur 0.2.0 + site 0.1 (20/12/2026)** : site d'analyse servi sur le port 8080 (en direct, journée,
  historique, réglages) ; nouvelles routes `/api/heures`, `/api/voies` (lecture et renommage des pinces),
  `/api/tarif` ; prix du kWh optionnels dans la configuration ; option `--sans-mqtt` et base de démonstration.
  L'installateur redémarre le service, pour qu'une mise à jour prenne effet sans commande en plus.
  Le firmware ne change pas.

- **0.1.4 (20/12/2026)** : broches alignées sur le schéma de câblage : tension sur GPIO36 (SP), VMID non relié (la v0.1.3 plaçait à tort la tension sur GPIO33 et VMID sur GPIO36).

- **0.1.3 (20/12/2026)** : entrée tension activée sur GPIO33 ; `cal v` fonctionne même si le coefficient de départ est très faux ; `etat` affiche la tension calculée, le facteur de puissance par voie et alerte si l'entrée tension écrête.

- **0.1.2 (20/12/2026)** : ~1 A affiché pince vide. VMID n'est plus soustrait échantillon par échantillon (sa lecture ajoutait du bruit) ; bruit mesuré par voie (`cal bruit auto`) et retiré en quadrature au lieu d'un simple seuil.

- **0.1.1 (20/12/2026)** : le calibrage `cal iN` utilise le courant avant plancher de bruit (un plancher trop haut bloquait le calibrage) ; `etat` affiche les deux valeurs ; ordre de calibrage : ICAL puis bruit.

- **0.1.0 (19/12/2026)** : premier firmware (3 voies, OLED, MQTT, calibrage série, Home Assistant)
  et premier collecteur Raspberry (MQTT, SQLite par lots, HP/HC, API JSON, installation systemd).
