#!/usr/bin/env python3
"""UI interaction driver for Xvfb desktop IM sessions.

All window geometry, screenshot cropping, coordinate-grid rendering, and
explicit user-requested pointer/keyboard actions live in this module so
settings or layout adjustments for different client versions stay isolated.
"""
import os
import subprocess
import time
from PIL import Image, ImageDraw, ImageFont


class UIDriver:
    def __init__(self, display=":99", shot_dir="/var/lib/jail-bridge/shots",
                 main_min_w=700, main_min_h=500, action_delay_sec=0.4,
                 grid_step=100, window_class="wechat", aux_class="wechatappex",
                 main_title="微信"):
        self.display = display
        self.shot_dir = shot_dir
        self.main_min_w = int(main_min_w)
        self.main_min_h = int(main_min_h)
        self.action_delay_sec = float(action_delay_sec)
        self.grid_step = int(grid_step)
        self.window_class = window_class
        self.aux_class = aux_class.lower()
        self.main_title = main_title
        os.environ["DISPLAY"] = self.display
        os.makedirs(self.shot_dir, exist_ok=True)

    def make_shot_path(self, prefix):
        return os.path.join(self.shot_dir, "%s-%d.png" % (prefix, int(time.time() * 1000)))

    @staticmethod
    def safe_unlink(path):
        if path and os.path.exists(path):
            try:
                os.unlink(path)
            except OSError:
                pass

    def xdo(self, *args, timeout=10):
        try:
            return subprocess.run(["xdotool", *map(str, args)],
                                  capture_output=True, text=True, timeout=timeout)
        except Exception:
            return subprocess.CompletedProcess(args, 1, "", "")

    def window_geo(self, wid):
        geo = self.xdo("getwindowgeometry", "--shell", wid).stdout
        d = dict(l.split("=", 1) for l in geo.splitlines() if "=" in l)
        try:
            return (int(d.get("X", 0)), int(d.get("Y", 0)), int(d["WIDTH"]), int(d["HEIGHT"]))
        except (KeyError, ValueError):
            return None

    def get_window_class(self, wid):
        try:
            r = subprocess.run(["xprop", "-id", str(wid), "WM_CLASS"],
                               capture_output=True, text=True, timeout=5)
            return r.stdout.lower()
        except Exception:
            return ""

    def list_windows(self, only_visible=False):
        """Return client windows excluding auxiliary embedded windows."""
        args = ["search"]
        if only_visible:
            args.append("--onlyvisible")
        args.extend(["--class", self.window_class])
        r = self.xdo(*args)
        res = []
        for wid in r.stdout.split():
            if self.aux_class and self.aux_class in self.get_window_class(wid):
                continue
            g = self.window_geo(wid)
            if not g:
                continue
            x, y, w, h = g
            title = self.xdo("getwindowname", wid).stdout.strip()
            res.append((wid, w, h, title, x, y))
        return res

    def main_window(self):
        mains = [w for w in self.list_windows(only_visible=False)
                 if w[1] >= self.main_min_w and w[2] >= self.main_min_h]
        if not mains:
            return None
        mains.sort(key=lambda t: (t[3] != self.main_title, -(t[1] * t[2])))
        return mains[0]

    def login_window(self):
        wins = [w for w in self.list_windows(only_visible=True)
                if 200 <= w[1] <= 450 and 260 <= w[2] <= 550]
        if not wins:
            return None
        wins.sort(key=lambda t: (t[3] != self.main_title, -(t[1] * t[2])))
        return wins[0]

    def has_attention(self, wid):
        try:
            r = subprocess.run(["xprop", "-id", str(wid), "_NET_WM_STATE"],
                               capture_output=True, text=True, timeout=5)
            return "_NET_WM_STATE_DEMANDS_ATTENTION" in r.stdout
        except Exception:
            return False

    def clear_attention(self, wid):
        try:
            subprocess.run(["wmctrl", "-i", "-r", str(wid), "-b", "remove,demands_attention"],
                           capture_output=True, timeout=5)
        except Exception:
            pass

    def raise_window(self, wid):
        self.xdo("windowmap", wid)
        self.xdo("windowraise", wid)
        self.xdo("windowactivate", "--sync", wid)
        time.sleep(self.action_delay_sec)

    def minimize_window(self, wid):
        self.xdo("windowminimize", wid)

    def click_at(self, x, y):
        """Explicit user-requested single click at exact screen coordinates."""
        self.xdo("mousemove", int(x), int(y), "click", 1)

    def press_key(self, keysym):
        """Explicit user-requested key press."""
        self.xdo("key", str(keysym))

    def screenshot_root(self, out_path):
        r = subprocess.run(["import", "-window", "root", out_path],
                           capture_output=True, timeout=30)
        return r.returncode == 0 and os.path.exists(out_path)

    def capture_window_from_root(self, wid, out_path):
        """Crop a window region from the root framebuffer to avoid Xvfb black tiles."""
        g = self.window_geo(wid)
        if not g:
            return False
        wx, wy, ww, wh = g
        root_tmp = self.make_shot_path("root")
        try:
            if not self.screenshot_root(root_tmp):
                return False
            im = Image.open(root_tmp)
            rw, rh = im.size
            box = (max(0, wx), max(0, wy), min(rw, wx + ww), min(rh, wy + wh))
            im.crop(box).save(out_path, "PNG")
            return os.path.exists(out_path)
        finally:
            self.safe_unlink(root_tmp)

    def capture_chat_list(self, wid, out_path, max_height=480):
        """Read-only capture of the left conversation list sidebar."""
        main_tmp = self.make_shot_path("main")
        try:
            if not self.capture_window_from_root(wid, main_tmp):
                return False
            im = Image.open(main_tmp)
            w, h = im.size
            crop_box = (min(54, w - 1), min(52, h - 1), min(320, w), min(max_height, h))
            im.crop(crop_box).save(out_path, "PNG")
            return os.path.exists(out_path)
        finally:
            self.safe_unlink(main_tmp)

    def draw_coord_grid(self, src_path, dst_path):
        step = max(25, self.grid_step)
        img = Image.open(src_path).convert("RGBA")
        w, h = img.size
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 14)
        except OSError:
            font = ImageFont.load_default()

        for x in range(0, w, step // 2):
            if x % step == 0:
                draw.line([(x, 0), (x, h)], fill=(0, 220, 255, 110), width=1)
            else:
                draw.line([(x, 0), (x, 12)], fill=(255, 220, 0, 180), width=1)
                draw.line([(x, h - 12), (x, h)], fill=(255, 220, 0, 180), width=1)
        for y in range(0, h, step // 2):
            if y % step == 0:
                draw.line([(0, y), (w, y)], fill=(0, 220, 255, 110), width=1)
            else:
                draw.line([(0, y), (12, y)], fill=(255, 220, 0, 180), width=1)
                draw.line([(w - 12, y), (w, y)], fill=(255, 220, 0, 180), width=1)

        def label(px, py, text):
            bb = draw.textbbox((0, 0), text, font=font)
            tw, th = bb[2] - bb[0], bb[3] - bb[1]
            draw.rectangle([px - 2, py - 1, px + tw + 2, py + th + 2], fill=(0, 0, 0, 180))
            draw.text((px, py), text, fill=(255, 255, 0, 255), font=font)

        for x in range(step, w, step):
            label(x + 3, 4, str(x))
            label(x + 3, h - 20, str(x))
        for y in range(step, h, step):
            label(4, y + 2, str(y))
            label(w - 42, y + 2, str(y))

        Image.alpha_composite(img, overlay).convert("RGB").save(dst_path, "PNG")
        return dst_path
