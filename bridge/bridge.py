#!/usr/bin/env python3
"""Read-only X11 notification & manual remote-view Matrix bridge.

Features:
- Zero-polling X11 event watcher (`xprop -spy _NET_WM_STATE`)
- Read-only sidebar screenshot alerts when a message arrives
- Explicit user-triggered remote controls (!shot, !click X Y, !key, !chats, !qr)
- Separate unprivileged account + host-vocabulary dynamic process naming
- Rate-limited, sudo-free !restart trigger via systemd PathExists
"""
import ctypes
import importlib.util
import json
import os
import queue
import select
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.environ.get("WXBRIDGE_DIR", "/opt/jail-bridge")
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

UI_DRIVER_PATH = os.environ.get("WXBRIDGE_UI_DRIVER", os.path.join(SCRIPT_DIR, "ui_driver.py"))
NAMEGEN_PATH = os.environ.get("WXBRIDGE_NAMEGEN", os.path.join(SCRIPT_DIR, "namegen.py"))
CONFIG_PATH = os.environ.get("WXBRIDGE_CONFIG", "/etc/jail-bridge/config.json")
LOG_PATH = os.environ.get("WXBRIDGE_LOG", "/var/lib/jail-bridge/bridge.log")
SHOT_DIR = os.environ.get("WXBRIDGE_SHOT_DIR", "/var/lib/jail-bridge/shots")
RESTART_REQ_PATH = os.environ.get("WXBRIDGE_RESTART_REQ", "/var/lib/jail-bridge/restart.req")
START_TIME = time.time()


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


UI_MOD = _load_module("ui_driver", UI_DRIVER_PATH)
NAMEGEN = _load_module("namegen", NAMEGEN_PATH)

with open(CONFIG_PATH, "r", encoding="utf-8") as _f:
    CFG = json.load(_f)

HS = CFG["homeserver"].rstrip("/")
TOKEN = CFG["access_token"]
ROOM = CFG["room_id"]
ALLOWED = CFG["allowed_user"]
HEARTBEAT_HOUR = int(CFG.get("heartbeat_hour", 9))
DISPLAY = CFG.get("display", ":99")
PROC_NAME = str(os.environ.get("WXBRIDGE_PROC_NAME", CFG.get("process_name", ""))).strip()

UI = UI_MOD.UIDriver(
    display=DISPLAY,
    shot_dir=SHOT_DIR,
    main_min_w=CFG.get("main_min_w", 700),
    main_min_h=CFG.get("main_min_h", 500),
    action_delay_sec=CFG.get("action_delay_sec", 0.4),
    grid_step=CFG.get("grid_step", 100),
    window_class=CFG.get("window_class", "wechat"),
    aux_class=CFG.get("aux_class", "wechatappex"),
    main_title=CFG.get("main_title", "微信"),
)

UI_LOCK = threading.Lock()
ALERT_LOCK = threading.Lock()
LAST_ALERT_TS = 0.0
LAST_UNREAD_TS = 0.0
LAST_RESTART_REQ_TS = 0.0
IGNORE_EVENTS_UNTIL = 0.0


def log(msg):
    line = "%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass
    sys.stderr.write(line)


def set_process_comm(name):
    if not name:
        return
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.prctl(15, name.encode("ascii", errors="ignore")[:15] + b"\x00", 0, 0, 0)
    except Exception as e:
        log("Failed to set comm: %r" % (e,))


# ---------------- Matrix Client ----------------

def _request(method, path, body=None, raw=None, content_type=None, timeout=60):
    url = HS + path
    headers = {"Authorization": "Bearer " + TOKEN}
    data = None
    if raw is not None:
        data = raw
        headers["Content-Type"] = content_type or "application/octet-stream"
    elif body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


def with_retry(fn, tries=8):
    delay = 2
    for _ in range(tries):
        try:
            return fn()
        except urllib.error.HTTPError as e:
            if e.code in (400, 401, 403, 404):
                log("matrix HTTP %s (no retry)" % e.code)
                return None
            log("matrix HTTP %s, retrying" % e.code)
        except Exception as e:
            log("matrix error %r, retrying" % (e,))
        time.sleep(delay)
        delay = min(delay * 2, 120)
    return None


def send_text(text):
    def go():
        txn = uuid.uuid4().hex
        return _request(
            "PUT",
            "/_matrix/client/v3/rooms/%s/send/m.room.message/%s"
            % (urllib.parse.quote(ROOM), txn),
            {"msgtype": "m.text", "body": text},
        )
    return with_retry(go)


