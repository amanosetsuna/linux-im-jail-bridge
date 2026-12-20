#!/bin/bash
# linux-im-jail-bridge — Unprivileged Debian/Ubuntu LXC Setup Script
# Read-only notification alert & manual remote-view bridge with dual-user & nftables isolation.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

HOMESERVER=""
ACCESS_TOKEN=""
ROOM_ID=""
ALLOWED_USER=""
CLIENT_USER=""
RELAY_USER=""
APP_DIR=""
PROC_NAME=""
ALLOW_LAN_ENDPOINT=""
NO_FIREWALL=0
AUTO_YES=0

usage() {
  cat <<EOF
Usage: sudo $0 [options]
  --homeserver URL           Matrix homeserver URL (e.g. https://matrix.example.org)
  --token TOKEN              Bot access_token
  --room-id ID               Target Matrix room ID (e.g. !room:example.org)
  --allowed-user MXID        Authorized user MXID (e.g. @you:example.org)
  --client-user NAME         Isolated user for the IM client (Enter/omit -> random local word)
  --relay-user NAME          Isolated user for the relay service (Enter/omit -> random local word)
  --app-dir NAME             Directory name under /opt, /etc, /var/lib (Enter/omit -> random)
  --proc-name NAME           Relay process name (Enter/omit -> random local word)
  --allow-lan-endpoint IP:P  Allow one LAN Matrix endpoint (e.g. 192.0.2.10:443)
  --no-firewall              Skip container-side nftables setup
  --yes, -y                  Skip interactive confirmation
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --homeserver) HOMESERVER="$2"; shift 2 ;;
    --token) ACCESS_TOKEN="$2"; shift 2 ;;
    --room-id) ROOM_ID="$2"; shift 2 ;;
    --allowed-user) ALLOWED_USER="$2"; shift 2 ;;
    --client-user) CLIENT_USER="$2"; shift 2 ;;
    --relay-user) RELAY_USER="$2"; shift 2 ;;
    --app-dir) APP_DIR="$2"; shift 2 ;;
    --proc-name) PROC_NAME="$2"; shift 2 ;;
    --allow-lan-endpoint) ALLOW_LAN_ENDPOINT="$2"; shift 2 ;;
    --no-firewall) NO_FIREWALL=1; shift ;;
    --yes|-y) AUTO_YES=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

[[ $EUID -eq 0 ]] || { echo "Please run as root." >&2; exit 1; }

if [[ $AUTO_YES -ne 1 ]]; then
  [[ -n "$HOMESERVER" ]] || read -rp "Matrix homeserver URL: " HOMESERVER
  [[ -n "$ACCESS_TOKEN" ]] || read -rsp "Bot access_token (hidden): " ACCESS_TOKEN
  echo
  [[ -n "$ROOM_ID" ]] || read -rp "Matrix room ID: " ROOM_ID
  [[ -n "$ALLOWED_USER" ]] || read -rp "Authorized Matrix MXID: " ALLOWED_USER
  [[ -n "$CLIENT_USER" ]] || read -rp "Client user name (Enter for random from host): " CLIENT_USER
  [[ -n "$RELAY_USER" ]] || read -rp "Relay user name (Enter for random from host): " RELAY_USER
  [[ -n "$APP_DIR" ]] || read -rp "Directory name under /opt /etc /var/lib (Enter for random): " APP_DIR
  [[ -n "$PROC_NAME" ]] || read -rp "Relay process name (Enter for random): " PROC_NAME
fi

[[ -n "$HOMESERVER" && -n "$ACCESS_TOKEN" && -n "$ROOM_ID" && -n "$ALLOWED_USER" ]] || {
  echo "Missing required Matrix parameters." >&2; exit 1;
}

if [[ -z "$CLIENT_USER" ]]; then
  CLIENT_USER="$(python3 "$REPO_DIR/bridge/namegen.py" --kind user)"
