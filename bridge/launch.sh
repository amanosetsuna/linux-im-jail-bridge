#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CFG="${WXBRIDGE_CONFIG:-/etc/jail-bridge/config.json}"
SCRIPT="${WXBRIDGE_SCRIPT:-$SCRIPT_DIR/bridge.py}"
NAMEGEN="${WXBRIDGE_NAMEGEN:-$SCRIPT_DIR/namegen.py}"
LIBS="${WXBRIDGE_LIBS:-$SCRIPT_DIR/libs}"

PROC_NAME=$(/usr/bin/python3 -I - "$CFG" "$NAMEGEN" <<'PY'
import importlib.util, json, sys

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
export WXBRIDGE_LIBS="$LIBS"
exec -a "$PROC_NAME" /usr/bin/python3 -I - < "$SCRIPT"
