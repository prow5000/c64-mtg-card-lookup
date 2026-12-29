#!/usr/bin/env bash
# =============================================================================
# deploy/setup-lxc.sh — Idempotent Proxmox Debian 12 / Ubuntu LXC installer
#
# Sets up the MTG64 companion server (Python 3 + Pillow + NumPy), optionally
# compiles mtg64.prg with this container's LAN IP baked in as DEFAULT_HOST,
# and configures a systemd service listening on port 8064.
#
# Recommended Proxmox LXC specs:
#   OS: Debian 12 (bookworm)  |  vCPU: 1-2  |  RAM: 512 MB  |  Disk: 4 GB
#
# Usage (run as root inside the Proxmox LXC):
#   bash deploy/setup-lxc.sh
#   PORT=8064 IEC_DEV=8 bash deploy/setup-lxc.sh
# =============================================================================
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/c64-mtg-card-lookup}"
CACHE_DIR="${CACHE_DIR:-/var/cache/c64-mtg}"
PORT="${PORT:-8064}"
IEC_DEV="${IEC_DEV:-8}"
SERVICE_NAME="mtg64"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_SRC="$(cd "${SCRIPT_DIR}/.." && pwd)"

echo "==> [1/5] Installing OS packages (python3, venv, cc65, build tools)..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip make rsync cc65

echo "==> [2/5] Syncing project to ${APP_DIR}..."
mkdir -p "${APP_DIR}" "${CACHE_DIR}"
if [[ "${REPO_SRC}" != "${APP_DIR}" ]]; then
    rsync -a --delete --exclude '.venv' --exclude '.git' --exclude '__pycache__' \
        "${REPO_SRC}/" "${APP_DIR}/"
fi

echo "==> [3/5] Setting up Python virtual environment (Pillow + NumPy)..."
python3 -m venv "${APP_DIR}/.venv"
"${APP_DIR}/.venv/bin/pip" install --quiet --upgrade pip
"${APP_DIR}/.venv/bin/pip" install --quiet -r "${APP_DIR}/server/requirements.txt"

# Detect primary LAN IP so we can bake it straight into mtg64.prg
LAN_IP="${HOST_IP:-$(hostname -I | awk '{print $1}')}"
if [[ -z "${LAN_IP}" ]]; then
    LAN_IP="192.168.1.100"
fi

echo "==> [4/5] Building native C64 client (c64/build/mtg64.prg) for ${LAN_IP}:${PORT} (IEC #${IEC_DEV})..."
make -B -C "${APP_DIR}/c64" HOST="${LAN_IP}" PORT="${PORT}" IEC_DEV="${IEC_DEV}"

echo "==> [5/5] Installing and starting systemd service (${SERVICE_NAME}.service)..."
cat >/etc/systemd/system/${SERVICE_NAME}.service <<EOF
[Unit]
Description=Commodore 64 MTG Card Lookup Companion Server (mtg64)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
Environment=C64_MTG_HOST=0.0.0.0
Environment=C64_MTG_PORT=${PORT}
Environment=C64_MTG_CACHE=${CACHE_DIR}
Environment=C64_MTG_PRG=${APP_DIR}/c64/build/mtg64.prg
ExecStart=${APP_DIR}/.venv/bin/python -m server.app
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "${SERVICE_NAME}.service"
systemctl restart "${SERVICE_NAME}.service"

echo ""
echo "============================================================================"
echo " MTG64 Companion Server is LIVE!"
echo "============================================================================"
echo " Browser VIC-II Preview : http://${LAN_IP}:${PORT}/preview"
echo " Health / Cache JSON    : http://${LAN_IP}:${PORT}/health"
echo " Compiled C64 Binary    : ${APP_DIR}/c64/build/mtg64.prg"
echo ""
echo " Boot directly on your C64 via Meatloaf (no SD card required!):"
echo "   LOAD\"HTTP://${LAN_IP}:${PORT}/M.PRG\",${IEC_DEV},1"
echo "   RUN"
echo ""
echo " Tip — Save a 1-line auto-updating launcher onto Meatloaf flash:"
echo "   10 LOAD\"HTTP://${LAN_IP}:${PORT}/M.PRG\",${IEC_DEV},1"
echo "   SAVE\"MTG\",${IEC_DEV}"
echo "   (Then anytime: LOAD\"MTG\",${IEC_DEV} -> RUN)"
echo ""
echo " Or copy mtg64.prg to your Kung Fu Flash SD card for <1s instant boot."
echo "============================================================================"