fi
if [[ -z "$RELAY_USER" ]]; then
  RELAY_USER="$(python3 "$REPO_DIR/bridge/namegen.py" --kind user --exclude "$CLIENT_USER")"
fi
if [[ -z "$APP_DIR" ]]; then
  APP_DIR="$(python3 "$REPO_DIR/bridge/namegen.py" --kind dir --exclude "$CLIENT_USER,$RELAY_USER")"
fi
if [[ -z "$PROC_NAME" ]]; then
  PROC_NAME="$(python3 "$REPO_DIR/bridge/namegen.py" --kind proc --exclude "$CLIENT_USER,$RELAY_USER,$APP_DIR")"
fi

OPT_DIR="/opt/${APP_DIR}"
SES_DIR="/opt/${APP_DIR}-ses"
ETC_DIR="/etc/${APP_DIR}"
DATA_DIR="/var/lib/${APP_DIR}"
SHOT_DIR="${DATA_DIR}/shots"
LOG_FILE="${DATA_DIR}/bridge.log"
CFG_FILE="${ETC_DIR}/config.json"
RESTART_REQ="${DATA_DIR}/restart.req"
RUNTIME_DIR="/tmp/${APP_DIR}-rt"

cat <<EOF

================= Setup Plan =================
Client user    : ${CLIENT_USER}
Relay user     : ${RELAY_USER}
Directories    : ${OPT_DIR}, ${SES_DIR}, ${ETC_DIR}, ${DATA_DIR}
Process name   : ${PROC_NAME}
Container fw   : $([[ $NO_FIREWALL -eq 0 ]] && echo "enabled (nftables blocks private/multicast egress and all ingress)" || echo "skipped")

Security boundaries:
- Container nftables stops the unprivileged client user from probing LAN hosts.
- To defend against container root escalation or hide host /sys hardware info,
  add host/router-level isolation (e.g. scripts/harden-pve-host.sh on Proxmox).
==============================================
EOF

if [[ $AUTO_YES -ne 1 ]]; then
  read -rp "Proceed with these changes? [y/N]: " ans
  [[ "$ans" =~ ^[Yy]$ ]] || { echo "Cancelled."; exit 0; }
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
  curl ca-certificates locales fonts-noto-cjk \
  xvfb openbox dbus dbus-x11 xdotool x11-utils wmctrl imagemagick \
  python3 python3-pil python3-olm python3-peewee python3-atomicwrites \
  python3-cachetools python3-cryptography python3-aiohttp python3-aiofiles \
  python3-h11 python3-h2 python3-jsonschema python3-pycryptodome python3-magic python3-pip \
  libnss3 libnspr4 libgbm1 libasound2t64 libpulse0 libxcb-cursor0 \
  libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-render-util0 libxcb-shape0 \
  libxcb-xkb1 libxkbcommon-x11-0 libegl1 libgl1 libglib2.0-0 libatk1.0-0 \
  libatk-bridge2.0-0 libgtk-3-0 libnotify4 libfontconfig1 libdbus-1-3 nftables

sed -i 's/^# *zh_CN.UTF-8/zh_CN.UTF-8/' /etc/locale.gen
locale-gen zh_CN.UTF-8

# Install client package separately from its official website if not already present.
if ! command -v wechat >/dev/null 2>&1; then
  echo "NOTE: No desktop IM client found at /usr/bin/wechat."
  echo "Install your official client package from its vendor website, then start ${APP_DIR}-sess.service."
fi

id "$CLIENT_USER" >/dev/null 2>&1 || useradd -m -s /bin/bash "$CLIENT_USER"
id "$RELAY_USER" >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin -d "$DATA_DIR" "$RELAY_USER"

install -d -m 0755 "$SES_DIR"
install -d -m 0750 -o root -g "$RELAY_USER" "$OPT_DIR" "$OPT_DIR/libs" "$ETC_DIR"
install -d -m 0700 -o "$RELAY_USER" -g "$RELAY_USER" "$DATA_DIR" "$SHOT_DIR" "$DATA_DIR/nio_store"

