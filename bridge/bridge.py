#!/usr/bin/env python3
"""Read-only X11 notification & manual remote-view Matrix bridge.

Features:
- Zero-polling X11 event watcher (`xprop -spy _NET_WM_STATE`)
- Read-only sidebar screenshot alerts when a message arrives
- Explicit user-triggered remote controls (!shot, !click X Y, !key, !chats, !qr)
- Separate unprivileged account + host-vocabulary dynamic process naming
- Rate-limited, sudo-free !restart trigger via systemd PathExists
"""
import asyncio
import concurrent.futures
import ctypes
import importlib.util
import io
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
LIBS_DIR = os.environ.get("WXBRIDGE_LIBS", os.path.join(SCRIPT_DIR, "libs"))
STORE_DIR = os.environ.get("WXBRIDGE_STORE_DIR", os.path.join(os.path.dirname(LOG_PATH), "nio_store"))
START_TIME = time.time()
BOOT_TS_MS = int(START_TIME * 1000)

if os.path.isdir(LIBS_DIR) and LIBS_DIR not in sys.path:
    sys.path.insert(0, LIBS_DIR)

from nio import (
    AsyncClient,
    AsyncClientConfig,
    InviteMemberEvent,
    MegolmEvent,
    RoomMessageText,
    UploadResponse,
)
from nio.crypto.attachments import encrypt_attachment

os.makedirs(STORE_DIR, exist_ok=True)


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
ENABLE_E2EE = bool(CFG.get("enable_e2ee", True))
E2EE_ACTIVE = False
CMD_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=1)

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


# ---------------- Matrix Client (matrix-nio + E2EE) ----------------

def _whoami():
    url = HS + "/_matrix/client/v3/account/whoami"
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + TOKEN})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


