#!/bin/bash
# WeChatForward2Element — Proxmox VE 宿主机可选外层加固脚本
# 用途: 为指定的微信隔离 LXC 容器添加 /sys 与 /proc 硬件信息遮蔽挂载，并生成 <CTID>.fw 出站私网封锁规则。
# 注意: 需在 PVE 宿主机以 root 运行，挂载改动将在下次重启该容器后生效。
set -euo pipefail

CTID=""
GW_IP=""
AUTO_YES=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --yes|-y) AUTO_YES=1; shift ;;
    -h|--help) echo "用法: sudo $0 <CTID> [GATEWAY_IP] [--yes]"; exit 0 ;;
    *)
      if [[ -z "$CTID" ]]; then CTID="$1"
      elif [[ -z "$GW_IP" ]]; then GW_IP="$1"
      else echo "多余参数: $1" >&2; exit 1; fi
      shift ;;
  esac
done

[[ $EUID -eq 0 ]] || { echo "请在 PVE 宿主机以 root 权限运行。" >&2; exit 1; }
[[ "$CTID" =~ ^[0-9]+$ ]] || { echo "请提供有效的数字 CTID。" >&2; exit 1; }

CONF="/etc/pve/lxc/${CTID}.conf"
[[ -f "$CONF" ]] || { echo "未找到容器配置: $CONF" >&2; exit 1; }

if [[ -z "$GW_IP" ]]; then
  GW_IP="$(grep -oE 'gw=[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+' "$CONF" | head -1 | cut -d= -f2 || true)"
fi
[[ -n "$GW_IP" ]] || { echo "未能从 $CONF 自动识别网关 IP，请手动传入第二个参数 <GATEWAY_IP>。" >&2; exit 1; }

PCI_DIR="$(ls -d /sys/devices/pci* 2>/dev/null | head -1 | sed 's|^/||')"

cat <<EOF

================= 将在 PVE 宿主机执行 =================
目标容器: CT ${CTID} (${CONF})
网关/DNS: ${GW_IP}
1. 创建只读空遮蔽源 /var/lib/lxc-masks/{empty-dir,empty-file}
2. 幂等追加 /sys 与 /proc 隐私遮蔽挂载 (dmi/firmware/pci/virtual-block/cmdline/modules)
3. 写入 /etc/pve/firewall/${CTID}.fw (仅允许访问 ${GW_IP}:53 与公网出站，拒绝私网与全部入站)
======================================================
EOF

if [[ $AUTO_YES -ne 1 ]]; then
  read -rp "确认授权执行以上宿主机加固? [y/N]: " ans
  [[ "$ans" =~ ^[Yy]$ ]] || { echo "已取消。"; exit 0; }
fi

install -d -m 0555 /var/lib/lxc-masks/empty-dir
install -m 0444 /dev/null /var/lib/lxc-masks/empty-file

MASKS=(
  "lxc.mount.entry: /var/lib/lxc-masks/empty-dir sys/devices/virtual/dmi none bind,ro 0 0"
  "lxc.mount.entry: /var/lib/lxc-masks/empty-dir sys/firmware none bind,ro 0 0"
  "lxc.mount.entry: /var/lib/lxc-masks/empty-dir sys/devices/virtual/block none bind,ro 0 0"
  "lxc.mount.entry: /var/lib/lxc-masks/empty-file proc/cmdline none bind,ro 0 0"
  "lxc.mount.entry: /var/lib/lxc-masks/empty-file proc/modules none bind,ro 0 0"
)
[[ -n "$PCI_DIR" ]] && MASKS+=("lxc.mount.entry: /var/lib/lxc-masks/empty-dir ${PCI_DIR} none bind,ro 0 0")

for line in "${MASKS[@]}"; do
  if ! grep -qxF "$line" "$CONF"; then
    echo "$line" >> "$CONF"
    echo "已追加: $line"
  else
    echo "已存在: $line"
  fi
done

cat > "/etc/pve/firewall/${CTID}.fw" <<EOF
[OPTIONS]
enable: 1
policy_in: DROP
policy_out: DROP
ipfilter: 1
macfilter: 1
dhcp: 0
ndp: 0
radv: 0

[RULES]
OUT ACCEPT -dest ${GW_IP} -p udp -dport 53
OUT ACCEPT -dest ${GW_IP} -p tcp -dport 53
OUT REJECT -dest 10.0.0.0/8
OUT REJECT -dest 172.16.0.0/12
OUT REJECT -dest 192.168.0.0/16
OUT REJECT -dest 100.64.0.0/10
OUT REJECT -dest 169.254.0.0/16
OUT REJECT -dest 224.0.0.0/4
OUT ACCEPT
EOF

echo "已写入 /etc/pve/firewall/${CTID}.fw。"
echo "提示: 若 PVE 数据中心防火墙尚未启用，请确认 cluster.fw 中 enable: 1 且 policy_in/out: ACCEPT (host.fw 可设为 enable: 0 以免影响宿主机自身)。"
echo "提示: 新增的遮蔽挂载需执行 'pct reboot ${CTID}' 后生效。"
