#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One-command workflow manager: start / stop / restart / status.

Starts the relay server (``screenpass.server``) and, when the profile enables a
public tunnel, the fixed-subdomain supervisor (``screenpass.tunnel``) as detached
background processes bound to the same profile file.

Usage:
    python -m screenpass.workflow --config config/<profile>.json start|stop|restart|status
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request

from .config import load_config, PROJECT_ROOT

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    import psutil
except Exception as e:  # pragma: no cover
    print("psutil is required to manage processes: %s" % e)
    sys.exit(2)

ROOT = PROJECT_ROOT
ROOT_NORM = os.path.normcase(os.path.abspath(ROOT))


def _arg_config():
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--config", default=None)
    a, _ = ap.parse_known_args()
    return a.config


CONFIG = load_config(_arg_config())
CONFIG_PATH = CONFIG["_config_path"]
CONFIG_PATH_NORM = os.path.normcase(os.path.abspath(CONFIG_PATH))
STATE = os.path.join(CONFIG["runtime_dir"], "state")
LOGS = os.path.join(CONFIG["runtime_dir"], "logs")
PUBLIC_FILE = os.path.join(STATE, "public_url.json")
TOKEN_FILE = os.path.join(STATE, "token.txt")
PROVIDER = str(CONFIG["tunnel"].get("provider", "localtunnel")).lower()
PORT = int(os.environ.get("SCREENPASS_PORT", str(CONFIG["server"]["port"])))
HOST = str(os.environ.get("SCREENPASS_HOST", CONFIG["server"]["host"]))
LOCAL_HOST = "127.0.0.1" if HOST in ("0.0.0.0", "::", "") else HOST
HEALTH_URL = "http://%s:%d/healthz" % (LOCAL_HOST, PORT)
LOCAL_BASE = "http://%s:%d" % (LOCAL_HOST, PORT)
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
DETACHED_PROCESS = 0x00000008 if os.name == "nt" else 0
CREATE_NEW_PROCESS_GROUP = 0x00000200 if os.name == "nt" else 0
PID_FILES = ("server.pid", "tunnel.pid", "tunnel_child.pid")


def pythonw_path():
    exe = os.path.abspath(sys.executable)
    if os.path.basename(exe).lower() == "python.exe":
        cand = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(cand):
            return cand
    return exe


def _cmd_matches_config(cmd, cwd):
    """True if this command line is screenpass.<module> for *this* config path."""
    joined = " ".join(cmd)
    if "--config" not in cmd:
        return False
    try:
        idx = cmd.index("--config")
        cfg_arg = cmd[idx + 1]
    except Exception:
        return False
    cfg_abs = cfg_arg if os.path.isabs(cfg_arg) else os.path.join(cwd or ROOT, cfg_arg)
    return os.path.normcase(os.path.abspath(cfg_abs)) == CONFIG_PATH_NORM