def png_size(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", data[16:24])
    return (0, 0)


OUTQ = queue.Queue()


def say(text):
    OUTQ.put(("text", text))


def say_image(path, caption=None):
    OUTQ.put(("image", (path, caption)))


def _trust_allowed_devices(client):
    try:
        if ALLOWED in client.device_store.users:
            for dev in client.device_store[ALLOWED].values():
                if not dev.verified:
                    client.verify_device(dev)
    except Exception as e:
        log("device trust warning: %r" % (e,))


async def _async_send_text(client, text):
    for attempt in range(5):
        try:
            _trust_allowed_devices(client)
            await client.room_send(
                room_id=ROOM,
                message_type="m.room.message",
                content={"msgtype": "m.text", "body": text},
                ignore_unverified_devices=True,
            )
            return
        except Exception as e:
            log("send_text error (%d): %r" % (attempt + 1, e))
            await asyncio.sleep(min(2 ** attempt, 30))


async def _async_send_image(client, path, caption=None):
    try:
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            await _async_send_text(client, "Failed to read screenshot: %r" % (e,))
            return
        w, h = png_size(data)
        name = os.path.basename(path)
        room = client.rooms.get(ROOM)
        is_enc = bool(room and room.encrypted)
        for attempt in range(5):
            try:
                _trust_allowed_devices(client)
                if is_enc:
                    ciphertext, file_dict = encrypt_attachment(data)
                    resp, _ = await client.upload(
                        io.BytesIO(ciphertext),
                        content_type="application/octet-stream",
                        filename=name,
                        filesize=len(ciphertext),
                    )
                    if not isinstance(resp, UploadResponse):
                        raise RuntimeError("upload failed: %r" % (resp,))
                    file_dict["url"] = resp.content_uri
                    content = {
                        "msgtype": "m.image",
                        "body": caption or name,
                        "file": file_dict,
                        "info": {"mimetype": "image/png", "w": w, "h": h, "size": len(data)},
                    }
                else:
                    resp, _ = await client.upload(
                        io.BytesIO(data),
                        content_type="image/png",
                        filename=name,
                        filesize=len(data),
                    )
                    if not isinstance(resp, UploadResponse):
                        raise RuntimeError("upload failed: %r" % (resp,))
                    content = {
                        "msgtype": "m.image",
                        "body": caption or name,
                        "url": resp.content_uri,
                        "info": {"mimetype": "image/png", "w": w, "h": h, "size": len(data)},
                    }
                await client.room_send(
                    room_id=ROOM,
                    message_type="m.room.message",
                    content=content,
                    ignore_unverified_devices=True,
                )
                return
            except Exception as e:
                log("send_image error (%d): %r" % (attempt + 1, e))
                await asyncio.sleep(min(2 ** attempt, 30))
        await _async_send_text(client, "Failed to upload screenshot")
    finally:
        if path.startswith(SHOT_DIR):
            UI.safe_unlink(path)


async def _outbox_worker(client):
    loop = asyncio.get_running_loop()
    while True:
        kind, payload = await loop.run_in_executor(None, OUTQ.get)
        try:
            if kind == "text":
                await _async_send_text(client, payload)
            elif kind == "image":
                await _async_send_image(client, *payload)
        except Exception as e:
            log("outbox error: %r" % (e,))


def _run_command_safe(body):
    try:
        handle_command(body)
    except Exception as e:
        log("command error: %r" % (e,))
        say("Command error: %r" % (e,))


async def _matrix_main():
    global E2EE_ACTIVE
    user_id = str(CFG.get("user_id") or "").strip()
    device_id = str(CFG.get("device_id") or "").strip()
    if not user_id or not device_id:
        who = _whoami()
        user_id = who["user_id"]
        device_id = who["device_id"]
        CFG["user_id"] = user_id
        CFG["device_id"] = device_id
        with open(CONFIG_PATH, "w", encoding="utf-8") as cf:
            json.dump(CFG, cf, ensure_ascii=False, indent=2)
            cf.write("\n")

    client_cfg = AsyncClientConfig(
        max_limit_exceeded=0,
        max_timeouts=0,
        store_sync_tokens=True,
        encryption_enabled=True,
    )
    client = AsyncClient(HS, user_id, device_id=device_id, store_path=STORE_DIR, config=client_cfg)
    client.restore_login(user_id=user_id, device_id=device_id, access_token=TOKEN)
    client.load_store()

    if client.should_upload_keys:
        await client.keys_upload()

    async def on_message(room, event):
        if room.room_id != ROOM or event.sender != ALLOWED:
            return
        if getattr(event, "server_timestamp", 0) < BOOT_TS_MS:
            return
        body = event.body or ""
        if body.startswith("!"):
            CMD_POOL.submit(_run_command_safe, body)

    async def on_megolm(room, event):
        if room.room_id == ROOM:
            log("undecryptable Megolm event: session=%s sender=%s" % (event.session_id, event.sender))

    async def on_invite(room, event):
        if room.room_id == ROOM and event.membership == "invite" and event.state_key == user_id:
            await client.room_join(room.room_id)

    client.add_event_callback(on_message, RoomMessageText)
    client.add_event_callback(on_megolm, MegolmEvent)
    client.add_event_callback(on_invite, InviteMemberEvent)

    await client.sync(timeout=10000, full_state=True)
    if client.should_query_keys:
        await client.keys_query()
    _trust_allowed_devices(client)

    room = client.rooms.get(ROOM)
    if room is not None and not room.encrypted and ENABLE_E2EE:
        await client.room_put_state(
            room_id=ROOM,
            event_type="m.room.encryption",
            content={"algorithm": "m.megolm.v1.aes-sha2"},
            state_key="",
        )
        await client.sync(timeout=5000)
        room = client.rooms.get(ROOM)

    E2EE_ACTIVE = bool(room and room.encrypted)
    log("Matrix E2EE active=%s room=%s" % (E2EE_ACTIVE, ROOM))
    say("Relay started (E2EE: %s | proc: `%s` | watcher: xprop -spy). Send !help for commands." % (
        "Megolm" if E2EE_ACTIVE else "off", PROC_NAME or "python3"))

    sender_task = asyncio.create_task(_outbox_worker(client))
    try:
        await client.sync_forever(timeout=30000, full_state=True)
    finally:
        sender_task.cancel()
        await client.close()


def matrix_thread_main():
    while True:
        try:
            asyncio.run(_matrix_main())
        except Exception as e:
            log("Matrix loop error, retrying in 5s: %r" % (e,))
            time.sleep(5)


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
        say("state: %s | e2ee: %s | windows: %d | proc: %s | watcher: xprop -spy | uptime: %s" % (
            client_state(), "Megolm" if E2EE_ACTIVE else "off",
            len(wins), PROC_NAME or "python3", uptime_str()))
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


def main():
    if PROC_NAME:
        set_process_comm(PROC_NAME)
    threading.Thread(target=matrix_thread_main, daemon=True).start()
    threading.Thread(target=event_watcher_loop, daemon=True).start()
    threading.Thread(target=heartbeat_loop, daemon=True).start()
    log("Started (E2EE / proc=%s)" % (PROC_NAME or "python3"))
    threading.Event().wait()


if __name__ == "__main__":
    main()
