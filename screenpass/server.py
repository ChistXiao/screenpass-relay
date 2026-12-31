#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ScreenPass Relay - generic screen-rendered code relay server.

The server captures a configured source (a desktop window via Win32 PrintWindow,
or an image directory), decodes QR payloads, renders a cache image, and exposes
a password-gated web page plus JSON API. Optional modules:

* UI action helpers (window restore, tab refresh, in-page refresh button clicks)
  are useful for canvas-rendered mini-program codes that have no on-disk cache.
* Counter OCR tracking can watch a numeric field (balance, credits, coins...)
  and record confirmed decreases as events with an optional quota summary.

Run:  python -m screenpass.server --config config/<profile>.json
"""
import argparse
import ctypes
import ctypes.wintypes as wt
from datetime import date, datetime, time as dtime, timedelta
import glob
import hashlib
import hmac
import html
import io
import json
import logging
import math
import os
import re
import secrets
import statistics
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import cv2
import numpy as np

from .config import load_config, PROJECT_ROOT


def _arg_config():
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--config", default=None)
    args, _ = ap.parse_known_args()
    return args.config


CONFIG = load_config(_arg_config())
APP = CONFIG["app"]
CAP_CFG = CONFIG["capture"]
CODE_CFG = CONFIG["code"]
ACT_CFG = CONFIG["actions"]
CNT_CFG = CONFIG["counter"]
AUTH_CFG = CONFIG["auth"]
SRV_CFG = CONFIG["server"]
TU_CFG = CONFIG["tunnel"]
ROOT = PROJECT_ROOT
PAGE_FILE = SRV_CFG["page_template"]
RUNTIME_DIR = CONFIG["runtime_dir"]
STATE_DIR = os.path.join(RUNTIME_DIR, "state")
LOG_DIR = os.path.join(RUNTIME_DIR, "logs")
CACHE_PNG = os.path.join(STATE_DIR, "qr_latest.png")
RAW_PNG = os.path.join(STATE_DIR, "window_latest.jpg")
HISTORY_LOG = os.path.join(STATE_DIR, "history.log")
TOKEN_FILE = os.path.join(STATE_DIR, "token.txt")
SERVER_PID_FILE = os.path.join(STATE_DIR, "server.pid")

# --- auth / events ---
CKA_PATH = os.environ.get("SCREENPASS_PASSFILE", AUTH_CFG["password_file"])
PASSWORD_STATE_FILE = os.path.join(STATE_DIR, "password_state.json")
_EVT_PREFIX = CNT_CFG.get("records_prefix", "events")
EVENTS_CSV = os.path.join(STATE_DIR, _EVT_PREFIX + ".csv")
EVENTS_JSONL = os.path.join(STATE_DIR, _EVT_PREFIX + ".jsonl")
BALANCE_ANOMALY_LOG = os.path.join(STATE_DIR, "counter_anomalies.log")
DAY_MS = 24 * 3600 * 1000
SESSION_TTL_MS = int(AUTH_CFG["session_ttl_h"] * 3600 * 1000)
LOGIN_WINDOW_MS = int(AUTH_CFG["fail_window_min"] * 60 * 1000)
LOGIN_MAX_FAILS = int(AUTH_CFG["max_failures"])
LOGIN_BLOCK_MS = int(AUTH_CFG["block_min"] * 60 * 1000)
LOGIN_ERROR_DELAY = float(AUTH_CFG["error_delay_ms"]) / 1000.0
OCR_MIN_INTERVAL = float(CNT_CFG["ocr_min_interval_s"])
OCR_PERIODIC_INTERVAL = float(CNT_CFG["ocr_periodic_interval_s"])
ACTIVE_CAPTURE_INTERVAL = float(CAP_CFG["interval_active_s"])
IDLE_CAPTURE_INTERVAL = float(CAP_CFG["interval_idle_s"])
VIEWER_ACTIVE_WINDOW = float(CAP_CFG["viewer_active_window_s"])
OCR_BOOST_SECONDS = float(ACT_CFG["value_refresh"]["ocr_boost_s"])
FAST_WINDOW_S = float(CAP_CFG["fast_window_s"])

BIND_HOST = os.environ.get("SCREENPASS_HOST", SRV_CFG["host"])
PORT = int(os.environ.get("SCREENPASS_PORT", str(SRV_CFG["port"])))
WINDOW_TITLE_KEY = CAP_CFG["window_title_contains"]
TARGET_EXE = CAP_CFG["process_exe"].lower()
DEFAULT_EXPIRE_MS = int(CODE_CFG["fallback_expire_ms"])
QUOTA_TOTAL = int(APP.get("quota_total") or 0)
CAPTURE_INTERVAL = ACTIVE_CAPTURE_INTERVAL
ONDEMAND_MAX_AGE = float(CAP_CFG["on_demand_max_age_s"])
OK_GRACE_MS = int(CAP_CFG["ok_grace_ms"])
TITLE_REFRESH_EVERY = float(CAP_CFG["title_refresh_every_s"])
SOURCE_MODE = CAP_CFG.get("mode", "window")
PASSWORD_LENGTH = max(4, int(AUTH_CFG.get("password_length", 4)))
IMAGE_MIN_INTERVAL = float(CAP_CFG["image_dir"].get("min_interval_s", 0.0))

os.makedirs(STATE_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)

_log_handlers = [logging.FileHandler(os.path.join(LOG_DIR, "server.log"), encoding="utf-8")]
if sys.stderr is not None:
    _log_handlers.append(logging.StreamHandler())
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", handlers=_log_handlers)
log = logging.getLogger("screenpass")


def now_ms():
    return int(time.time() * 1000)


def fmt_local(ms):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ms / 1000.0)) if ms else ""


# --------------------------------------------------------------------------------------
# Win32 绑定
# --------------------------------------------------------------------------------------
user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

user32.EnumWindows.argtypes = [ctypes.c_void_p, wt.LPARAM]
user32.EnumWindows.restype = wt.BOOL
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindowVisible.restype = wt.BOOL
user32.IsWindow.argtypes = [wt.HWND]
user32.IsWindow.restype = wt.BOOL
user32.IsIconic.argtypes = [wt.HWND]
user32.IsIconic.restype = wt.BOOL
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.ShowWindow.restype = wt.BOOL
user32.SetWindowPos.argtypes = [wt.HWND, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wt.UINT]
user32.SetWindowPos.restype = wt.BOOL
user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetClientRect.restype = wt.BOOL
user32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
user32.ClientToScreen.restype = wt.BOOL
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostMessageW.restype = wt.BOOL
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetWindowRect.restype = wt.BOOL
user32.GetWindowDC.argtypes = [wt.HWND]
user32.GetWindowDC.restype = wt.HDC
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
user32.PrintWindow.restype = wt.BOOL
gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
gdi32.GetDIBits.restype = ctypes.c_int
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.DeleteObject.restype = wt.BOOL
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.DeleteDC.restype = wt.BOOL
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.CloseHandle.restype = wt.BOOL

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PW_RENDERFULLCONTENT = 0x00000002
BI_RGB = 0
SW_SHOWNOACTIVATE = 4
SW_MINIMIZE = 6
SW_RESTORE = 9
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
MK_LBUTTON = 0x0001


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
    ]


_enum_cb_type = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)


def _proc_exe_name(pid):
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        size = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
    finally:
        kernel32.CloseHandle(h)
    return ""


def find_target_window():
    """Locate the top-level window whose title/process match the profile (minimized allowed)."""
    exact, fallback = [], []

    @_enum_cb_type
    def cb(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value
            pid = wt.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if _proc_exe_name(pid.value) != TARGET_EXE:
                return True
            if WINDOW_TITLE_KEY in title:
                exact.append((hwnd, title))
            elif title.strip() and title.strip() not in ("微信", "Weixin", "WeChat"):
                fallback.append((hwnd, title))
        except Exception:
            pass
        return True

    user32.EnumWindows(cb, 0)
    return (exact or fallback or [None])[0]


def grab_window(hwnd):
    rect = wt.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    w, h = rect.right - rect.left, rect.bottom - rect.top
    if w <= 0 or h <= 0 or w > 8000 or h > 8000:
        return None
    hdc = user32.GetWindowDC(hwnd)
    if not hdc:
        return None
    mdc = bmp = None
    try:
        mdc = gdi32.CreateCompatibleDC(hdc)
        bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
        if not mdc or not bmp:
            return None
        gdi32.SelectObject(mdc, bmp)
        if not user32.PrintWindow(hwnd, mdc, PW_RENDERFULLCONTENT):
            return None
        bi = BITMAPINFOHEADER()
        bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.biWidth = w
        bi.biHeight = -h
        bi.biPlanes = 1
        bi.biBitCount = 32
        bi.biCompression = BI_RGB
        buf = ctypes.create_string_buffer(w * h * 4)
        if gdi32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0) != h:
            return None
        return np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 4)[:, :, :3].copy()
    finally:
        if bmp:
            gdi32.DeleteObject(bmp)
        if mdc:
            gdi32.DeleteDC(mdc)
        user32.ReleaseDC(hwnd, hdc)


# --------------------------------------------------------------------------------------
# 口令管理：按自然日 0 点从上到下轮换；用尽后锁定，追加新密码后启用下一条
# --------------------------------------------------------------------------------------
class PasswordManager:
    """密码按自然日轮换：每晚本地时间 00:00 切换到密码文件的下一条（从上到下）。
    - 当前日对应的 password 生效至当日 23:59:59；到 0 点自动切下一条；
    - 列表用尽则锁定；用尽后若在文件末尾追加新密码，立即启用下一条并生效到当日结束；
    - 若一次性追加多条，后续每天 0 点继续按顺序切换。状态持久化在 state/password_state.json。"""

    def __init__(self, path=CKA_PATH):
        self.path = path
        self.lock = threading.RLock()
        self.passwords = []
        self._mtime = None
        self.index = 0
        self.day = date.today().isoformat()      # 当前密码对应的自然日 YYYY-MM-DD
        self.activated_at_ms = 0                 # 该自然日 00:00 的本地时间戳（兼容旧字段）
        self.locked = True
        self.epoch = 0
        self._load_file(force=True)
        self._load_state()

    def _read_file(self):
        try:
            with open(self.path, "rb") as f:
                b = f.read()
            mt = os.stat(self.path).st_mtime_ns
        except OSError:
            return [], None
        text = None
        for enc in ("utf-8-sig", "gb18030", "utf-16"):
            try:
                text = b.decode(enc)
                break
            except Exception:
                continue
        if text is None:
            text = b.decode("utf-8", "ignore")
        pws = []
        pat_full = r"(\d{%d})" % PASSWORD_LENGTH
        pat_inline = r"(?<!\d)(\d{%d})(?!\d)" % PASSWORD_LENGTH
        for line in text.splitlines():
            s = line.strip()
            if not s:
                continue
            m = re.fullmatch(pat_full, s) or re.search(pat_inline, s)
            if m:
                pws.append(m.group(1))
        return pws, mt

    def _load_file(self, force=False):
        pws, mt = self._read_file()
        if force or mt != self._mtime or pws != self.passwords:
            self._mtime = mt
            self.passwords = pws

    @staticmethod
    def _midnight_ms(d):
        return int(time.mktime(datetime(d.year, d.month, d.day, 0, 0, 0).timetuple()) * 1000)

    def _load_state(self):
        today = date.today()
        loaded = False
        try:
            with open(PASSWORD_STATE_FILE, encoding="utf-8") as f:
                raw = json.load(f)
            self.index = int(raw.get("index", 0))
            self.locked = bool(raw.get("locked", False))
            day_s = raw.get("day")
            if not day_s:
                # 兼容旧版状态（仅 activated_at_ms）：按其本地日期迁移为自然日
                at = int(raw.get("activated_at_ms", 0) or 0)
                day_s = date.fromtimestamp(at / 1000.0).isoformat() if at > 0 else today.isoformat()
            try:
                self.day = date.fromisoformat(str(day_s)).isoformat()
            except Exception:
                self.day = today.isoformat()
            self.activated_at_ms = self._midnight_ms(date.fromisoformat(self.day))
            loaded = True
        except Exception:
            loaded = False
        if not loaded:
            self.day = today.isoformat()
            self.activated_at_ms = self._midnight_ms(today)
            if self.passwords:
                self.index, self.locked = 0, False
            else:
                self.index, self.locked = -1, True
            self.epoch = 1
            self._save()
        else:
            self._normalize()
            self._tick(today)

    def _normalize(self):
        if not self.passwords:
            self.index, self.locked = -1, True
        elif self.index < -1:
            self.index, self.locked = -1, True
        elif self.index >= len(self.passwords):
            self.index = len(self.passwords) - 1
            self.locked = True

    def _tick(self, today=None):
        if today is None:
            today = date.today()
        changed = False
        try:
            cur_day = date.fromisoformat(self.day)
        except Exception:
            cur_day = today
        if not self.passwords:
            if self.index != -1 or not self.locked:
                self.index, self.locked = -1, True
                changed = True
        else:
            if self.index < -1:
                self.index, self.locked = -1, True
                changed = True
            if self.index >= len(self.passwords):
                self.index = len(self.passwords) - 1
                self.locked = True
                changed = True
            if self.index == -1:
                self.index, self.locked = 0, False
                self.day = today.isoformat()
                changed = True
            elif self.locked:
                # 列表曾用尽：如果之后在末尾追加了新密码，立即启用下一条并只对今天有效（今晚 0 点再切下一条）
                if self.index + 1 < len(self.passwords):
                    self.index += 1
                    self.locked = False
                    self.day = today.isoformat()
                    changed = True
            elif today > cur_day:
                # 跨过自然日（0 点）：按经过的天数顺序向后切换；不够则锁定
                delta = (today - cur_day).days
                steps = 0
                while steps < delta and not self.locked:
                    if self.index + 1 < len(self.passwords):
                        self.index += 1
                        steps += 1
                        changed = True
                    else:
                        self.locked = True
                        changed = True
                        break
                self.day = today.isoformat()
                changed = True
        if changed:
            self.activated_at_ms = self._midnight_ms(date.fromisoformat(self.day))
            self.epoch += 1
            self._save()
            log.info("password state changed (midnight rotation): day=%s index=%d locked=%s",
                     self.day, self.index, self.locked)

    def _save(self):
        try:
            tmp = PASSWORD_STATE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"index": self.index, "day": self.day,
                           "activated_at_ms": self.activated_at_ms,
                           "locked": self.locked, "updated_at": fmt_local(now_ms())},
                          f, ensure_ascii=False, indent=1)
            os.replace(tmp, PASSWORD_STATE_FILE)
        except Exception as e:
            log.warning("save password state failed: %s", e)

    def refresh(self):
        with self.lock:
            self._load_file()
            self._normalize()
            self._tick()

    def active_info(self):
        with self.lock:
            self._load_file()
            self._normalize()
            self._tick()
            unlocked = (not self.locked) and (0 <= self.index < len(self.passwords))
            valid_until = 0
            if unlocked:
                try:
                    d = date.fromisoformat(self.day)
                except Exception:
                    d = date.today()
                next_mid = datetime(d.year, d.month, d.day, 0, 0, 0) + timedelta(days=1)
                valid_until = int(time.mktime(next_mid.timetuple()) * 1000)
            now = now_ms()
            return {"locked": not unlocked, "index": self.index, "total": len(self.passwords),
                    "day": self.day, "valid_until_ms": valid_until,
                    "remaining_ms": max(0, valid_until - now), "epoch": self.epoch}

    def check(self, password):
        """返回 'ok' | 'wrong' | 'locked'"""
        if not isinstance(password, str):
            return "wrong"
        with self.lock:
            self._load_file()
            self._normalize()
            self._tick()
            if self.locked or not (0 <= self.index < len(self.passwords)):
                return "locked"
            return "ok" if hmac.compare_digest(password, self.passwords[self.index]) else "wrong"


class LoginLimiter:
    def __init__(self):
        self.lock = threading.Lock()
        self.rec = {}

    def check(self, ip):
        now = now_ms()
        with self.lock:
            r = self.rec.get(ip)
            if r and r.get("blocked_until", 0) > now:
                return True, (r["blocked_until"] - now) / 1000.0
            if r and now - r.get("first_ms", 0) > LOGIN_WINDOW_MS:
                self.rec.pop(ip, None)
            return False, 0.0

    def fail(self, ip):
        now = now_ms()
        with self.lock:
            r = self.rec.setdefault(ip, {"count": 0, "first_ms": now, "blocked_until": 0})
            if now - r["first_ms"] > LOGIN_WINDOW_MS:
                r["count"], r["first_ms"], r["blocked_until"] = 0, now, 0
            r["count"] += 1
            if r["count"] >= LOGIN_MAX_FAILS:
                r["blocked_until"] = now + LOGIN_BLOCK_MS
                r["count"], r["first_ms"] = 0, now

    def success(self, ip):
        with self.lock:
            self.rec.pop(ip, None)


class SessionStore:
    def __init__(self):
        self.lock = threading.Lock()
        self.sessions = {}

    def create(self, pw):
        info = pw.active_info()
        if info["locked"]:
            return None, 0
        sid = secrets.token_urlsafe(24)
        exp = now_ms() + min(SESSION_TTL_MS, info["remaining_ms"])
        with self.lock:
            if len(self.sessions) > 500:
                t = now_ms()
                self.sessions = {k: v for k, v in self.sessions.items() if v["exp"] > t}
            self.sessions[sid] = {"exp": exp, "epoch": info["epoch"]}
        return sid, exp

    def valid(self, sid, pw):
        if not sid:
            return False
        info = pw.active_info()
        with self.lock:
            s = self.sessions.get(sid)
            if not s:
                return False
            if now_ms() >= s["exp"] or s["epoch"] != info["epoch"] or info["locked"]:
                self.sessions.pop(sid, None)
                return False
            return True


# --------------------------------------------------------------------------------------
# 数值变动事件记录（CounterTracker：OCR 读数的稳定观测 → 下降即记录）
# --------------------------------------------------------------------------------------
class CounterTracker:
    def __init__(self):
        self.stable = None
        self.cand = None
        self.cand_count = 0
        self.last_ocr_score = 0.0
        self.records = []
        self.count = 0
        self.total = 0
        self._load_history()

    def _load_history(self):
        """服务重启后从事件 JSONL 恢复历史计数与最近记录。"""
        try:
            with open(EVENTS_JSONL, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        evt = json.loads(line)
                    except Exception:
                        continue
                    if evt.get("event") not in ("withdraw", "change"):
                        continue
                    self.records.append(evt)
                    self.count = max(self.count, int(evt.get("id", 0)))
                    self.total += int(evt.get("amount", 0))
            self.records = self.records[-1000:]
        except OSError:
            pass

    def _append_jsonl(self, evt):
        try:
            with open(EVENTS_JSONL, "a", encoding="utf-8") as f:
                f.write(json.dumps(evt, ensure_ascii=False) + "\n")
        except Exception as e:
            log.warning("write events jsonl failed: %s", e)

    def _append_csv(self, evt):
        try:
            new = not os.path.exists(EVENTS_CSV)
            with open(EVENTS_CSV, "a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
                if new:
                    f.write("序号,事件时间,变动数量,变动前数值,变动后数值,关联码序号,换码时间,记录时间,数值复核\n")
                row = [evt["id"], evt["time"], evt["amount"], evt["balance_before"], evt["balance_after"],
                       evt["qr_version"], evt["qr_refresh_time"], evt["detected_at"],
                       "已复核" if evt.get("verified") is True else "两次读数一致"]
                f.write(",".join('"%s"' % str(x).replace('"', '""') for x in row) + "\n")
        except Exception as e:
            log.warning("write events csv failed: %s", e)

    def observe(self, value, detected_ms, qr_version, qr_last_change_ms, score=0.0, verify_fn=None):
        if value is None:
            return
        self.last_ocr_score = score
        if value == self.cand:
            self.cand_count += 1
        else:
            self.cand, self.cand_count = value, 1
        if self.cand_count < 2:      # 需要连续两次读数一致才确认，防 OCR 抖动
            return
        if value == self.stable:
            return
        if self.stable is None:
            self.stable = value
            log.info("counter baseline: %d", value)
            return
        verified = None
        if verify_fn is not None:
            try:
                verified = verify_fn(value)   # True=复核一致 / False=复核不一致 / None=无法复核
            except Exception:
                verified = None
            if verified is False:
                # 独立复核给出不同余额：暂不入账，继续观察后续帧
                self.cand_count = 1
                log.info("counter change to %s not committed: independent OCR disagreed", value)
                return
        prev = self.stable
        self.stable = value
        if value < prev:
            delta = prev - value
            # Record the full observed decrease: the event amount is prev - value (>= 1).
            if delta >= 1:
                # If the code changed moments ago, use that change time as the event time.
                if qr_last_change_ms and abs(detected_ms - qr_last_change_ms) <= 8000:
                    event_ms = qr_last_change_ms
                else:
                    event_ms = detected_ms
                evt = {"event": "change", "id": self.count + 1, "time": fmt_local(event_ms), "amount": int(delta),
                       "balance_before": int(prev), "balance_after": int(value),
                       "qr_version": int(qr_version), "qr_refresh_time": fmt_local(qr_last_change_ms),
                       "detected_at": fmt_local(detected_ms), "ts_ms": int(detected_ms),
                       "verified": (bool(verified) if verified is not None else None),
                       "ocr_score": round(float(score), 4)}
                self.count += 1
                self.total += int(delta)
                self.records.append(evt)
                self.records = self.records[-1000:]
                self._append_jsonl(evt)
                self._append_csv(evt)
                log.info("counter event recorded: #%d amount=%d before=%d after=%d time=%s qr_version=%d verified=%s",
                         evt["id"], evt["amount"], prev, value, evt["time"], qr_version, verified)
        else:
            log.info("counter increased %d -> %d (not recorded as a decrease event)", prev, value)


# --------------------------------------------------------------------------------------
# 二维码解码 / 载荷解析 / 图像处理
# --------------------------------------------------------------------------------------
PAYLOAD_RE = re.compile(r"^[\x21-\x7e]{8,512}$")


def parse_payload(payload, now_ms_):
    if not CODE_CFG.get("dynamic_suffix_auto", True):
        return payload, False
    tolerance = float(CODE_CFG.get("dynamic_tolerance_ms", 4000))
    for n in range(14, 9, -1):
        if len(payload) <= n + 7:
            continue
        suf = payload[-n:]
        if re.fullmatch(r"[0-9A-Fa-f]+", suf):
            try:
                ts = int(suf, 16) / 100.0
            except ValueError:
                continue
            if abs(now_ms_ - ts) <= tolerance:
                return payload[:-n], True
    return payload, False


def build_processed_png(arr, pts, expect_payload):
    try:
        h, w = arr.shape[:2]
        p = np.asarray(pts, dtype=np.float64).reshape(-1, 2)
        if p.shape[0] < 4:
            return None, "no_points"
        x0, y0 = float(p[:, 0].min()), float(p[:, 1].min())
        x1, y1 = float(p[:, 0].max()), float(p[:, 1].max())
        if not (0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h):
            return None, "points_out_of_range"
        if (x1 - x0) < 80 or (y1 - y0) < 80:
            return None, "too_small"
        m = int(CODE_CFG.get("crop_margin", 4))
        cx0, cy0 = max(0, int(math.floor(x0)) - m), max(0, int(math.floor(y0)) - m)
        cx1, cy1 = min(w, int(math.ceil(x1)) + m), min(h, int(math.ceil(y1)) + m)
        crop = arr[cy0:cy1, cx0:cx1]
        ch, cw = crop.shape[:2]
        side = max(ch, cw)
        pad = int(CODE_CFG.get("crop_pad", 40))
        canvas = np.full((side + 2 * pad, side + 2 * pad, 3), 255, dtype=np.uint8)
        ox, oy = pad + (side - cw) // 2, pad + (side - ch) // 2
        canvas[oy:oy + ch, ox:ox + cw] = crop
        big = cv2.resize(canvas, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
        gray = cv2.cvtColor(big, cv2.COLOR_BGR2GRAY)
        _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        final = cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR)
        det = cv2.QRCodeDetector()
        verified, last_txt = False, ""
        for probe in (final, bw, cv2.resize(final, (360, 360), interpolation=cv2.INTER_AREA),
                      cv2.resize(final, (300, 300), interpolation=cv2.INTER_AREA)):
            txt, _, _ = det.detectAndDecode(probe)
            last_txt = txt or last_txt
            if txt == expect_payload:
                verified = True
                break
        # 注意：这里仅做尽力自检，检测器偶尔会对有效图案误判（历史 render_failed 根因）。
        # 载荷已由窗口帧成功解码，裁剪图与小程序画面同源同图案，因此即使自检失败也照常输出，
        # 由调用方记录 warning，绝不因此拒绝新码更新。
        ok, enc = cv2.imencode(".png", final, [cv2.IMWRITE_PNG_COMPRESSION, 9])
        if not ok:
            return None, "imencode_failed"
        return enc.tobytes(), (None if verified else "self_check_unverified")
    except Exception as e:
        return None, "build_exception:%s" % e


def render_dynamic_png(code):
    import qrcode
    ts_hex = format(int(time.time() * 1000) * 100, "X")
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_L,
                       box_size=int(CODE_CFG.get("render_box_size", 12)), border=2)
    qr.add_data(code + ts_hex)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_qr_png(payload, box_size=None, border=None):
    """用标准 qrcode 库从已解码的载荷生成干净的黑白二维码 PNG。"""
    import qrcode
    box_size = int(box_size or CODE_CFG.get("render_box_size", 12))
    border = int(border if border is not None else CODE_CFG.get("render_border", 4))
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_L,
                       box_size=box_size, border=border)
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def verify_qr_png(png_bytes, expect_payload):
    """尽力自检（经典 + Aruco 检测器、多尺度）；仅用于日志提示，不再因检测器抖动拒绝有效二维码。"""
    try:
        im = cv2.imdecode(np.frombuffer(png_bytes, np.uint8), cv2.IMREAD_COLOR)
        if im is None:
            return False
        probes = [im]
        h, w = im.shape[:2]
        if h > 240 and w > 240:
            probes.append(cv2.resize(im, (int(w * 0.6), int(h * 0.6)), interpolation=cv2.INTER_AREA))
        for det in (cv2.QRCodeDetector(), cv2.QRCodeDetectorAruco()):
            for probe in probes:
                txt, _, _ = det.detectAndDecode(probe)
                if txt == expect_payload:
                    return True
    except Exception:
        pass
    return False


def atomic_write(path, data):
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return True
        except PermissionError:
            time.sleep(0.02 * (attempt + 1))
    try:
        os.remove(tmp)
    except OSError:
        pass
    return False


# --------------------------------------------------------------------------------------
# 核心管理器
# --------------------------------------------------------------------------------------
class QrManager:
    def __init__(self):
        self.lock = threading.RLock()
        self.det = cv2.QRCodeDetector()
        self.hwnd = None
        self.win_title = ""
        self._last_title_check = 0.0
        self._last_attempt = 0.0
        self._last_restore_log = 0.0
        self._last_stale_raise = 0.0
        self._last_decode_recover = 0.0
        self._decode_recover_attempts = 0
        self._initial_raise_done = False
        self.restores_total = 0
        self.stale_raises_total = 0
        self.balance_refresh_clicks = 0
        self._need_second_refresh = False
        self._second_refresh_at = 0.0
        self._roi = None
        self._last_api_request = 0.0
        self._fast_until = 0.0
        self._ocr_boost_until = 0.0

        self.version = 0
        self.identity = None
        self.payload = None
        self.code = None
        self.dynamic = False
        self.first_seen_ms = 0
        self.last_change_ms = 0
        self.last_success_ms = 0
        self.last_error = ""
        self.error_code = "starting"
        self.failures = 0
        self.captures_total = 0
        self.changes_total = 0
        self._last_raw_save = 0.0
        self.change_intervals = []
        self.expire_ms = DEFAULT_EXPIRE_MS
        self._png_bytes = None

        # OCR / optional counter reading
        self.ocr = None
        self.ocr_error = ""
        if CNT_CFG.get("enabled", True) and SOURCE_MODE == "window":
            try:
                from rapidocr_onnxruntime import RapidOCR
                # Follow the upstream project's single-thread choice to keep CPU usage low.
                self.ocr = RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1)
                log.info("RapidOCR ready")
            except Exception as e:
                self.ocr_error = str(e)
                log.warning("RapidOCR init failed (%s); counter tracking disabled", e)
        self.tracker = CounterTracker()
        self._last_ocr_ms = 0.0

    def _mask(self, s):
        return hashlib.sha256(s.encode("utf-8")).hexdigest()[:8] if s else "-"

    def _history(self, line):
        try:
            with open(HISTORY_LOG, "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), line))
        except Exception:
            pass

    def _resolve_window(self, force=False):
        now = time.time()
        if self.hwnd and not force and (now - self._last_title_check) < TITLE_REFRESH_EVERY:
            try:
                if user32.IsWindow(self.hwnd) and user32.IsWindowVisible(self.hwnd):
                    return self.hwnd
            except Exception:
                pass
        win = find_target_window()
        self._last_title_check = now
        if not win:
            if self.hwnd:
                log.warning("target window lost")
            self.hwnd, self.win_title = None, ""
            return None
        hwnd, title = win
        if hwnd != self.hwnd:
            log.info("target window: hwnd=%s title=%r", hwnd, title)
        self.hwnd, self.win_title = hwnd, title
        return hwnd

    def _restore_if_minimized(self, hwnd):
        """小程序被最小化到任务栏时，用 SW_SHOWNOACTIVATE 恢复（不抢焦点），返回是否刚恢复。"""
        if not ACT_CFG.get("restore_minimized", True):
            return False
        try:
            if not user32.IsIconic(hwnd):
                return False
        except Exception:
            return False
        now = time.time()
        if now - self._last_restore_log > 5:
            log.info("target window is minimized -> auto restoring (SW_SHOWNOACTIVATE)")
            self._last_restore_log = now
        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        time.sleep(0.28)
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
            time.sleep(0.28)
        if user32.IsIconic(hwnd):
            return False
        self.restores_total += 1
        self._raise_window(hwnd)
        return True

    @staticmethod
    def _raise_window(hwnd):
        """非激活地把窗口抬到最前（先 TOPMOST 再 NOTOPMOST），使其可见、Chromium 计时器/渲染恢复。不抢焦点。"""
        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW
        try:
            user32.SetWindowPos(hwnd, ctypes.c_void_p(HWND_TOPMOST), 0, 0, 0, 0, flags)
            user32.SetWindowPos(hwnd, ctypes.c_void_p(HWND_NOTOPMOST), 0, 0, 0, 0, flags)
            return True
        except Exception:
            return False

    def _click_client(self, hwnd, cx, cy):
        cr = wt.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(cr)):
            return False
        if not (0 <= cx < cr.right and 0 <= cy < cr.bottom):
            log.warning("click out of client area: (%d,%d) client %dx%d", cx, cy, cr.right, cr.bottom)
            return False
        lp = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
        user32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, lp)
        time.sleep(0.05)
        user32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lp)
        time.sleep(0.07)
        user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lp)
        return True

    def _click_home_tab(self, hwnd):
        tab = ACT_CFG["tab_refresh"]
        cr = wt.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(cr))
        cx, cy = int(round(tab["home_tab"][0] * cr.right)), int(round(tab["home_tab"][1] * cr.bottom))
        ok = self._click_client(hwnd, cx, cy)
        if ok:
            log.info("tab click: home at client (%d,%d)", cx, cy)
        return ok

    def _click_qr_tab(self, hwnd):
        tab = ACT_CFG["tab_refresh"]
        cr = wt.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(cr))
        cx, cy = int(round(tab["target_tab"][0] * cr.right)), int(round(tab["target_tab"][1] * cr.bottom))
        ok = self._click_client(hwnd, cx, cy)
        if ok:
            log.info("tab click: target at client (%d,%d)", cx, cy)
        return ok

    def _tab_refresh(self, hwnd):
        """In-page tab round-trip (home tab -> target tab) to trigger the app's onShow reload.
        This avoids minimizing the window, which was observed to freeze mini-program timers."""
        ok1 = self._click_home_tab(hwnd)
        time.sleep(float(ACT_CFG["tab_refresh"].get("wait_s", 0.90)))
        ok2 = self._click_qr_tab(hwnd)
        return ok1 and ok2

    def _refresh_balance_click(self, hwnd, pts):
        """Click the in-page value refresh control via PostMessage so OCR can read a fresh number.
        The control is located relative to the QR bounding box (see actions.value_refresh)."""
        try:
            p = np.asarray(pts, dtype=np.float64).reshape(-1, 2)
            x0, y0 = float(p[:, 0].min()), float(p[:, 1].min())
            x1, y1 = float(p[:, 0].max()), float(p[:, 1].max())
            qw, qh = x1 - x0, y1 - y0
            wr = wt.RECT()
            cr = wt.RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(wr)):
                return False
            user32.GetClientRect(hwnd, ctypes.byref(cr))
            origin = wt.POINT(0, 0)
            user32.ClientToScreen(hwnd, ctypes.byref(origin))
            offx, offy = origin.x - wr.left, origin.y - wr.top
            rel = ACT_CFG["value_refresh"]["button_rel_qr"]
            ax = x0 + float(rel[0]) * qw
            ay = y0 + float(rel[1]) * qh
            cx, cy = int(round(ax - offx)), int(round(ay - offy))
            if not (0 <= cx < cr.right and 0 <= cy < cr.bottom):
                log.warning("balance refresh click out of client area: (%d,%d) client %dx%d", cx, cy, cr.right, cr.bottom)
                return False
            lp = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
            user32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, lp)
            time.sleep(0.04)
            user32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lp)
            time.sleep(0.06)
            user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lp)
            self.balance_refresh_clicks += 1
            self._ocr_boost_until = max(self._ocr_boost_until, time.time() + OCR_BOOST_SECONDS)
            self._fast_until = max(self._fast_until, time.time() + FAST_WINDOW_S)
            log.info("value refresh click sent at client (%d,%d)", cx, cy)
            return True
        except Exception as e:
            log.warning("balance refresh click failed: %s", e)
            return False

    def _update_roi(self, pts, w, h):
        try:
            p = np.asarray(pts, dtype=np.float64).reshape(-1, 2)
            x0, y0 = float(p[:, 0].min()), float(p[:, 1].min())
            x1, y1 = float(p[:, 0].max()), float(p[:, 1].max())
            m = 0.20 * max(x1 - x0, y1 - y0)
            self._roi = (max(0, int(x0 - m)), max(0, int(y0 - m)),
                         min(w, int(x1 + m) + 1), min(h, int(y1 + m) + 1))
        except Exception:
            self._roi = None

    def _decode(self, arr):
        """优先在上次二维码位置附近的 ROI 内检测（约 6ms，全窗口约 23ms）；失败回退全窗口。
        窗口尺寸/页面布局变化导致 ROI 失效时会自动回退并重新定位，不影响可靠性。"""
        h, w = arr.shape[:2]
        if self._roi is not None:
            rx0, ry0, rx1, ry1 = self._roi
            rx0, ry0 = max(0, min(rx0, w - 2)), max(0, min(ry0, h - 2))
            rx1, ry1 = max(rx0 + 2, min(rx1, w)), max(ry0 + 2, min(ry1, h))
            if (rx1 - rx0) >= 80 and (ry1 - ry0) >= 80:
                sub = arr[ry0:ry1, rx0:rx1]
                data, pts2, _ = self.det.detectAndDecode(sub)
                if data:
                    if pts2 is not None:
                        pts2 = pts2.reshape(-1, 2).astype(np.float64)
                        pts2[:, 0] += rx0
                        pts2[:, 1] += ry0
                        self._update_roi(pts2, w, h)
                    return data, pts2
        data, pts, _ = self.det.detectAndDecode(arr)
        if data:
            if pts is not None:
                self._update_roi(pts, w, h)
            return data, pts
        roi = arr[int(h * 0.12):int(h * 0.55), int(w * 0.16):int(w * 0.86)]
        if roi.size:
            roi2 = cv2.resize(roi, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
            data, pts2, _ = self.det.detectAndDecode(roi2)
            if data:
                if pts2 is not None:
                    pts2 = pts2.reshape(-1, 2).astype(np.float64) * 0.5
                    pts2[:, 0] += int(w * 0.16)
                    pts2[:, 1] += int(h * 0.12)
                    self._update_roi(pts2, w, h)
                return data, pts2
        return "", None

    def read_balance(self, arr, pts):
        """Read the configured counter value near the QR anchor, returning (int|None, score)."""
        if self.ocr is None or pts is None:
            return None, 0.0
        try:
            p = np.asarray(pts, dtype=np.float64).reshape(-1, 2)
            x0, y0 = float(p[:, 0].min()), float(p[:, 1].min())
            x1, y1 = float(p[:, 0].max()), float(p[:, 1].max())
            qw, qh = x1 - x0, y1 - y0
            if qw < 80 or qh < 80:
                return None, 0.0
            h, w = arr.shape[:2]
            reg = CNT_CFG["region"]
            ccx = x0 + float(reg["center_rel_qr"][0]) * qw
            ccy = y0 + float(reg["center_rel_qr"][1]) * qh
            hw_, hh_ = float(reg["half_width_rel_qr"]) * qw, float(reg["half_height_rel_qr"]) * qh
            sx0, sx1 = max(0, int(ccx - hw_)), min(w, int(ccx + hw_))
            sy0, sy1 = max(0, int(ccy - hh_)), min(h, int(ccy + hh_))
            if sx1 - sx0 < 10 or sy1 - sy0 < 10:
                return None, 0.0
            roi = arr[sy0:sy1, sx0:sx1].astype(np.int16)
            B, G, R = roi[:, :, 0], roi[:, :, 1], roi[:, :, 2]
            bf = CNT_CFG["blue_filter"]
            mask = ((B - R > float(bf["b_minus_r_gt"])) & (B > float(bf["b_gt"]))
                    & (B - G > float(bf["b_minus_g_gt"])))
            ys, xs = np.where(mask)
            if len(xs) < 8:
                return None, 0.0
            bx0, bx1, by0, by1 = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
            if (bx1 - bx0) < 3 or (by1 - by0) < 6:
                return None, 0.0
            m = int(CNT_CFG.get("margin_px", 4))
            crop = arr[max(0, sy0 + by0 - m):min(h, sy0 + by1 + 1 + m),
                       max(0, sx0 + bx0 - m):min(w, sx0 + bx1 + 1 + m)]
            if crop.size == 0:
                return None, 0.0
            sc = float(CNT_CFG.get("scale", 2))
            im = cv2.resize(crop, None, fx=sc, fy=sc, interpolation=cv2.INTER_CUBIC)
            res, _ = self.ocr(im, use_det=False, use_cls=False, use_rec=True)
            if not res:
                return None, 0.0
            txt = str(res[0][0]).replace(" ", "").strip()
            score = float(res[0][1])
            if re.fullmatch(r"\d{1,7}", txt) and score >= float(CNT_CFG.get("min_score", 0.80)):
                return int(txt), score
        except Exception as e:
            self.ocr_error = str(e)
        return None, 0.0

    def read_balance_wide(self, arr, pts):
        """Independent verification read over a wider region (full detect+recognize)."""
        if self.ocr is None or pts is None:
            return None, 0.0
        try:
            p = np.asarray(pts, dtype=np.float64).reshape(-1, 2)
            x0, y0 = float(p[:, 0].min()), float(p[:, 1].min())
            x1, y1 = float(p[:, 0].max()), float(p[:, 1].max())
            qw, qh = x1 - x0, y1 - y0
            if qw < 80 or qh < 80:
                return None, 0.0
            h, w = arr.shape[:2]
            wreg = CNT_CFG["wide_region"]
            sx0, sx1 = max(0, int(x0 + float(wreg["x0_rel_qr"]) * qw)), min(w, int(x0 + float(wreg["x1_rel_qr"]) * qw))
            sy0, sy1 = max(0, int(y0 + float(wreg["y0_rel_qr"]) * qh)), min(h, int(y0 + float(wreg["y1_rel_qr"]) * qh))
            roi = arr[sy0:sy1, sx0:sx1]
            if roi.size == 0:
                return None, 0.0
            res, _ = self.ocr(roi, use_det=True, use_cls=False, use_rec=True)
            best = (None, 0.0)
            for item in (res or []):
                try:
                    txt = str(item[1]).replace(" ", "").strip()
                    sc = float(item[2])
                except Exception:
                    continue
                if (re.fullmatch(r"\d{1,7}", txt) and sc >= float(CNT_CFG.get("min_score", 0.80))
                        and sc > best[1]):
                    best = (int(txt), sc)
            return best
        except Exception as e:
            self.ocr_error = str(e)
            return None, 0.0

    def _fail(self, code, detail=""):
        self.failures += 1
        if self.error_code != code or detail:
            log.info("capture issue: %s %s (failures=%d)", code, detail, self.failures)
        self.error_code = code
        self.last_error = detail or code

    def _grab_from_image_dir(self, now):
        """Pick the newest image matching capture.image_dir and decode its QR payload."""
        cfg = CAP_CFG["image_dir"]
        directory = cfg["directory"]
        pattern = cfg.get("pattern", "*.png")
        try:
            files = glob.glob(os.path.join(directory, pattern))
        except Exception:
            files = []
        if not files:
            self.win_title = "image_dir:" + directory
            self._fail("image_not_found", "no %s in %s" % (pattern, directory))
            return None, "", None
        newest = max(files, key=lambda x: os.path.getmtime(x))
        self.win_title = "image_dir:" + os.path.basename(newest)
        try:
            arr = cv2.imdecode(np.fromfile(newest, dtype=np.uint8), cv2.IMREAD_COLOR)
        except Exception as e:
            self._fail("capture_failed", "image read: %s" % e)
            return None, "", None
        if arr is None or arr.size == 0:
            self._fail("capture_failed", "unreadable image")
            return None, "", None
        try:
            data, pts = self._decode(arr)
        except Exception as e:
            self._fail("decode_failed", "exception:%s" % e)
            return None, "", None
        payload = (data or "").strip()
        if not payload or not PAYLOAD_RE.match(payload):
            self._fail("decode_failed", "no qr in image")
            return None, "", None
        return arr, payload, pts

    def _commit_frame(self, arr, payload, pts, now):
        """Shared bookkeeping for a decoded frame from any capture source.
        Returns True/False for changed, or None if rendering failed."""
        now_ms_ = int(now * 1000)
        code, dynamic = parse_payload(payload, now_ms_)
        if dynamic and len(code) < 8:
            code, dynamic = payload, False
        identity = ("D:" + code) if dynamic else ("S:" + payload)
        changed = (identity != self.identity)
        need_render = changed or self._png_bytes is None or not os.path.exists(CACHE_PNG)

        if need_render:
            # Prefer cropping the exact pattern shown on screen; fall back to a clean re-encode.
            png = None
            if pts is not None:
                png, note = build_processed_png(arr, pts, payload)
                if png is None:
                    log.warning("captured QR crop failed (%s); falling back to generated QR", note)
                elif note:
                    log.warning("captured QR self-check detector flake for %s; keeping captured-pattern PNG",
                                self._mask(payload))
            if png is None:
                try:
                    png = render_qr_png(payload)
                except Exception as e:
                    self._fail("render_failed", "standard fallback failed: %s" % e)
                    return None
            if not atomic_write(CACHE_PNG, png):
                self._fail("cache_write_failed")
                return None
            self._png_bytes = png

        if changed or (now - self._last_raw_save) > 30:
            self._last_raw_save = now
            try:
                ok, enc = cv2.imencode(".jpg", arr, [cv2.IMWRITE_JPEG_QUALITY, 80])
                if ok:
                    atomic_write(RAW_PNG, enc.tobytes())
            except Exception:
                pass

        self.failures = 0
        self.last_error = ""
        self.error_code = ""
        self.last_success_ms = now_ms_
        if changed:
            prev_change = self.last_change_ms
            self.identity, self.payload, self.code, self.dynamic = identity, payload, code, dynamic
            self.version += 1
            self.changes_total += 1
            self.first_seen_ms = now_ms_
            self.last_change_ms = now_ms_
            self._fast_until = time.time() + OCR_BOOST_SECONDS
            self._ocr_boost_until = time.time() + OCR_BOOST_SECONDS
            self._decode_recover_attempts = 0
            interval = None
            if prev_change:
                interval = (now_ms_ - prev_change) / 1000.0
                if 25.0 <= interval <= 600.0:
                    self.change_intervals.append(interval)
                    self.change_intervals = self.change_intervals[-5:]
            self.expire_ms = DEFAULT_EXPIRE_MS
            log.info("QR updated: version=%d mode=%s code_id=%s len=%d interval=%s expire_est=%.0fs",
                     self.version, "dynamic" if dynamic else "static", self._mask(code), len(payload),
                     ("%.1fs" % interval) if interval else "-", self.expire_ms / 1000.0)
            self._history("NEW version=%d mode=%s code_id=%s len=%d interval=%s expire_est_ms=%d" % (
                self.version, "dynamic" if dynamic else "static", self._mask(code), len(payload),
                ("%.2f" % interval) if interval else "-", self.expire_ms))
        return changed

    def capture_once(self, force=False, ondemand=False):
        with self.lock:
            now = time.time()
            min_age = ONDEMAND_MAX_AGE if ondemand else 0.0
            if SOURCE_MODE == "image_dir":
                min_age = max(min_age, IMAGE_MIN_INTERVAL)
            if not force and (now - self._last_attempt) < min_age:
                return
            self._last_attempt = now
            self.captures_total += 1

            if SOURCE_MODE == "image_dir":
                arr, payload, pts = self._grab_from_image_dir(now)
                if arr is None:
                    return
                self._commit_frame(arr, payload, pts, now)
                return

            hwnd = self._resolve_window()
            if not hwnd:
                self._fail("window_not_found")
                return
            just_restored = self._restore_if_minimized(hwnd)
            if user32.IsIconic(hwnd):
                self._fail("window_minimized", "restore failed")
                return

            attempts = 2 if just_restored else 1
            arr = None
            payload = ""
            pts = None
            for attempt in range(attempts):
                try:
                    arr = grab_window(hwnd)
                except Exception as e:
                    self._fail("capture_failed", str(e))
                    arr = None
                if arr is not None and arr.size and float(arr.mean()) >= 2.0:
                    try:
                        data, pts2 = self._decode(arr)
                    except Exception as e:
                        self._fail("decode_failed", "exception:%s" % e)
                        data, pts2 = "", None
                    payload = (data or "").strip()
                    if payload and PAYLOAD_RE.match(payload):
                        pts = pts2
                        break
                if attempt + 1 < attempts:
                    time.sleep(0.30)
            if arr is None or arr.size == 0 or float(arr.mean()) < 2.0:
                self._fail("capture_failed", "empty/black frame")
                return
            if not payload or not PAYLOAD_RE.match(payload):
                rec = ACT_CFG["decode_recovery"]
                tab_cfg = ACT_CFG["tab_refresh"]
                fail_n = self.failures + 1
                now2 = time.time()
                if (rec.get("enabled", True) and fail_n >= int(rec.get("after_failures", 3))
                        and (now2 - self._last_decode_recover) >= float(rec.get("interval_s", 8.0))):
                    self._last_decode_recover = now2
                    self._decode_recover_attempts += 1
                    self._raise_window(hwnd)
                    if self._decode_recover_attempts % 2 == 1:
                        log.info("decode failed %d times; recovery: raise window + click target tab", fail_n)
                        if tab_cfg.get("enabled", True):
                            self._click_qr_tab(hwnd)
                    else:
                        log.info("decode failed %d times; recovery: home -> target tab round-trip", fail_n)
                        if tab_cfg.get("enabled", True):
                            self._tab_refresh(hwnd)
                    time.sleep(0.25)
                self._fail("decode_failed", "no qr in frame")
                return

            changed = self._commit_frame(arr, payload, pts, now)
            if changed is None:
                return

            # --- window-only UI maintenance: keep the on-screen code fresh without minimizing ---
            tab_cfg = ACT_CFG["tab_refresh"]
            if tab_cfg.get("enabled", True):
                if not self._initial_raise_done:
                    self._initial_raise_done = True
                    log.info("initial tab refresh (home -> target) to force a freshly loaded code")
                    self._tab_refresh(hwnd)
                    time.sleep(0.70)
                elif (not changed and self.last_change_ms
                      and (int(now * 1000) - self.last_change_ms) > max(
                          float(tab_cfg.get("trigger_stale_s", 150.0)) * 1000.0, self.expire_ms * 1.35)
                      and (now - self._last_stale_raise) > float(tab_cfg.get("retry_after_s", 20.0))):
                    self._last_stale_raise = now
                    self.stale_raises_total += 1
                    log.info("QR unchanged for %.0fs (> expected); tab round-trip to force refresh",
                             (now * 1000 - self.last_change_ms) / 1000.0)
                    self._tab_refresh(hwnd)
                    time.sleep(0.60)

            vr = ACT_CFG["value_refresh"]
            if vr.get("enabled", True):
                if changed:
                    time.sleep(0.35)
                    self._refresh_balance_click(hwnd, pts)
                    self._need_second_refresh = True
                    self._second_refresh_at = time.time() + float(vr.get("second_click_s", 2.2))
                elif self._need_second_refresh and now >= self._second_refresh_at:
                    self._need_second_refresh = False
                    self._refresh_balance_click(hwnd, pts)

            now = time.time()
            ocr_due = (now < self._ocr_boost_until) or ((now - self._last_ocr_ms) >= OCR_PERIODIC_INTERVAL)
            if (CNT_CFG.get("enabled", True) and self.ocr is not None and ocr_due
                    and now - self._last_ocr_ms >= OCR_MIN_INTERVAL):
                self._last_ocr_ms = now
                bal, score = self.read_balance(arr, pts)
                if bal is not None:
                    def _verify(v):
                        v2, _s2 = self.read_balance_wide(arr, pts)
                        if v2 is None:
                            return None
                        return v2 == v
                    self.tracker.observe(bal, int(now * 1000), self.version, self.last_change_ms, score, verify_fn=_verify)

    def ensure_fresh(self):
        with self.lock:
            now = time.time()
            self._last_api_request = now      # 标记有网页在访问 → 后台恢复 0.7s 快速抓帧
            if (now - self._last_attempt) < ONDEMAND_MAX_AGE and self.version > 0:
                return
        self.capture_once(ondemand=True)

    def next_capture_delay(self):
        with self.lock:
            now = time.time()
            active = (now - self._last_api_request) <= VIEWER_ACTIVE_WINDOW or now < self._fast_until
        return ACTIVE_CAPTURE_INTERVAL if active else IDLE_CAPTURE_INTERVAL

    def get_qr_png(self):
        self.ensure_fresh()
        with self.lock:
            if self.version == 0:
                return None
            if self.dynamic and self.code:
                try:
                    return render_dynamic_png(self.code)
                except Exception as e:
                    log.warning("dynamic render failed: %s", e)
            try:
                with open(CACHE_PNG, "rb") as f:
                    return f.read()
            except OSError:
                return self._png_bytes

    def status(self):
        with self.lock:
            now = now_ms()
            age = (now - self.last_success_ms) if self.last_success_ms else None
            hard_error = self.failures >= 2 and bool(self.error_code)
            ok = (self.version > 0) and (age is not None and age <= OK_GRACE_MS) and not hard_error
            err = "" if ok else (self.error_code or "starting")
            remaining = max(0, self.first_seen_ms + self.expire_ms - now) if self.first_seen_ms else 0
            return {
                "ok": bool(ok), "error_code": err,
                "app_name": APP.get("name", ""), "store": APP.get("name", ""),
                "source": SOURCE_MODE,
                "window_title": self.win_title, "version": self.version,
                "mode": "dynamic" if self.dynamic else "static", "dynamic": bool(self.dynamic),
                "expire_ms": int(self.expire_ms), "remaining_ms": int(remaining),
                "first_seen_ms": int(self.first_seen_ms), "last_change_ms": int(self.last_change_ms),
                "change_time_text": time.strftime("%H:%M:%S", time.localtime(self.last_change_ms / 1000.0)) if self.last_change_ms else "",
                "server_now_ms": now, "last_decode_age_ms": int(age) if age is not None else None,
                "consecutive_failures": int(self.failures), "captures_total": int(self.captures_total),
                "changes_total": int(self.changes_total), "code_id": self._mask(self.code),
                "balance": self.tracker.stable,
                "withdrawals_count": self.tracker.count, "withdrawals_total": self.tracker.total,
                "events_count": self.tracker.count, "events_total": self.tracker.total,
                "restores_total": int(self.restores_total), "ocr_enabled": self.ocr is not None,
                "counter_enabled": bool(CNT_CFG.get("enabled", True) and self.ocr is not None),
                "stale_raises_total": int(self.stale_raises_total),
                "balance_refresh_clicks": int(self.balance_refresh_clicks),
                "last_withdrawal": (dict(self.tracker.records[-1]) if self.tracker.records else None),
                "last_event": (dict(self.tracker.records[-1]) if self.tracker.records else None),
                "quota_total": QUOTA_TOTAL,
                "quota_used": self.tracker.total,
                "quota_remaining": max(0, QUOTA_TOTAL - self.tracker.total),
            }

    def withdrawals_snapshot(self):
        with self.lock:
            recs = sorted(self.tracker.records, key=lambda e: int(e.get("id", 0)), reverse=True)[:1000]
            return {"ok": True, "count": self.tracker.count, "total": self.tracker.total,
                    "quota_total": QUOTA_TOTAL, "quota_used": self.tracker.total,
                    "quota_remaining": max(0, QUOTA_TOTAL - self.tracker.total),
                    "records": recs, "events": recs}


# --------------------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------------------
def load_token():
    env = os.environ.get("SCREENPASS_TOKEN")
    if env:
        return env
    fixed = str(SRV_CFG.get("path_token") or "auto")
    if fixed != "auto" and len(fixed) >= 8:
        return fixed
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            t = f.read().strip()
            if len(t) >= 8:
                return t
    except OSError:
        pass
    t = secrets.token_urlsafe(9)
    with open(TOKEN_FILE, "w", encoding="utf-8") as f:
        f.write(t)
    return t


def render_page():
    """Render the HTML template with configured app strings and a small JS config object."""
    with open(PAGE_FILE, "r", encoding="utf-8") as f:
        tpl = f.read()
    a = APP
    js_cfg = {
        "unit": a.get("unit", ""),
        "eventLabel": a.get("event_label", ""),
        "eventEmpty": a.get("event_empty", ""),
        "eventConfirmed": a.get("event_confirmed", ""),
        "historyTitle": a.get("history_title", ""),
        "historyEmpty": a.get("history_empty", ""),
        "quotaTotal": int(a.get("quota_total") or 0),
        "showEvents": bool(a.get("show_events", True)) and bool(CNT_CFG.get("enabled", True)),
        "showQuota": int(a.get("quota_total") or 0) > 0,
        "passwordLength": PASSWORD_LENGTH,
        "pollMs": 1000,
    }
    notices = a.get("notices") or []
    values = {
        "PAGE_TITLE": _esc(a.get("page_title", "")),
        "BRAND_INITIAL": _esc(a.get("brand_initial", "")),
        "APP_NAME": _esc(a.get("name", "")),
        "SUBTITLE": _esc(a.get("subtitle", "")),
        "FOOTER": _esc(a.get("footer", "")),
        "QR_TITLE": _esc(a.get("qr_title", "")),
        "QR_HINT": _esc(a.get("qr_hint", "")),
        "GATE_TITLE": _esc(a.get("gate_title", "")),
        "GATE_HINT": _esc(a.get("gate_hint", "")),
        "GATE_BUTTON": _esc(a.get("gate_button", "")),
        "GATE_FOOT": _esc(a.get("gate_foot", "")),
        "NOTICES_HTML": "<br>".join(_esc(n) for n in notices),
        "APP_JSON": json.dumps(js_cfg, ensure_ascii=False).replace("</", "<\\/"),
    }
    for k, v in values.items():
        tpl = tpl.replace("{{%s}}" % k, v)
    return tpl


def _esc(v):
    return html.escape(str(v), quote=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "screenpass/1.0"
    manager = None
    token = None
    pw = None
    limiter = None
    sessions = None

    def log_message(self, fmt, *args):
        log.debug("%s - %s", self.address_string(), fmt % args)

    def _send(self, code, body, ctype, extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code, obj, extra=None):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8", extra)

    def _unauthorized(self):
        self._json(401, {"ok": False, "error": "unauthorized"})

    def _not_found(self):
        self._send(404, "Not Found", "text/plain; charset=utf-8")

    def _bearer(self):
        h = self.headers.get("Authorization", "")
        if h.startswith("Bearer "):
            return h[7:].strip()
        return ""

    def _client_ip(self):
        ip = self.headers.get("CF-Connecting-IP") or ""
        if not ip:
            xff = self.headers.get("X-Forwarded-For", "")
            ip = xff.split(",")[0].strip() if xff else ""
        return ip or self.client_address[0]

    def do_GET(self):  # noqa: N802
        try:
            path = urlparse(self.path).path
            token = self.token
            prefix = "/q/%s" % token
            if path == "/healthz":
                st = self.manager.status()
                return self._json(200, {"ok": True, "service": "screenpass", "synced": st["ok"], "gate": "password"})
            if path in (prefix, prefix + "/"):
                try:
                    page = render_page()
                except Exception:
                    return self._send(500, "page missing", "text/plain; charset=utf-8")
                return self._send(200, page, "text/html; charset=utf-8", {
                    "Content-Security-Policy": "default-src 'self'; img-src 'self' blob: data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
                    "X-Frame-Options": "DENY",
                })
            if path in (prefix + "/api/status", prefix + "/api/qr.png",
                        prefix + "/api/withdrawals", prefix + "/api/events"):
                if not self.sessions.valid(self._bearer(), self.pw):
                    return self._unauthorized()
                if path == prefix + "/api/status":
                    self.manager.ensure_fresh()
                    return self._json(200, self.manager.status())
                if path in (prefix + "/api/withdrawals", prefix + "/api/events"):
                    return self._json(200, self.manager.withdrawals_snapshot())
                png = self.manager.get_qr_png()
                if not png:
                    st = self.manager.status()
                    return self._json(503, {"ok": False, "error_code": st["error_code"]})
                return self._send(200, png, "image/png")
            return self._not_found()
        except Exception as e:
            log.exception("request error: %s", e)
            try:
                self._send(500, "internal error", "text/plain; charset=utf-8")
            except Exception:
                pass

    def do_POST(self):  # noqa: N802
        try:
            path = urlparse(self.path).path
            prefix = "/q/%s" % self.token
            if path != prefix + "/api/login":
                return self._not_found()
            ip = self._client_ip()
            blocked, wait = self.limiter.check(ip)
            if blocked:
                return self._json(429, {"ok": False, "error": "too_many", "retry_after": int(wait) + 1},
                                  {"Retry-After": str(int(wait) + 1)})
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                length = 0
            if length <= 0 or length > 4096:
                return self._json(400, {"ok": False, "error": "bad_request"})
            body = self.rfile.read(length)
            password = ""
            try:
                data = json.loads(body.decode("utf-8"))
                password = str(data.get("password", "")).strip()
            except Exception:
                try:
                    from urllib.parse import parse_qs
                    q = parse_qs(body.decode("utf-8", "ignore"))
                    password = (q.get("password") or [""])[0].strip()
                except Exception:
                    password = ""
            result = self.pw.check(password)
            if result == "locked":
                return self._json(423, {"ok": False, "error": "expired"})
            if result != "ok":
                self.limiter.fail(ip)
                time.sleep(LOGIN_ERROR_DELAY)
                return self._json(401, {"ok": False, "error": "wrong"})
            self.limiter.success(ip)
            sid, exp = self.sessions.create(self.pw)
            if not sid:
                return self._json(423, {"ok": False, "error": "expired"})
            log.info("login ok from %s", ip)
            return self._json(200, {"ok": True, "sid": sid, "expires_in_ms": max(0, exp - now_ms())})
        except Exception as e:
            log.exception("post error: %s", e)
            try:
                self._send(500, "internal error", "text/plain; charset=utf-8")
            except Exception:
                pass

    def do_HEAD(self):  # noqa: N802
        if urlparse(self.path).path == "/healthz":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._not_found()


def watcher_loop(mgr, stop_event):
    log.info("watcher thread started")
    while not stop_event.is_set():
        t0 = time.time()
        try:
            mgr.capture_once()
        except Exception as e:
            log.exception("watcher error: %s", e)
        # 有网页访问/刚换码/刚点击刷新：0.7s；无人访问的稳定期：2.2s（降低后台开销）
        stop_event.wait(max(0.05, mgr.next_capture_delay() - (time.time() - t0)))
    log.info("watcher thread stopped")


class ReuseThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False   # Windows 下保证独占绑定


def main():
    token = load_token()
    pw = PasswordManager(CKA_PATH)
    info = pw.active_info()
    log.info("password file=%s count=%d active_index=%d locked=%s valid_until=%s",
             CKA_PATH, info["total"], info["index"] + 1, info["locked"], fmt_local(info["valid_until_ms"]))
    mgr = QrManager()
    Handler.manager = mgr
    Handler.token = token
    Handler.pw = pw
    Handler.limiter = LoginLimiter()
    Handler.sessions = SessionStore()
    try:
        with open(SERVER_PID_FILE, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass
    stop_event = threading.Event()
    threading.Thread(target=watcher_loop, args=(mgr, stop_event), name="capture-watcher", daemon=True).start()
    httpd = ReuseThreadingHTTPServer((BIND_HOST, PORT), Handler)
    log.info("listening on http://%s:%d  entry=/q/%s/", BIND_HOST, PORT, token)
    try:
        httpd.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        httpd.server_close()
        try:
            if open(SERVER_PID_FILE, encoding="utf-8").read().strip() == str(os.getpid()):
                os.remove(SERVER_PID_FILE)
        except OSError:
            pass
        log.info("server stopped")


if __name__ == "__main__":
    main()
