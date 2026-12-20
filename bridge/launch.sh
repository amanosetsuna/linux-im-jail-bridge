#!/bin/bash
# 启动器: 首次启动若未设置 process_name，调用同目录 namegen.py 从本机词根动态生成不撞名名称并写回 config.json；
# 然后通过 exec -a + python3 -I - 从 stdin 加载脚本，隐藏命令行中的 python3 与脚本路径。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CFG="${WXBRIDGE_CONFIG:-/etc/wxbridge/config.json}"
SCRIPT="${WXBRIDGE_SCRIPT:-$SCRIPT_DIR/bridge.py}"
NAMEGEN="${WXBRIDGE_NAMEGEN:-$SCRIPT_DIR/namegen.py}"

PROC_NAME=$(/usr/bin/python3 -I - "$CFG" "$NAMEGEN" <<'PY'
import importlib.util, json, os, sys

cfg_path, ng_path = sys.argv[1], sys.argv[2]
spec = importlib.util.spec_from_file_location("namegen", ng_path)
ng = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ng)

with open(cfg_path, "r", encoding="utf-8") as f:
    cfg = json.load(f)

cur = str(cfg.get("process_name") or "").strip()
if not ng.validate_name(cur, "proc"):
    cur = ng.generate_name(kind="proc")
    cfg["process_name"] = cur
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")

print(cur)
PY
)

export WXBRIDGE_PROC_NAME="$PROC_NAME"
export WXBRIDGE_NAMEGEN="$NAMEGEN"
exec -a "$PROC_NAME" /usr/bin/python3 -I - < "$SCRIPT"