pip3 install --break-system-packages --no-cache-dir --target "$OPT_DIR/libs" matrix-nio vodozemac
chown -R "root:$RELAY_USER" "$OPT_DIR/libs"
chmod -R u=rwX,g=rX,o= "$OPT_DIR/libs"

install -m 0755 "$REPO_DIR/bridge/session.sh" "$SES_DIR/session.sh"
install -m 0640 -o root -g "$RELAY_USER" "$REPO_DIR/bridge/bridge.py" "$OPT_DIR/bridge.py"
install -m 0640 -o root -g "$RELAY_USER" "$REPO_DIR/bridge/ui_driver.py" "$OPT_DIR/ui_driver.py"
install -m 0640 -o root -g "$RELAY_USER" "$REPO_DIR/bridge/namegen.py" "$OPT_DIR/namegen.py"
install -m 0750 -o root -g "$RELAY_USER" "$REPO_DIR/bridge/launch.sh" "$OPT_DIR/launch.sh"

python3 - "$CFG_FILE" "$HOMESERVER" "$ACCESS_TOKEN" "$ROOM_ID" "$ALLOWED_USER" "$PROC_NAME" <<'PY'
import json, os, sys
cfg = {
    "homeserver": sys.argv[2],
    "access_token": sys.argv[3],
    "room_id": sys.argv[4],
    "allowed_user": sys.argv[5],
    "heartbeat_hour": 9,
    "display": ":99",
    "process_name": sys.argv[6],
    "enable_e2ee": True,
    "action_delay_sec": 0.4,
    "grid_step": 100,
}
with open(sys.argv[1], "w", encoding="utf-8") as f:
    json.dump(cfg, f, ensure_ascii=False, indent=2)
    f.write("\n")
os.chmod(sys.argv[1], 0o600)
PY
chown "$RELAY_USER:$RELAY_USER" "$CFG_FILE"

cat > "/etc/systemd/system/${APP_DIR}-disp.service" <<EOF
[Unit]
Description=${APP_DIR} display
After=network.target

[Service]
User=${CLIENT_USER}
ExecStart=/usr/bin/Xvfb :99 -screen 0 1440x900x24 -nolisten tcp
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

cat > "/etc/systemd/system/${APP_DIR}-sess.service" <<EOF
[Unit]
Description=${APP_DIR} session
Requires=${APP_DIR}-disp.service
After=${APP_DIR}-disp.service network-online.target

[Service]
User=${CLIENT_USER}
WorkingDirectory=/home/${CLIENT_USER}
Environment=DISPLAY=:99
Environment=LANG=zh_CN.UTF-8
Environment=LC_ALL=zh_CN.UTF-8
Environment=XDG_RUNTIME_DIR=${RUNTIME_DIR}
Environment=DBUS_SESSION_BUS_ADDRESS=unix:path=${RUNTIME_DIR}/dbus.sock
ExecStart=${SES_DIR}/session.sh
Restart=always
RestartSec=15

[Install]
WantedBy=multi-user.target
EOF

cat > "/etc/systemd/system/${APP_DIR}.service" <<EOF
[Unit]
Description=${APP_DIR} helper
Requires=${APP_DIR}-disp.service ${APP_DIR}-sess.service
PartOf=${APP_DIR}-sess.service
After=${APP_DIR}-disp.service ${APP_DIR}-sess.service network-online.target

