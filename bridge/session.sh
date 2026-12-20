#!/bin/bash
# 仅负责: 固定 socket 的 dbus-daemon + openbox + 微信守护循环
# wxbridge.service 独立运行，重启 wxbridge 不会影响微信登录状态。
set -u
WECHAT_BIN="${WECHAT_BIN:-/usr/bin/wechat}"
RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp/wx-runtime}"
SOCK="$RUNTIME_DIR/dbus.sock"

mkdir -p "$RUNTIME_DIR"
chmod 700 "$RUNTIME_DIR"
rm -f "$SOCK"

dbus-daemon --session --address="unix:path=$SOCK" --nofork --nopidfile &
DBUS_PID=$!

# 等待 socket 就绪
for _ in $(seq 1 20); do
  [ -S "$SOCK" ] && break
  sleep 0.25
done

export DBUS_SESSION_BUS_ADDRESS="unix:path=$SOCK"
openbox &

# 最多等 8 秒让 wxbridge.service 注册通知与托盘服务（超时也继续启动微信）
wait_dbus_name() {
  local name="$1"
  for _ in $(seq 1 16); do
    if dbus-send --session --print-reply --dest=org.freedesktop.DBus /org/freedesktop/DBus \
        org.freedesktop.DBus.GetNameOwner string:"$name" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.5
  done
  return 1
}

wait_dbus_name org.freedesktop.Notifications
wait_dbus_name org.kde.StatusNotifierWatcher

(
  while true; do
    "$WECHAT_BIN"
    sleep 10
  done
) &

# 只随 dbus-daemon 退出，避免子进程变动影响微信
wait "$DBUS_PID"
exit 1
