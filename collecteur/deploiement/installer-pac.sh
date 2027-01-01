#!/usr/bin/env bash
# Relie le détecteur au PowerTag de la pompe à chaleur (box Wiser), en lecture seule.
# Une seule fois, après installer.sh :  sudo bash deploiement/installer-pac.sh 192.168.1.81
# Pour tout retirer :
#   sudo systemctl disable --now capteur-pac && sudo rm /etc/systemd/system/capteur-pac.service
set -euo pipefail
BOX="${1:-}"
[[ "$BOX" =~ ^[0-9]+(\.[0-9]+){3}$ ]] || { echo "Donne l'adresse de la box : sudo bash $0 192.168.1.81"; exit 1; }
[[ $EUID -eq 0 && -n "${SUDO_USER:-}" && "$SUDO_USER" != root ]] || { echo "Lance avec : sudo bash $0 $BOX"; exit 1; }
DOSSIER="$(getent passwd "$SUDO_USER" | cut -d: -f6)"
[[ -f "$DOSSIER/.config/wiser/cle" ]] || { echo "Clé de la box absente : lance d'abord lire_wiser.py"; exit 1; }
ICI="$(cd "$(dirname "$0")/.." && pwd)"

install -m 644 "$ICI/pompe_a_chaleur.py" /opt/capteur-courant/pompe_a_chaleur.py
echo ">> Essai de lecture (30 secondes environ)"
timeout 120 sudo -u "$SUDO_USER" -H python3 -B /opt/capteur-courant/pompe_a_chaleur.py "$BOX" --essai

cat > /etc/systemd/system/capteur-pac.service <<FIN
[Unit]
Description=Puissance de la pompe a chaleur (PowerTag Wiser) pour le detecteur
After=network-online.target
Wants=network-online.target

[Service]
User=$SUDO_USER
Environment=HOME=$DOSSIER PYTHONDONTWRITEBYTECODE=1
ExecStart=/usr/bin/python3 /opt/capteur-courant/pompe_a_chaleur.py $BOX
RuntimeDirectory=capteur-pac
RuntimeDirectoryMode=0755
UMask=0022
Restart=on-failure
RestartSec=60
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=read-only
PrivateTmp=true

[Install]
WantedBy=multi-user.target
FIN
systemctl daemon-reload
systemctl enable capteur-pac
systemctl restart capteur-pac
sleep 8
[[ -s /run/capteur-pac/etat.json ]] || { journalctl -u capteur-pac -n 20 --no-pager; exit 1; }
echo ">> Installé. Dernier relevé : $(cat /run/capteur-pac/etat.json)"