[Service]
User=${RELAY_USER}
Group=${RELAY_USER}
WorkingDirectory=${DATA_DIR}
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
Environment=DISPLAY=:99
Environment=LANG=zh_CN.UTF-8
Environment=LC_ALL=zh_CN.UTF-8
Environment=WXBRIDGE_DIR=${OPT_DIR}
Environment=WXBRIDGE_CONFIG=${CFG_FILE}
Environment=WXBRIDGE_LOG=${LOG_FILE}
Environment=WXBRIDGE_SHOT_DIR=${SHOT_DIR}
Environment=WXBRIDGE_STORE_DIR=${DATA_DIR}/nio_store
Environment=WXBRIDGE_LIBS=${OPT_DIR}/libs
Environment=WXBRIDGE_RESTART_REQ=${RESTART_REQ}
Environment=WXBRIDGE_SCRIPT=${OPT_DIR}/bridge.py
Environment=WXBRIDGE_UI_DRIVER=${OPT_DIR}/ui_driver.py
Environment=WXBRIDGE_NAMEGEN=${OPT_DIR}/namegen.py
ExecStart=${OPT_DIR}/launch.sh
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

cat > "/etc/systemd/system/${APP_DIR}-reload.path" <<EOF
[Unit]
Description=${APP_DIR} reload watcher

[Path]
PathExists=${RESTART_REQ}
Unit=${APP_DIR}-reload.service

[Install]
WantedBy=multi-user.target
EOF

cat > "/etc/systemd/system/${APP_DIR}-reload.service" <<EOF
[Unit]
Description=${APP_DIR} reload action
StartLimitIntervalSec=120
StartLimitBurst=2

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'rm -f ${RESTART_REQ} && systemctl restart ${APP_DIR}-sess.service'
EOF

if [[ $NO_FIREWALL -eq 0 ]]; then
  DNS_V4="$(awk '/^nameserver[ \t]+[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+/ {print $2}' /etc/resolv.conf | paste -sd', ' -)"
  LAN_RULE=""
  if [[ -n "$ALLOW_LAN_ENDPOINT" ]]; then
    EP_IP="${ALLOW_LAN_ENDPOINT%%:*}"
    EP_PORT="${ALLOW_LAN_ENDPOINT##*:}"
    LAN_RULE="    ip daddr ${EP_IP} tcp dport ${EP_PORT} accept"
  fi
  {
    echo "#!/usr/sbin/nft -f"
    echo "flush ruleset"
    echo "table inet jail_fw {"
    echo "  chain input {"
    echo "    type filter hook input priority 0; policy drop;"
    echo "    iif \"lo\" accept"
    echo "    ct state established,related accept"
    echo "  }"
    echo "  chain forward {"
    echo "    type filter hook forward priority 0; policy drop;"
    echo "  }"
    echo "  chain output {"
    echo "    type filter hook output priority 0; policy accept;"
    echo "    oif \"lo\" accept"
    echo "    ct state established,related accept"
    if [[ -n "$DNS_V4" ]]; then
      echo "    ip daddr { ${DNS_V4} } udp dport 53 accept"
      echo "    ip daddr { ${DNS_V4} } tcp dport 53 accept"
    fi
    [[ -n "$LAN_RULE" ]] && echo "$LAN_RULE"
    echo "    ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10, 169.254.0.0/16, 224.0.0.0/4 } reject"
    echo "    ip6 daddr { fc00::/7, fe80::/10, ff00::/8 } reject"
    echo "  }"
    echo "}"
  } > /etc/nftables.conf
  nft -c -f /etc/nftables.conf
  systemctl enable --now nftables.service
  nft -f /etc/nftables.conf
fi

systemctl daemon-reload
systemctl enable --now "${APP_DIR}-disp.service" "${APP_DIR}-sess.service" "${APP_DIR}.service" "${APP_DIR}-reload.path"

echo ""
echo "Done! Assigned identities:"
echo "  Client user  : ${CLIENT_USER}"
echo "  Relay user   : ${RELAY_USER}"
echo "  Install dir  : ${OPT_DIR}"
echo "  Config file  : ${CFG_FILE}"
echo "  Data dir     : ${DATA_DIR}"
echo "  Process name : ${PROC_NAME}"
echo "  Systemd units: ${APP_DIR}-disp.service, ${APP_DIR}-sess.service, ${APP_DIR}.service, ${APP_DIR}-reload.path"
echo "Send !help in your Matrix room for commands."
