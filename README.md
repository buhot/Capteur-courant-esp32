# Capteur de courant ESP32 (prototype « Domotique compteur »)

Boîtier de mesure de la consommation électrique par circuit : un ESP32 lit
3 pinces ampèremétriques SCT-013-030, affiche les valeurs sur un mini écran OLED
et les envoie toutes les 10 s, en MQTT, au Raspberry Pi 4 de la maison.
Le Raspberry stocke les mesures (SQLite, écritures SD limitées), les expose
en JSON et sert un **site d'analyse** consultable depuis le réseau de la maison
(ordinateur ou téléphone). Coût logiciel : 0 €.

Une **deuxième version, sans Raspberry**, est prête à être déployée (partie 6) : le boîtier envoie
ses mesures en HTTPS à un service Cloudflare (Worker + base D1 hébergée dans l'UE), qui sert le même
site et la même appli, protégés par une connexion Cloudflare Access. Elle est prévue d'abord pour un
test chez un ami ; la version Raspberry reste celle de la maison. Rien n'est créé chez Cloudflare tant
que les étapes de la partie 6 ne sont pas faites à la main.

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
| `firmware/capteur_courant_esp32/capteur_courant_esp32.ino` | Programme ESP32 (mesure, OLED, envoi MQTT et/ou HTTPS, calibrage série) |
| `firmware/capteur_courant_esp32/config.h` | Broches, noms des voies, constantes de calibrage **à régler** |
| `firmware/capteur_courant_esp32/types.h` | Structures de mesure |
| `firmware/capteur_courant_esp32/secrets.example.h` | Modèle des identifiants Wi-Fi, MQTT et cloud (copier en `secrets.h`) |
| `collecteur/collecteur.py` | Service Raspberry : MQTT → mémoire → SQLite + API JSON + site |
| `collecteur/site/` | Site d'analyse (HTML, CSS, JavaScript sans dépendance), servi sur le port 8080 |
| `collecteur/site/app/` | Appli smartphone « Ma conso » (PWA à ajouter à l'écran d'accueil), icônes dans `app/icones/` |
| `collecteur/detecteur.py` | Détecteur d'équipement : reconnaît les appareils à leur saut de courant (partie 7) |
| `firmware/detecteur_d1mini/` | Programme du D1 mini : une pince sur l'arrivée générale, une mesure par seconde |
| `firmware/amperemetre_d1mini/` | Ampèremètre vintage : aiguille déplacée par un servomoteur selon le courant total |
| `collecteur/config.example.toml` | Configuration du service |
| `collecteur/deploiement/` | Script d'installation, service systemd, configuration Mosquitto |
| `collecteur/outils/simulateur.py` | Faux boîtier, pour tester le Raspberry sans le prototype |
| `collecteur/outils/generer_demo.py`, `demo.toml` | Base de démonstration (données simulées) pour essayer le site sur un PC |
| `collecteur/tests/` | Tests automatiques du collecteur |
| `cloud/` | Version sans Raspberry : service Cloudflare (Worker `src/`, schéma D1 `migrations/`, `wrangler.toml`, tests `test/`) |
| `cloud/CONSENTEMENT-TEST.md` | Fiche d'information et d'accord à faire signer par le foyer qui teste |

## 1. Firmware ESP32

### Préparer l'IDE Arduino

1. Gestionnaire de cartes : installer **esp32 by Espressif Systems** (version 3.x),
   puis choisir la carte **ESP32 Dev Module**.
2. Gestionnaire de bibliothèques : installer **PubSubClient** (Nick O'Leary) et **U8g2** (olikraus).
   (HTTPClient et WiFiClientSecure, pour la version cloud, sont fournis avec la carte.)
3. Dans le dossier du croquis, copier `secrets.example.h` en `secrets.h` et le
   remplir (Wi-Fi, adresse IP du Raspberry, compte MQTT ; pour la version cloud, adresse
   du service et clé du boîtier). `secrets.h` n'est pas versionné.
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
- **Destination des mesures** (`config.h`) : `ENVOI_MQTT` (vers le Raspberry, par défaut) et/ou
  `ENVOI_HTTPS` (vers le service cloud de la partie 6). En HTTPS seul, l'envoi passe à **30 s**
  pour rester dans le quota gratuit de la base cloud. Le message JSON est le même dans les deux cas ;
  en HTTPS il part avec l'en-tête `Authorization: Bearer <CLOUD_CLE>`, et le certificat du serveur
  est vérifié (autorités racines utilisées par Cloudflare, copiées dans le programme). La commande
  `etat` affiche le nombre d'envois cloud réussis et le dernier code d'erreur.
  Un envoi HTTPS bloque la boucle une à deux secondes au plus (8 s en cas de panne réseau) :
  l'énergie reste juste, car elle est intégrée sur le temps réellement écoulé.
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
Sans dépôt git sur le Raspberry : copier le dossier `collecteur/` depuis le PC (`scp -r`), puis y lancer
`sudo bash deploiement/installer.sh`. Contrôler ensuite la version avec `curl http://localhost:8080/api/sante`.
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
| **En direct** | Voyant de chaque appareil enregistré (vert : en marche) ; puissance et courant de chaque voie, total, tension, état du boîtier ; mise à jour toutes les 10 s |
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

**Logo.** L'icône est la maison dorée avec jauge et éclair fournie par Vincent (28/12/2026). Elle ne contient pas de
texte : le titre « Rubriques compteur » est écrit à côté, dans l'en-tête du site et de l'appli. Le nom sous l'icône du
téléphone reste « Ma conso ». Fichiers dans `collecteur/site/app/icones/` :

| Fichier | Usage |
| --- | --- |
| `icone-192.png`, `icone-512.png` | Logo entier, coins transparents (Android) ; `icone-192.png` sert aussi de logo en haut du site et de l'appli |
| `icone-180.png` | iPhone : même logo sans transparence, coins remplis en doré, car iOS arrondit lui-même les coins |
| `icone-maskable-512.png` | Android qui découpe l'icône en rond : sans le cadre doré, fond prolongé jusqu'aux bords, logo dans la zone sûre (cercle de 80 %) |
| `icone.svg` | Onglet du navigateur (site et appli) : le logo en PNG 256 px intégré (pas un tracé vectoriel) |

Pour changer de logo, remplacer ces cinq fichiers sous les mêmes noms, puis changer `CACHE` dans `sw.js`
(`ma-conso-v5`, `v6`…) pour renouveler le cache hors ligne. Un téléphone où l'appli est déjà sur l'écran
d'accueil peut garder l'ancienne icône : la supprimer puis l'ajouter de nouveau.

« Mes appareils » a son propre logo (la loupe et la prise, fourni par Vincent le 28/12/2026), dans
`collecteur/site/appareils/icones/` : mêmes noms et mêmes usages, sans le SVG ; son cache est `mes-appareils-v3`.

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

## 6. Version sans Raspberry : service Cloudflare (en ligne pour le test, boîtier pas encore relié)

**État au 21/12/2026** : base `capteur-courant-JB` et service `conso-jb` créés, connexion par e-mail testée par
Vincent sur <https://conso-jb.vincent-buhot.workers.dev/app/>. Restent la clé du boîtier, ses réglages et la pose
(étapes 7 à 11 ci-dessous). Le boîtier de la maison continue d'envoyer au Raspberry.

Prévue pour le **test chez un ami** (foyer tiers), puis plus tard chez Vincent si elle convient.
La version Raspberry (parties 3 à 5) reste celle de la maison et ne change pas.

```
 pinces ──> ESP32 ──HTTPS + clé du boîtier──> Cloudflare Worker ──> base D1 (juridiction UE)
                                                   │
 téléphone / PC ──HTTPS──> Cloudflare Access ──────┴─> même site + même appli « Ma conso »
                 (connexion par code reçu par e-mail, liste d'adresses autorisées)
```

- **Un déploiement par foyer** : chaque foyer a sa propre base et sa propre liste d'accès
  (`wrangler.toml` : foyer par défaut, et `--env ami` pour le test chez l'ami).
- **Boîtier** : firmware 0.2.0 avec `ENVOI_HTTPS true` et `ENVOI_MQTT false` (partie 1). Il envoie
  le même JSON qu'en MQTT, toutes les 30 s, à `POST /api/mesures` avec sa clé. Le Worker refuse
  une clé inconnue (401) et un message dont l'`id` ne correspond pas à la clé (403).
- **Site et appli** : les fichiers de `collecteur/site/` sont servis tels quels ; le Worker répond aux
  mêmes routes `/api/...` que le collecteur (parties 3 et 4). L'appli s'installe sur l'écran d'accueil
  (HTTPS, donc l'appli fonctionne aussi hors réseau pour son habillage).
- **Deux verrous pour la lecture** : Cloudflare Access demande la connexion avant toute page, et le
  Worker vérifie en plus la signature du jeton Access (`ACCESS_EQUIPE`, `ACCESS_AUD`). Tant que ces deux
  réglages manquent, l'API répond 503 et ne montre aucune donnée.
- **Différences avec le Raspberry** : l'énergie est écrite à chaque message (pas de lot de 5 min) ;
  « en ligne » veut dire « message reçu depuis moins de 3 min » ; routes en plus
  `GET /api/export?appareil=…` (toutes les données du boîtier, droit d'accès) et `POST /api/effacer`
  (JSON `{"appareil":"ami1","confirmation":"EFFACER ami1"}`, droit à l'effacement) ; ménage quotidien
  (détail minute 90 jours, totaux journaliers 400 jours, réglables dans `wrangler.toml`).

### Coûts estimés (prix « à vérifier », relevés le 20/12/2026)

| Poste | Offre | Limite gratuite | Usage estimé pour 1 boîtier 3 voies | Coût |
| --- | --- | --- | --- | --- |
| Worker (API) | Workers Free | 100 000 requêtes/jour ; fichiers statiques gratuits et illimités | ~2 900 envois/jour + ~360 requêtes/heure d'appli ouverte | 0 € |
| Base | D1 Free | 5 M lignes lues/jour, 100 000 lignes écrites/jour, 5 Go | ≤ 7 lignes écrites par envoi, soit ~20 000/jour ; ~40 Mo pour 90 jours de minutes | 0 € |
| Connexion à l'appli | Cloudflare Zero Trust Free (Access) | 50 utilisateurs | 2 à 4 personnes | 0 € |
| Adresse | sous-domaine `workers.dev` | — | — | 0 € (nom de domaine à soi : facultatif, non chiffré) |
| Si un jour les quotas ne suffisent plus | Workers Paid | 10 M requêtes/mois, D1 : 50 M lignes écrites/mois incluses | — | 5 $/mois minimum (à vérifier) |

**Total pour le test : 0 € par mois** (hors matériel du boîtier, déjà suivi dans le tableau des dépenses).
Les quotas gratuits sont **par compte** : deux boîtiers (ami + maison) font ~40 000 lignes écrites/jour.
Le décompte exact des lignes écrites par D1 est à vérifier sur le tableau de bord après une journée.

Sources : [tarifs Workers](https://developers.cloudflare.com/workers/platform/pricing/),
[tarifs D1](https://developers.cloudflare.com/d1/platform/pricing/),
[offres Zero Trust](https://www.cloudflare.com/plans/sase-zero-trust/),
[localisation des données D1](https://developers.cloudflare.com/d1/configuration/data-location/),
[Access pour les Workers](https://developers.cloudflare.com/workers/configuration/cloudflare-access/),
[autorités de certification de Cloudflare](https://developers.cloudflare.com/ssl/reference/certificate-authorities/).

### RGPD : ce qui est stocké, et pourquoi c'est minimal

La consommation électrique d'un foyer, minute par minute et par circuit, révèle les heures de présence et
les habitudes : c'est une **donnée personnelle** (la CNIL l'analyse ainsi pour la courbe de charge des
compteurs communicants, dont la collecte fine demande le consentement :
[recommandation CNIL](https://www.cnil.fr/sites/cnil/files/2023-10/recommandation_compteurs_communicants.pdf)).
Ce qui suit est une démarche de précaution pour un test entre particuliers, **pas un avis de conformité**.

| Donnée | Où | Durée |
| --- | --- | --- |
| Par voie et par minute : puissance moyenne et max, courant, tension, énergie | D1 (UE) | 90 jours |
| Par voie et par jour : énergie heures pleines / creuses | D1 (UE) | 400 jours |
| Noms des voies (« PAC », « Four »…), dernier message du boîtier (avec version et force du Wi-Fi) | D1 (UE) | jusqu'à effacement |
| Adresses e-mail autorisées à se connecter, journal des connexions | Cloudflare Access | réglages et durée de conservation Cloudflare (à vérifier) |

- **Rien d'autre** : ni nom, ni adresse postale, ni e-mail dans la base ; le boîtier n'a qu'un identifiant (`ami1`).
- **Hébergement UE** : la base est créée avec la juridiction `eu` (stockage et exécution de la base dans l'UE).
  Le Worker, lui, tourne dans le centre Cloudflare le plus proche de la requête. Cloudflare est une société
  américaine, sous-traitant au sens du RGPD ; son accord de traitement des données (DPA) s'applique aux
  comptes en libre-service ([DPA Cloudflare](https://www.cloudflare.com/cloudflare-customer-dpa/)) :
  à relire avant le déploiement.
- **Sécurité** : HTTPS partout (certificat vérifié par le boîtier), clé propre à chaque boîtier, connexion
  obligatoire pour lire, comparaison des clés en temps constant, aucune donnée sans configuration d'Access.
- **Accord du foyer** : faire lire et signer [`cloud/CONSENTEMENT-TEST.md`](cloud/CONSENTEMENT-TEST.md) **avant** la pose.
- **Fin du test** : `POST /api/effacer` pour le boîtier, puis suppression de la base et du Worker
  (`npx wrangler d1 delete capteur-courant-JB`, `npx wrangler delete --env ami`).

### Mise en service, étape par étape

Rien n'est créé sans l'accord de Vincent. Il lance les commandes, ou demande à Claude de le faire sur son PC
(session à distance). Le compte reste connecté sur le PC : **aucun mot de passe ni code à transmettre**.
Les commandes se lancent depuis le dossier `cloud/`, avec [Node.js](https://nodejs.org/) LTS (`npm install` une fois).

Fait le 21/12/2026 :

1. **Compte Cloudflare** gratuit, avec une équipe Zero Trust (`<équipe>.cloudflareaccess.com`), puis `npx wrangler login`.
2. **Base, dans l'UE** : `npx wrangler d1 create capteur-courant-JB --jurisdiction=eu`. Recopier l'identifiant
   affiché dans `database_id`, **section `[env.ami]`** de `wrangler.toml`, et pas dans la section du haut,
   réservée à la maison : sinon les deux foyers partageraient la même base.
3. **Tables** : `npx wrangler d1 migrations apply capteur-courant-JB --remote --env ami`
4. **Protection par Access**, à créer avant la mise en ligne. Trois applications sur `conso-jb.<sous-domaine>.workers.dev` :
   - tout le site : règle d'autorisation (dans l'interface française, *Allow* s'affiche « Auteur ») avec les
     e-mails de Vincent et de l'ami, session de 24 h, connexion par code reçu par e-mail ; noter son *AUD Tag* ;
   - le chemin `api/mesures` seulement : règle « Contourner » (*Bypass*) pour tous. Le boîtier ne sait pas saisir
     un code ; le Worker vérifie sa clé et cette adresse ne permet pas de lire les mesures ;
   - le chemin `app/icones` seulement (**à créer**) : même règle « Contourner ». D'après d'autres projets protégés
     par Access, l'iPhone demande l'icône de l'écran d'accueil sans la session : sans cette règle il reçoit la page
     de connexion au lieu du logo. Seules les images du logo deviennent publiques.
5. **Relier le Worker à Access** : nom d'équipe dans `ACCESS_EQUIPE` et AUD de l'application « tout le site » dans
   `ACCESS_AUD`, section `[env.ami.vars]`. Puis **déployer** : `npx wrangler deploy --env ami`.
   Changer l'adresse (`name`) oblige à refaire les étapes 4 et 5, car l'AUD change.
6. **Vérifier sans être connecté** : `/app/` et `/api/live` renvoient vers la page de connexion ; un envoi vers
   `/api/mesures` sans clé est refusé (401).

Reste à faire :

7. **Clé du boîtier** : `node -e "console.log(require('crypto').randomBytes(24).toString('base64url'))"`, puis
   `npx wrangler secret put CLES_BOITIERS --env ami` et coller `ami1:<la clé>` (plusieurs boîtiers : séparer par des virgules).
8. **Boîtier** : dans `config.h`, `DEVICE_ID "ami1"`, `ENVOI_MQTT false`, `ENVOI_HTTPS true` ; dans `secrets.h`,
   le Wi-Fi du lieu, `CLOUD_URL` = `https://conso-jb.<sous-domaine>.workers.dev/api/mesures`, `CLOUD_CLE` = la clé.
   Téléverser, puis `etat` dans le moniteur série : « Cloud : N envois OK ». Conseillé : un essai chez Vincent
   d'abord, puis effacer ces mesures (`POST /api/effacer`) avant la pose.
9. **Contrat de l'ami** : heures creuses et prix dans `[env.ami.vars]`, puis redéployer.
10. **Accord signé** par l'ami avant la pose (`CONSENTEMENT-TEST.md`).
11. **Téléphone** : ouvrir l'adresse suivie de `/app/`, se connecter, « Ajouter à l'écran d'accueil ».

Les vrais identifiants (base, équipe, AUD) sont seulement dans le `wrangler.toml` du PC de Vincent. Celui du dépôt
garde `A_REMPLIR` : ne pas écraser le fichier du PC en téléchargeant une nouvelle version.

### Essayer sur un PC, sans compte Cloudflare

```bash
cd cloud
npm install
cp .dev.vars.example .dev.vars            # clé de test et accès local seulement
npx wrangler d1 migrations apply capteur-courant --local
npx wrangler dev                          # http://localhost:8787/ et /app/
```

Envoyer un faux message :
`curl -X POST localhost:8787/api/mesures -H "Authorization: Bearer cle-de-test-locale-0123456789abcdef" -H "Content-Type: application/json" -d '{"id":"demo","boot":1,"v":230,"voies":[{"n":1,"nom":"PAC","i":3.5,"p":805,"wh":10}]}'`

Tests : `cd cloud && npm test` (heures creuses, changement d'heure, calcul de l'énergie, clés, jetons Access).

## Suite prévue

- Calibrage sur le prototype, puis test en conditions réelles (pose tableau par un électricien).
- Site d'analyse : conseils d'optimisation (heures creuses, talon de veille), comparaison avec la facture,
  puis dans l'appli smartphone.
- **Reste à faire sur la Freebox** (en attente du mot de passe administrateur de la Freebox, 20/12/2026) : activer le
  serveur VPN WireGuard, créer un utilisateur par téléphone, scanner le QR code, vérifier le nom
  `hd.free.fr` (`nslookup`), supprimer toute redirection de port ou DMZ vers le Raspberry, puis tester en 4G
  (section 5). Aucun serveur extérieur : tout reste sur le Raspberry de la maison.
- **Version cloud (partie 6)** : clé et réglages du boîtier, essai chez Vincent, puis pose chez l'ami ;
  vérifier sur le tableau de bord Cloudflare les lignes D1 écrites par jour et la tenue de la connexion HTTPS du boîtier.
- Passage à 8 voies (ESP32-S3 ou ATM90E32) après le test.

## Journal des changements

- **Collecteur 0.5.7 (28/12/2026)** : réunit le détecteur d'équipement (0.5.6) et le logo « Rubriques compteur ».
  Cache de l'appli `ma-conso-v5`, pour que les téléphones prennent les nouvelles icônes.

- **Collecteur 0.5.6 (28/12/2026)** : « Mes appareils » prend le logo du détecteur fourni par Vincent (icônes,
  en-tête, onglet). Après trois essais trop différents, « Recommencer » remplace « Enregistrer ».

- **Collecteur 0.5.4 (28/12/2026)** : un voyant par appareil enregistré, dans « Mes appareils » et dans la vue
  « En direct » du site : vert en marche, éteint à l'arrêt, orange si l'appli hésite, bleu en pause. Aucun voyant ne
  reste vert si le capteur ne répond plus. La base n'est pas modifiée.

- **Collecteur 0.5.1 (28/12/2026)** : d'après les premières vraies mesures, un nouvel appareil n'est plus montré
  « en marche » si le courant total ne le permet pas ; les petits sauts (moins de 1 A) et les cas rares sont repliés.

- **Collecteur 0.5.0 + appli « Mes appareils » 0.1 (27/12/2026)** : nouvelle appli installable sur `/appareils/` ;
  les sauts de courant inconnus sont regroupés et proposés à l'identification (`nouveaux` dans `/api/equipements`,
  `POST /api/nouveaux`) ; état d'un appareil corrigeable à la main. `/app/appareils.html` y renvoie.
  Testé seulement sur une maison simulée.

- **Logo « Rubriques compteur » (28/12/2026)** : maison dorée avec jauge et éclair à la place du logo « Rubriques
  Domotique », dans toutes les tailles d'icône ; titre « Rubriques compteur » à côté du logo en haut du site et de
  l'appli, avec « Consommation électrique » ou « Ma conso » en dessous ; cache de l'appli `ma-conso-v3`.
  Le collecteur, le service cloud et le firmware ne changent pas.

- **Logo de l'appli (21/12/2026)** : logo « Rubriques Domotique » à la place de l'éclair provisoire, dans toutes
  les tailles d'icône et en haut des pages du site et de l'appli ; manifeste demandé avec la session, pour être
  lisible derrière la connexion Cloudflare Access ; icône iPhone aussi sur la page du site ; cache de l'appli `ma-conso-v2`. Le collecteur, le service cloud et le firmware ne changent pas.

- **Service cloud en ligne (21/12/2026)** : service du test renommé `conso-jb` (avant : `capteur-courant-ami`), base
  `capteur-courant-JB` ; partie 6 réécrite d'après la mise en service réelle. Le code ne change pas.

- **Firmware 0.2.0 + service cloud 0.1.0 (20/12/2026)** : version sans Raspberry prête à déployer (partie 6) :
  envoi HTTPS au choix ou en plus du MQTT (`ENVOI_HTTPS`, clé par boîtier, certificat vérifié, 30 s en HTTPS seul),
  service Cloudflare Worker + D1 (juridiction UE) avec les mêmes routes que le collecteur, connexion par
  Cloudflare Access vérifiée aussi par le Worker, export et effacement des données, ménage quotidien,
  fiche d'accord pour le foyer qui teste. Compilé sans avertissement avec le cœur ESP32 3.3.13 (MQTT seul,
  HTTPS seul, les deux). Le collecteur Raspberry ne change pas.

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

## 7. Détecteur d'équipement (D1 mini + 1 pince)

<img src="collecteur/site/appareils/icones/icone-192.png" alt="Logo du détecteur d'équipement : une prise sous une loupe" width="96">

Une pince sur l'arrivée générale envoie le courant total chaque seconde. Chaque pince a son nom : les mesures ne sont jamais mélangées ni additionnées. Le collecteur repère les
marches de courant, les compare aux signatures enregistrées et affiche chaque appareil « en marche »,
« arrêté » ou « incertain » dans l'appli « Mes appareils », `http://<raspberry>:8080/appareils/` (lien dans « Ma conso »).
Pas de transfo : on compare des ampères, pas des watts.

**État : programmes compilés (cœur ESP8266 3.1.2) mais jamais essayés sur une carte ; reconnaissance testée seulement sur des mesures simulées.** Les seuils (0,4 A, 10 %) sont à régler sur de vraies mesures.

```
 pince ──> D1 mini ──MQTT capteur/maison/rapide──> collecteur ──> état des appareils, événements
             └─ écran                                  ├─ base : courant total à la minute
                                                       └─ /api/courant ──> D1 mini de l'ampèremètre
```

### L'appli « Mes appareils »

Appli à part, avec sa propre icône, dans `collecteur/site/appareils/`. Sur l'iPhone : ouvrir
`http://192.168.1.13:8080/appareils/` dans Safari, Partager, « Sur l'écran d'accueil ». En http, le mode hors
ligne reste inactif (comme pour « Ma conso ») : l'appli a de toute façon besoin du Raspberry.

| Bloc | Contenu |
| --- | --- |
| **Nouveaux, à identifier** | Sauts de courant inconnus regroupés par ressemblance : leur donner un nom, les rattacher à un appareil proche (30 % d'écart au plus) ou ne plus les proposer |
| **En marche**, **À vérifier**, **Arrêtés** | État de chaque appareil ; un appui permet de corriger l'état, renommer, refaire l'étalonnage ou supprimer. Si plusieurs appareils conviennent : « Bouilloire ou Four », avec un bouton pour choisir |
| **Ajouter un appareil** | Étalonnage guidé en trois essais, plus précis qu'un nom donné après un seul démarrage |
| **Démarrages et arrêts** | Historique, avec correction de l'appareil reconnu |

Un nouvel appareil est proposé dès son premier démarrage. Vu une seule fois, il quitte la liste au bout d'une
heure ; vu au moins deux fois, il y reste 30 jours. Un appareil qui consomme à plusieurs niveaux (lave-linge :
moteur, chauffage) peut apparaître plusieurs fois : donner un nom à chaque partie, « Lave-linge chauffage ».

### Installer la nouvelle pince

L'ancien D1 mini, qui écrivait dans `courants.php`, est démonté depuis le 27/12/2026 : tout passe par le collecteur.

```
 3,3 V ──[10 kΩ]──┬──[10 kΩ]── G        fil 1 de la pince ── point milieu
                  ├── + 10 µF − ── G     fil 2 de la pince ── A0
             point milieu
```

Pince SCT-013-030 (30 A / 1 V, résistance interne). Écran LCD I2C facultatif : SDA sur D2, SCL sur D1, 5V, G.
Montage, téléversement et essais se font sur table. La pose de la pince dans le tableau est le travail d'un
électricien ; elle entoure **un seul fil**, la phase de l'arrivée générale.

1. IDE Arduino : carte « LOLIN(WEMOS) D1 R2 & mini », bibliothèques PubSubClient et LiquidCrystal_I2C.
2. Copier `secrets.example.h` en `secrets.h`, le remplir (Wi-Fi, compte MQTT du boîtier ESP32) ; téléverser.
3. Moniteur série à 115200 bauds : `etat`, puis `bruit` (pince hors de tout câble).
4. Une fois posée : `cal 8.70` avec le courant réel, lu sur une pince ampèremétrique, ou sur
   l'écran du Linky (puissance apparente en VA divisée par la tension).

Avec `OTA_MDP` rempli, les mises à jour suivantes se font par Wi-Fi, sans ressortir le boîtier.

### Message envoyé chaque seconde

`{"fw":"0.3.0","boot":123,"seq":42,"i":8.702,"max":8.810,"ecr":0,"age":0.1,"rssi":-67,"coupures":0,"raison":0,"perdues":0}`

- `i` courant médian de la seconde, `max` plus forte fenêtre de 100 ms (pic de démarrage), `ecr` = 1 si la pince
  ou l'entrée sature.
- `age` : retard en secondes. Pendant une coupure du Wi-Fi, le D1 mini garde jusqu'à 3 minutes de mesures et les
  renvoie ensuite ; le collecteur les remet à leur heure et ignore les doublons (`seq`).
- `rssi` force du Wi-Fi (vers -60 : bonne ; sous -80 : faible), `coupures` depuis le démarrage, `raison` code
  ESP8266 de la dernière (200 : signal perdu), `perdues` mesures jamais envoyées. Visibles dans `/api/equipements`,
  rubrique `capteurs[].liaison`.

### Courant total pour l'ampèremètre et les autres montages

| Route | Contenu |
| --- | --- |
| `GET /api/courant?capteur=maison` | `{"ok": true, "i": 12.34, "w": 2838, "age": 1, "capteur": "maison"}`. `ok` faux si la dernière mesure a plus de 10 s, ou si le nom manque alors qu'il y a plusieurs pinces ; `w` estimé à 226 V |
| `GET /api/courant/minutes?depuis=<unix>&jusqua=<unix>` | Moyenne et maximum par minute (24 h par défaut) |
| `GET /api/courbe?capteur=maison&duree=300` | Mesures à la seconde, 1 h au plus, en mémoire seulement |
| `GET /api/equipements` | Appareils, états, 50 derniers événements, étalonnage en cours |
| `POST /api/nouveaux` | `{"action": "nommer" / "rattacher" / "ignorer", "id": …}` : un groupe de sauts inconnus, désigné par un de ses événements |
| `POST /api/equipements`, `/api/etalonnage`, `/api/evenements` | Réglages, étalonnage et corrections, utilisés par la page |

Table SQLite `courant_minute` (`capteur`, `ts`, `i_moy`, `i_max`, `n`), écrite toutes les 5 minutes.

### Aiguille de l'ampèremètre vintage (servomoteur)

`firmware/amperemetre_d1mini/` : un D1 mini lit `/api/courant?capteur=maison` toutes les 2 s et place l'aiguille avec un
petit servomoteur. Le mécanisme d'origine n'est pas utilisé, il n'y a aucun 230 V dans ce montage.

| Servomoteur | D1 mini |
| --- | --- |
| Signal (orange ou jaune) | D5 |
| + (rouge) | 5V |
| − (marron ou noir) | G |

Alimenter par un chargeur USB d'au moins 1 A ; si le D1 mini redémarre quand l'aiguille bouge, ajouter un
condensateur de 470 µF entre 5V et G. Réglage au moniteur série (115200 bauds) : taper un angle, par exemple
`90`, noter l'angle de chaque trait du cadran et les recopier dans la table `CADRAN` ; `auto` reprend la mesure.
Commencer avec l'aiguille **démontée**, pour ne pas la forcer contre une butée.

### Retirer la pompe à chaleur (PowerTag de la box Wiser)

Le PowerTag mesure la pompe à chaleur à part. Le service `capteur-pac` lit cette puissance sur la box, en lecture seule, et
l'écrit dans `/run/capteur-pac/etat.json`. Le détecteur s'en sert pour reconnaître les marches de la pompe et les écarter :
elles portent le statut `pac` dans l'historique. Le courant total (site, `/api/courant`, ampèremètre) reste le courant réel.

Une seule fois, après `installer.sh`, avec la clé déjà saisie par `lire_wiser.py` (`~/.config/wiser/cle`, jamais copiée) :

```
sudo bash deploiement/installer-pac.sh 192.168.1.81
```

Le PowerTag a quelques secondes de retard sur la pince : chaque marche attend le relevé suivant, environ 15 s et jamais
plus de 25 s. Si la box ne répond plus depuis 60 s, la détection continue comme sans PowerTag.

### Limites

- La pince sature un peu au-dessus de 30 A (accepté par Vincent) : au-delà, les sauts ne sont plus fiables.
- Deux appareils presque identiques restent « incertains » au démarrage. À l'arrêt, le démarrage et l'arrêt sont comparés ensemble aux signatures :
  si un seul appareil convient, l'historique est corrigé. Sinon, on corrige à la main. `doutes` dans `/api/equipements` liste les démarrages en attente.
- Un appareil à étapes (sèche-linge) est reconnu à sa plus grande montée et à sa plus grande baisse ; l'étape suivante lui est attribuée.
- Un étalonnage dont les essais s'écartent de plus de 15 % est refusé, et la tolérance ne dépasse jamais 20 % de la signature.
- Deux démarrages à moins de 3 secondes d'intervalle comptent pour une seule marche.
- Sans tension mesurée, les courants d'un moteur et d'une résistance ne s'additionnent pas exactement.
- Après plus de 60 s sans aucune mesure, même en retard, les appareils deviennent « incertains » jusqu'au prochain indice.

### Essayer et tester

```bash
cd collecteur
python3 outils/demo_appareils.py              # maison simulée, sans matériel
python3 -m unittest discover -s tests
g++ -O2 -Wall -o /tmp/test_mesure ../firmware/tests/test_mesure.cpp && /tmp/test_mesure
```