def png_size(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", data[16:24])
    return (0, 0)


def send_image(path, caption=None):
    try:
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            send_text("Failed to read screenshot: %r" % (e,))
            return
        w, h = png_size(data)
        name = os.path.basename(path)

        def up():
            return _request(
                "POST", "/_matrix/media/v3/upload?filename=" + urllib.parse.quote(name),
                raw=data, content_type="image/png")
        r = with_retry(up)
        if not r or "content_uri" not in r:
            send_text("Failed to upload screenshot")
            return

        def go():
            txn = uuid.uuid4().hex
            return _request(
                "PUT",
                "/_matrix/client/v3/rooms/%s/send/m.room.message/%s"
                % (urllib.parse.quote(ROOM), txn),
                {"msgtype": "m.image", "body": caption or name, "url": r["content_uri"],
                 "info": {"mimetype": "image/png", "w": w, "h": h, "size": len(data)}})
        with_retry(go)
    finally:
        if path.startswith(SHOT_DIR):
            UI.safe_unlink(path)


OUTQ = queue.Queue()


def sender_loop():
    while True:
        kind, payload = OUTQ.get()
        try:
            if kind == "text":
                send_text(payload)
            elif kind == "image":
                send_image(*payload)
        except Exception as e:
            log("sender error %r" % (e,))


def say(text):
    OUTQ.put(("text", text))


def say_image(path, caption=None):
    OUTQ.put(("image", (path, caption)))


# ---------------- Helpers ----------------

def client_running():
    try:
        r = subprocess.run(["pgrep", "-xi", "%s|weixin" % UI.window_class],
                           capture_output=True, text=True)
        return r.returncode == 0 and bool(r.stdout.strip())
    except Exception:
        return False


def client_state():
    if UI.main_window() is not None:
        return "logged_in"
    if UI.list_windows(only_visible=True) or client_running():
        return "login_window"
    return "not_running"


def uptime_str():
    s = int(time.time() - START_TIME)
    return "%dd %dh %dm" % (s // 86400, s % 86400 // 3600, s % 3600 // 60)


def shoot_and_send(caption, login_only=False, with_grid=False):
    raw_p = UI.make_shot_path("raw")
    win = None
    if login_only:
        lw = UI.login_window()
        if lw:
            win = lw[0]
            UI.raise_window(win)
    ok = (UI.capture_window_from_root(win, raw_p) or UI.screenshot_root(raw_p)) if win else UI.screenshot_root(raw_p)
    if not ok:
        say("Screenshot failed (%s)" % caption)
        return
    if with_grid:
        grid_p = UI.make_shot_path("grid")
        try:
            UI.draw_coord_grid(raw_p, grid_p)
            UI.safe_unlink(raw_p)
            say_image(grid_p, caption)
            return
        except Exception as e:
            log("grid overlay error: %r" % (e,))
            UI.safe_unlink(grid_p)
    say_image(raw_p, caption)


def notify_unread_sidebar(wid):
    """Read-only: briefly raise main window, capture left chat list, minimize."""
    global IGNORE_EVENTS_UNTIL, LAST_UNREAD_TS
    if time.time() - LAST_UNREAD_TS < 10.0:
        UI.clear_attention(wid)
        return
    UI.raise_window(wid)
    out_p = UI.make_shot_path("chats")
    ok = UI.capture_chat_list(wid, out_p, max_height=480)
    UI.minimize_window(wid)
    time.sleep(0.25)
    if UI.has_attention(wid):
        UI.clear_attention(wid)
    IGNORE_EVENTS_UNTIL = time.time() + 2.5
    if ok:
        LAST_UNREAD_TS = time.time()
        say("New message alert (read-only chat list snapshot):")
        say_image(out_p, "Unread chat list")
    else:
        say("New message alert (snapshot failed; try !chats)")


def drain_pipe(pipe):
    fd = pipe.fileno()
    while True:
        r, _, _ = select.select([fd], [], [], 0)
        if not r:
            break
        if not pipe.readline():
            break


# ---------------- Event Watcher (zero polling) ----------------

def event_watcher_loop():
    global LAST_ALERT_TS
    prev_state = None
    while True:
        mw = UI.main_window()
        if mw is None:
            st = client_state()
            now = time.time()
            with ALERT_LOCK:
                if prev_state == "logged_in":
                    say("Session offline (state: %s). Use !shot / !click X Y to re-authenticate." % st)
                    shoot_and_send("Login window", login_only=True)
                    LAST_ALERT_TS = now
                elif prev_state is None:
                    say("Client not logged in (state: %s). Use !qr or !shot to view." % st)
                    shoot_and_send("Login window", login_only=True)
                    LAST_ALERT_TS = now
            prev_state = st
            time.sleep(15)
            continue

        wid = mw[0]
        if prev_state is None:
            log("Watcher started: logged_in (wid=%s), minimizing main window" % wid)
            UI.minimize_window(wid)
        elif prev_state != "logged_in":
            say("Session restored. Resumed event watcher.")
            UI.minimize_window(wid)
        prev_state = "logged_in"

        log("Starting xprop -spy on wid=%s" % wid)
        try:
            proc = subprocess.Popen(
                ["stdbuf", "-oL", "xprop", "-id", str(wid), "-spy", "_NET_WM_STATE"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
            )
            for line in proc.stdout:
                if time.time() < IGNORE_EVENTS_UNTIL:
                    continue
                if "_NET_WM_STATE_DEMANDS_ATTENTION" not in line:
                    continue
                time.sleep(1.2)
                if not UI.has_attention(wid):
                    drain_pipe(proc.stdout)
                    continue
                log("Event: DEMANDS_ATTENTION (wid=%s)" % wid)
                with UI_LOCK:
                    if UI.has_attention(wid):
                        notify_unread_sidebar(wid)
                drain_pipe(proc.stdout)
            proc.wait()
            log("xprop -spy exited (wid=%s closed/destroyed)" % wid)
        except Exception as e:
            log("event_watcher error: %r" % (e,))
            time.sleep(5)


def heartbeat_loop():
    last_day = None
    while True:
        time.sleep(600)
        st = client_state()
        now = time.time()
        lt = time.localtime()
        if st == "logged_in" and lt.tm_hour == HEARTBEAT_HOUR and last_day != lt.tm_yday:
            last_day = lt.tm_yday
            say("Heartbeat OK (uptime %s)" % uptime_str())
        elif st != "logged_in":
            with ALERT_LOCK:
                if now - LAST_ALERT_TS > 6 * 3600:
                    say("Session still offline (state: %s)" % st)
                    shoot_and_send("Login window", login_only=True)
                    LAST_ALERT_TS = now


# ---------------- Commands ----------------

HELP = (
    "Available commands:\n"
    "  !help                  Show this help\n"
    "  !status                Show client state, uptime, and process name\n"
    "  !chats                 Capture left chat list (read-only)\n"
    "  !shot                  Full screenshot with coordinate grid\n"
    "  !shot raw              Full screenshot without grid\n"
    "  !qr                    Capture login window\n"
    "  !click X Y             Click exact screen coordinates and return screenshot\n"
    "  !key <keysym>          Send a single X11 key and return screenshot\n"
    "  !min                   Minimize main window\n"
    "  !rename <name|random>  Rename relay process (hot restart, session stays online)\n"
    "  !restart               Request session restart via systemd PathExists (no sudo)"
)


def handle_command(text):
    global IGNORE_EVENTS_UNTIL, LAST_RESTART_REQ_TS
    raw = text.strip()
    if not raw.startswith("!"):
        return
    parts = raw.split()
    cmd = parts[0].lower()

    if cmd == "!help":
        say(HELP)
    elif cmd == "!status":
        wins = UI.list_windows(only_visible=False)
        say("state: %s | windows: %d | proc: %s | watcher: xprop -spy | uptime: %s" % (
            client_state(), len(wins), PROC_NAME or "python3", uptime_str()))
    elif cmd == "!chats":
        with UI_LOCK:
            mw = UI.main_window()
            if mw is None:
                say("Client not logged in (state: %s)" % client_state())
                return
            wid = mw[0]
            UI.raise_window(wid)
            out_p = UI.make_shot_path("chats")
            ok = UI.capture_chat_list(wid, out_p, max_height=620)
            UI.minimize_window(wid)
            IGNORE_EVENTS_UNTIL = time.time() + 2.5
        if ok:
            say_image(out_p, "Chat list")
        else:
            say("Failed to capture chat list")
    elif cmd == "!shot":
        is_raw = len(parts) >= 2 and parts[1].lower() == "raw"
        shoot_and_send("Full screen" + (" (raw)" if is_raw else " (grid)"),
                       with_grid=not is_raw)
    elif cmd == "!qr":
        with UI_LOCK:
            shoot_and_send("Login window", login_only=True)
    elif cmd == "!click" and len(parts) == 3:
        try:
            x, y = int(parts[1]), int(parts[2])
        except ValueError:
            say("Usage: !click X Y")
            return
        with UI_LOCK:
            UI.click_at(x, y)
            time.sleep(1.5)
            shoot_and_send("After click (%d,%d)" % (x, y), with_grid=True)
    elif cmd == "!key" and len(parts) >= 2:
        key = parts[1]
        if not all(c.isalnum() or c in "_+-" for c in key):
            say("Invalid keysym")
            return
        with UI_LOCK:
            UI.press_key(key)
            time.sleep(1.5)
            shoot_and_send("After key %s" % key, with_grid=True)
    elif cmd == "!min":
        mw = UI.main_window()
        if mw:
            UI.minimize_window(mw[0])
            say("Minimized main window")
        else:
            say("Main window not found (state: %s)" % client_state())
    elif cmd == "!rename":
        if len(parts) < 2:
            say("Usage: !rename <name> or !rename random (current: %s)" % (PROC_NAME or "python3"))
            return
        req = parts[1].strip()
        if req.lower() == "random":
            new_name = NAMEGEN.generate_name(kind="proc")
        else:
            if not NAMEGEN.validate_name(req, "proc"):
                say("Invalid name: 3-15 chars, lowercase letter start, [a-z0-9_-].")
                return
            if req != PROC_NAME and req in NAMEGEN.existing_names():
                say("Name '%s' collides with an existing host binary/user/process." % req)
                return
            new_name = req
        CFG["process_name"] = new_name
        with open(CONFIG_PATH, "w", encoding="utf-8") as cf:
            json.dump(CFG, cf, ensure_ascii=False, indent=2)
            cf.write("\n")
        set_process_comm(new_name)
        say("Process name updated to `%s`. Restarting relay service (client session untouched)..." % new_name)
        time.sleep(2.0)
        os._exit(0)
    elif cmd == "!restart":
        now = time.time()
        if now - LAST_RESTART_REQ_TS < 60:
            say("Restart cooldown active (%ds remaining)." % max(1, int(60 - (now - LAST_RESTART_REQ_TS))))
            return
        try:
            with open(RESTART_REQ_PATH, "w", encoding="utf-8") as rf:
                rf.write("%d\n" % int(now))
            LAST_RESTART_REQ_TS = now
            say("Session restart requested via systemd PathExists trigger.")
        except OSError as e:
            say("Restart request failed: %r" % (e,))
    else:
        say("Unknown command. Send !help for usage.")


def sync_loop():
    flt = json.dumps({"room": {"rooms": [ROOM], "timeline": {"limit": 20},
                               "state": {"types": []}, "ephemeral": {"types": []},
                               "account_data": {"types": []}},
                      "presence": {"types": []}, "account_data": {"types": []}})
    since = None
    first = True
    while True:
        try:
            q = "?timeout=30000&filter=" + urllib.parse.quote(flt)
            if since:
                q += "&since=" + urllib.parse.quote(since)
            r = _request("GET", "/_matrix/client/v3/sync" + q, timeout=70)
        except Exception as e:
            log("sync error: %r" % (e,))
            time.sleep(10)
            continue
        since = r.get("next_batch", since)
        for rid in r.get("rooms", {}).get("invite", {}).keys():
            if rid == ROOM:
                try:
                    _request("POST", "/_matrix/client/v3/join/%s" % urllib.parse.quote(rid), {})
                except Exception as e:
                    log("join failed: %r" % (e,))
        if first:
            first = False
            continue
        room = r.get("rooms", {}).get("join", {}).get(ROOM)
        if not room:
            continue
        for ev in room.get("timeline", {}).get("events", []):
            if ev.get("type") != "m.room.message" or ev.get("sender") != ALLOWED:
                continue
            body = ev.get("content", {}).get("body", "")
            if body.startswith("!"):
                try:
                    handle_command(body)
                except Exception as e:
                    log("command error: %r" % (e,))
                    say("Command error: %r" % (e,))


def main():
    if PROC_NAME:
        set_process_comm(PROC_NAME)
    threading.Thread(target=sender_loop, daemon=True).start()
    threading.Thread(target=sync_loop, daemon=True).start()
    threading.Thread(target=event_watcher_loop, daemon=True).start()
    threading.Thread(target=heartbeat_loop, daemon=True).start()
    say("Relay started (proc: `%s`, watcher: xprop -spy). Send !help for commands." % (PROC_NAME or "python3"))
    log("Started (proc=%s)" % (PROC_NAME or "python3"))
    threading.Event().wait()


if __name__ == "__main__":
    main()
