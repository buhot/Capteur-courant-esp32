#!/usr/bin/env bash
# Installation du collecteur sur le Raspberry Pi (Raspberry Pi OS Bookworm ou plus récent).
# À lancer depuis le dossier collecteur/ :  sudo ./deploiement/installer.sh
set -euo pipefail

if [[ $EUID -ne 0 ]]; then echo "Lancer avec sudo"; exit 1; fi
ICI="$(cd "$(dirname "$0")/.." && pwd)"

apt-get update
apt-get install -y mosquitto mosquitto-clients python3-venv sqlite3

# Utilisateur système dédié, sans connexion
id capteur >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin capteur

install -d -o capteur -g capteur /var/lib/capteur-courant
install -d /opt/capteur-courant /etc/capteur-courant
install -m 644 "$ICI/collecteur.py" /opt/capteur-courant/collecteur.py
install -m 644 "$ICI/detecteur.py" /opt/capteur-courant/detecteur.py
# site d'analyse (servi par le collecteur sur le port 8080) : remplacé à chaque installation
rm -rf /opt/capteur-courant/site
cp -r "$ICI/site" /opt/capteur-courant/site
chmod -R a+rX /opt/capteur-courant/site
python3 -m venv /opt/capteur-courant/venv
/opt/capteur-courant/venv/bin/pip install -q -r "$ICI/requirements.txt"

if [[ ! -f /etc/capteur-courant/config.toml ]]; then
  install -m 640 -g capteur "$ICI/config.example.toml" /etc/capteur-courant/config.toml
  echo ">> Pensez à mettre le mot de passe MQTT dans /etc/capteur-courant/config.toml"
fi

# Mosquitto
install -m 644 "$ICI/deploiement/mosquitto-capteur.conf" /etc/mosquitto/conf.d/capteur.conf
# Le fichier principal de Debian active la persistance et un journal fichier :
# on les commente (copie de sauvegarde en .orig) pour épargner la carte SD.
if grep -qE '^(persistence true|log_dest file)' /etc/mosquitto/mosquitto.conf; then
  cp -n /etc/mosquitto/mosquitto.conf /etc/mosquitto/mosquitto.conf.orig
  sed -i -E 's/^(persistence true|persistence_location|log_dest file)/# &/' /etc/mosquitto/mosquitto.conf
fi
if [[ ! -f /etc/mosquitto/passwd ]]; then
  echo ">> Création des comptes MQTT (mot de passe demandé pour chacun)"
  mosquitto_passwd -c /etc/mosquitto/passwd capteur
  mosquitto_passwd /etc/mosquitto/passwd collecteur
  chown root:mosquitto /etc/mosquitto/passwd
  chmod 640 /etc/mosquitto/passwd
fi
systemctl restart mosquitto

install -m 644 "$ICI/deploiement/capteur-collecteur.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable capteur-collecteur
# restart (et pas seulement --now) pour charger la nouvelle version lors d'une mise à jour
systemctl restart capteur-collecteur
# lecture du PowerTag de la pompe à chaleur : mise à jour si elle a été installée (installer-pac.sh)
if [[ -f /etc/systemd/system/capteur-pac.service ]]; then
  install -m 644 "$ICI/pompe_a_chaleur.py" /opt/capteur-courant/pompe_a_chaleur.py
  systemctl restart capteur-pac
fi
echo ">> Installé. Suivi : journalctl -u capteur-collecteur -f"
echo ">> Test : curl http://localhost:8080/api/sante"
echo ">> Site : http://<adresse du Raspberry>:8080/"
