#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fixed-subdomain public tunnel supervisor (localtunnel).

Publishes  https://<subdomain>.loca.lt/q/<token>/  and keeps it alive:

* The client is started with ``--subdomain <tunnel.subdomain>``. If the service
  hands back a random name (the old session is still reserved), the client is
  killed and retried after ``tunnel.release_wait_s``. Only the fixed hostname is
  ever written to ``<runtime>/state/public_url.json``.
* Every ``tunnel.health_interval_s`` seconds the public ``/healthz`` is checked.
  A dead client or ``health_fails_to_restart`` consecutive failures trigger a
  restart. The fixed hostname is released by the service after roughly a minute,
  so expect a short outage while re-acquiring the same name.
* Set ``tunnel.provider`` to ``"none"`` to skip the public tunnel entirely.

NOTE: localtunnel's free tier shows a one-time "Tunnel website ahead!" page to
real browsers (per client IP every 7 days). Enter the host IP shown on that page
and click Continue. Script/API requests are not affected.
"""
import argparse
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

from .config import load_config, PROJECT_ROOT


def _arg_config():
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--config", default=None)
    args, _ = ap.parse_known_args()
    return args.config


CONFIG = load_config(_arg_config())
TU_CFG = CONFIG["tunnel"]
SRV_CFG = CONFIG["server"]
APP = CONFIG["app"]
ROOT = PROJECT_ROOT
RUNTIME_DIR = CONFIG["runtime_dir"]
STATE = os.path.join(RUNTIME_DIR, "state")
LOG_DIR = os.path.join(RUNTIME_DIR, "logs")
os.makedirs(STATE, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)

TUNNEL_LOG = os.path.join(LOG_DIR, "tunnel.log")
PUBLIC_FILE = os.path.join(STATE, "public_url.json")
TUNNEL_PID_FILE = os.path.join(STATE, "tunnel.pid")
CHILD_PID_FILE = os.path.join(STATE, "tunnel_child.pid")

PROVIDER = str(TU_CFG.get("provider", "localtunnel")).lower()
SUBDOMAIN = str(TU_CFG.get("subdomain", "")).strip()
EXPECTED_BASE = "https://%s.loca.lt" % SUBDOMAIN
PORT = int(os.environ.get("SCREENPASS_PORT", str(SRV_CFG["port"])))
HEALTH_INTERVAL = float(TU_CFG.get("health_interval_s", 30))
HEALTH_FAILS_TO_RESTART = int(TU_CFG.get("health_fails_to_restart", 2))
RELEASE_WAIT = float(TU_CFG.get("release_wait_s", 15))
START_TIMEOUT = float(TU_CFG.get("start_timeout_s", 30))

NODE = os.environ.get("SCREENPASS_NODE") or shutil.which("node") or "node"
LT_RUNNER = os.environ.get("SCREENPASS_LT_RUNNER") or os.path.join(
    ROOT, "node_modules", "localtunnel", "bin", "lt.js"
)
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
LT_URL_RE = re.compile(r"https://[a-z0-9-]+\.loca\.lt")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def read_token():
    """Keep in sync with server.load_token (env -> fixed config -> runtime file)."""
    env = os.environ.get("SCREENPASS_TOKEN")
    if env:
        return env
    fixed = str(SRV_CFG.get("path_token") or "auto")
    if fixed != "auto" and len(fixed) >= 8:
        return fixed
    try:
        with open(os.path.join(STATE, "token.txt"), "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def logline(logf, msg):
    logf.write("[%s][supervisor] %s\n" % (time.strftime("%H:%M:%S"), msg))
    logf.flush()


def write_public(base):
    entry = base.rstrip("/") + "/q/%s/" % read_token()
    tmp = PUBLIC_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"base": base.rstrip("/"), "entry": entry,
                   "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PUBLIC_FILE)
    return entry


def health_ok(base):
    try:
        req = urllib.request.Request(base.rstrip("/") + "/healthz",
                                     headers={"User-Agent": "screenpass-relay-health"})
        with urllib.request.urlopen(req, timeout=8) as r:
            body = r.read(200)
            return r.status == 200 and b'"ok": true' in body
    except Exception:
        return False


def _reader(pipe, q):
    try:
        for line in pipe:
            q.put(line)
    except Exception:
        pass
    finally:
        q.put(None)


def _kill(p):
    try:
        if p and p.poll() is None:
            p.kill()
            p.wait(timeout=5)
    except Exception:
        pass


def remove_child_pid():
    try:
        os.remove(CHILD_PID_FILE)
    except OSError:
        pass


def run_lt(logf):
    """Start localtunnel and supervise it; publish only after the fixed host is healthy."""
    started = time.time()
    logline(logf, "starting localtunnel (fixed subdomain %s)" % SUBDOMAIN)
    if not os.path.exists(LT_RUNNER):
        logline(logf, "localtunnel runner not found: %s (run: npm install)" % LT_RUNNER)
        return False, 0.0
    cmd = [NODE, LT_RUNNER, "--port", str(PORT), "--subdomain", SUBDOMAIN]
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace", bufsize=1,
                             creationflags=CREATE_NO_WINDOW)
    except Exception as e:
        logline(logf, "spawn localtunnel failed: %s" % e)
        return False, 0.0
    try:
        with open(CHILD_PID_FILE, "w", encoding="utf-8") as f:
            f.write(str(p.pid))
    except OSError:
        pass
    q = queue.Queue()
    threading.Thread(target=_reader, args=(p.stdout, q), daemon=True).start()

    # 1) Wait for localtunnel to print its URL (up to START_TIMEOUT); it must be the fixed host.
    deadline = time.time() + START_TIMEOUT
    base = None
    while time.time() < deadline:
        if p.poll() is not None:
            while True:
                try:
                    line = q.get_nowait()
                except queue.Empty:
                    break
                if line is None:
                    break
                logf.write(ANSI_RE.sub("", line)); logf.flush()
            logline(logf, "localtunnel exited before URL (rc=%s)" % p.poll())
            _kill(p); remove_child_pid()
            return False, time.time() - started
        try:
            line = q.get(timeout=0.3)
        except queue.Empty:
            continue
        if line is None:
            continue
        clean = ANSI_RE.sub("", line)
        logf.write(clean); logf.flush()
        m = LT_URL_RE.search(clean)
        if m:
            base = m.group(0)
            break
    if not base:
        logline(logf, "no localtunnel URL within %.0fs; killing client" % START_TIMEOUT)
        _kill(p); remove_child_pid()
        return False, time.time() - started
    if base.rstrip("/") != EXPECTED_BASE:
        logline(logf, "got %s instead of fixed %s (old session not released yet); retry after wait" % (base, EXPECTED_BASE))
        _kill(p); remove_child_pid()
        return False, time.time() - started

    # 2) Fixed host acquired; publish only after public health checks pass.
    ok = False
    for _attempt in range(4):
        if health_ok(EXPECTED_BASE):
            ok = True
            break
        time.sleep(2)
    if not ok:
        logline(logf, "fixed URL %s not reachable after 4 checks; restarting client" % EXPECTED_BASE)
        _kill(p); remove_child_pid()
        return False, time.time() - started
    entry = write_public(EXPECTED_BASE)
    logline(logf, "PUBLIC ENTRY (fixed localtunnel): %s" % entry)

    # 3) Supervise.
    fails = 0
    last_health = time.time()
    while True:
        while True:
            try:
                line = q.get_nowait()
            except queue.Empty:
                break
            if line is None:
                break
            logf.write(ANSI_RE.sub("", line)); logf.flush()
        if p.poll() is not None:
            logline(logf, "localtunnel exited rc=%s after %.1fs" % (p.poll(), time.time() - started))
            break
        now = time.time()
        if now - last_health >= HEALTH_INTERVAL:
            last_health = now
            if health_ok(EXPECTED_BASE):
                fails = 0
                try:
                    cur = json.load(open(PUBLIC_FILE, encoding="utf-8")).get("base")
                    if cur != EXPECTED_BASE:
                        write_public(EXPECTED_BASE)
                except Exception:
                    write_public(EXPECTED_BASE)
            else:
                fails += 1
                logline(logf, "public health FAILED (%d/%d): %s" % (fails, HEALTH_FAILS_TO_RESTART, EXPECTED_BASE))
                if fails >= HEALTH_FAILS_TO_RESTART:
                    logline(logf, "fixed tunnel unhealthy -> restarting localtunnel client")
                    _kill(p)
                    break
        time.sleep(0.4)
    remove_child_pid()
    return True, time.time() - started


def main():
    if PROVIDER != "localtunnel":
        print("tunnel.provider=%s: public tunnel disabled." % PROVIDER)
        return 0
    if not SUBDOMAIN or SUBDOMAIN.startswith("your-"):
        print("tunnel.subdomain is still the placeholder; set a unique fixed subdomain in your profile.")
        return 2
    try:
        with open(TUNNEL_PID_FILE, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass
    with open(TUNNEL_LOG, "a", encoding="utf-8", errors="replace") as logf:
        logline(logf, "fixed-subdomain tunnel supervisor started (pid=%d, target=%s)" % (os.getpid(), EXPECTED_BASE))
        while True:
            ok, lasted = run_lt(logf)
            # Always wait out the reservation window before requesting the same name again.
            wait = RELEASE_WAIT if ok else max(RELEASE_WAIT, 15.0)
            logline(logf, "waiting %.0fs before next localtunnel attempt" % wait)
            time.sleep(wait)


if __name__ == "__main__":
    sys.exit(main())