def find_procs():
    res = {"server": [], "tunnel": [], "children": [], "ssh": []}
    me = os.getpid()
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pid = p.info["pid"]
            if pid == me:
                continue
            name = (p.info["name"] or "").lower()
            if name not in ("python.exe", "pythonw.exe", "node.exe", "ssh.exe"):
                continue
            cmd = [(t or "") for t in (p.info["cmdline"] or []) if t]
            if not cmd:
                continue
            try:
                cwd = p.cwd()
            except Exception:
                cwd = ""
            if name in ("python.exe", "pythonw.exe"):
                joined = " ".join(cmd)
                if "screenpass.server" in joined and _cmd_matches_config(cmd, cwd):
                    res["server"].append(pid)
                elif "screenpass.tunnel" in joined and _cmd_matches_config(cmd, cwd):
                    res["tunnel"].append(pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    # Node tunnel clients are identified as descendants of our tunnel supervisors only.
    for tpid in res["tunnel"]:
        try:
            for c in psutil.Process(tpid).children(recursive=True):
                if (c.name() or "").lower() == "node.exe":
                    res["children"].append(c.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return res


def health():
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=1.5) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:
        return None


def public_url():
    try:
        with open(PUBLIC_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def read_token():
    env = os.environ.get("SCREENPASS_TOKEN")
    if env:
        return env
    fixed = str(CONFIG["server"].get("path_token") or "auto")
    if fixed != "auto" and len(fixed) >= 8:
        return fixed
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def spawn(module, log_name):
    os.makedirs(LOGS, exist_ok=True)
    out = open(os.path.join(LOGS, log_name), "ab")
    env = os.environ.copy()
    env["PYTHONPATH"] = ROOT + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    kwargs = dict(cwd=ROOT, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env, close_fds=True)
    if os.name == "nt":
        kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    try:
        p = subprocess.Popen([pythonw_path(), "-m", module, "--config", CONFIG_PATH], **kwargs)
        return p.pid
    finally:
        out.close()


def _local_entry():
    token = read_token()
    return "%s/q/%s/" % (LOCAL_BASE, token) if token else ""


def cmd_start():
    os.makedirs(STATE, exist_ok=True)
    os.makedirs(LOGS, exist_ok=True)
    procs = find_procs()
    print("=== Starting ScreenPass Relay workflow (%s) ===" % CONFIG.get("profile", ""))
    if procs["server"]:
        print("Server already running (PID %s), skipping start" % ",".join(map(str, procs["server"])))
    else:
        pid = spawn("screenpass.server", "server_stdout.log")
        print("Server started (PID %d)" % pid)

    t0 = time.time()
    h = None
    while time.time() - t0 < 30:
        h = health()
        if h:
            break
        time.sleep(0.5)
    if not h:
        print("! Local service not ready yet (%s). Check %s" % (HEALTH_URL, os.path.join(LOGS, "server.log")))

    tunnel_new = False
    t_tunnel = time.time()
    if PROVIDER != "localtunnel":
        print("Public tunnel disabled (tunnel.provider=%s)." % PROVIDER)
    elif procs["tunnel"]:
        print("Tunnel supervisor already running (PID %s), skipping start" % ",".join(map(str, procs["tunnel"])))
    else:
        pid = spawn("screenpass.tunnel", "tunnel_stdout.log")
        tunnel_new = True
        print("Tunnel supervisor started (PID %d)" % pid)

    if tunnel_new:
        wait_s = float(CONFIG["tunnel"].get("start_timeout_s", 30)) + 25
        t1 = time.time()
        while time.time() - t1 < wait_s:
            try:
                if os.path.getmtime(PUBLIC_FILE) >= t_tunnel - 2:
                    break
            except OSError:
                pass
            time.sleep(0.5)

    info = public_url()
    print("")
    print("Local health : %s" % (h or "no response"))
    local = _local_entry()
    if local:
        print("Local entry  : %s" % local)
    if tunnel_new and info and info.get("entry"):
        print("Public entry : %s" % info["entry"])
        print("(Fixed hostname; re-running start/stop does not change it. Source of truth: %s)" % PUBLIC_FILE)
    elif PROVIDER == "localtunnel":
        print("Public entry not published yet. Check %s (placeholder subdomain or tunnel still starting)."
              % os.path.join(LOGS, "tunnel.log"))
    print("Done. Stop the workflow with: python -m screenpass.workflow --config <profile> stop")
    return 0


def _terminate_pids(pids, label):
    killed, alive = [], []
    for pid in pids:
        try:
            p = psutil.Process(pid)
            p.terminate()
            alive.append(p)
            killed.append(pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    if alive:
        _, still = psutil.wait_procs(alive, timeout=3.0)
        for p in still:
            try:
                p.kill()
            except Exception:
                pass
        if still:
            psutil.wait_procs(still, timeout=2.0)
    if killed:
        print("Stopped %s: PID %s" % (label, ",".join(map(str, killed))))
    return killed


def _cleanup_pid_files():
    for n in PID_FILES:
        try:
            os.remove(os.path.join(STATE, n))
        except OSError:
            pass


def cmd_stop():
    print("=== Stopping ScreenPass Relay workflow ===")
    procs = find_procs()
    if not any(procs.values()):
        print("Workflow is not running.")
        _cleanup_pid_files()
        return 0
    child_pids = sorted(set(procs["children"]))
    _terminate_pids(procs["tunnel"], "tunnel supervisor")
    time.sleep(0.4)
    # Node children may have been reparented after the supervisor exited; use the captured PIDs.
    _terminate_pids(child_pids, "tunnel client")
    _terminate_pids(procs["server"], "server")
    t0 = time.time()
    while time.time() - t0 < 6:
        if health() is None:
            break
        time.sleep(0.4)
    left = find_procs()
    if any(left.values()):
        print("! Remaining processes: %s" % left)
        return 1
    _cleanup_pid_files()
    print("Workflow stopped.")
    return 0


def cmd_status():
    procs = find_procs()
    info = public_url()
    print("=== ScreenPass Relay workflow status (%s) ===" % CONFIG.get("profile", ""))
    print("Server process    : %s" % (procs["server"] or "not running"))
    print("Tunnel supervisor : %s" % (procs["tunnel"] or "not running"))
    print("Tunnel client     : %s" % (procs["children"] or "not running"))
    print("Local /healthz    : %s" % (health() or "no response"))
    local = _local_entry()
    if local:
        print("Local entry       : %s" % local)
    if info and info.get("entry"):
        print("Public entry      : %s" % info["entry"])
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m screenpass.workflow",
                                 description="Start/stop the ScreenPass Relay workflow for a profile.")
    ap.add_argument("--config", default=None, help="path to a profile JSON (or SCREENPASS_CONFIG)")
    ap.add_argument("action", nargs="?", default="status", choices=["start", "stop", "restart", "status"])
    args = ap.parse_args(argv)
    global CONFIG, CONFIG_PATH, CONFIG_PATH_NORM
    if args.config:
        CONFIG = load_config(args.config)
        CONFIG_PATH = CONFIG["_config_path"]
        CONFIG_PATH_NORM = os.path.normcase(os.path.abspath(CONFIG_PATH))
    if args.action == "start":
        return cmd_start()
    if args.action == "stop":
        return cmd_stop()
    if args.action == "restart":
        cmd_stop()
        time.sleep(1)
        return cmd_start()
    return cmd_status()


if __name__ == "__main__":
    sys.exit(main())
