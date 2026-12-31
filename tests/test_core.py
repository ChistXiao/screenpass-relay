# -*- coding: utf-8 -*-
"""Standard-library unittest suite for ScreenPass Relay (runs on Windows CI)."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from screenpass import config as C  # noqa: E402
from screenpass import server as S  # noqa: E402


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class ConfigTests(unittest.TestCase):
    def test_deep_merge(self):
        base = {"a": {"b": 1, "c": 2}, "d": 3}
        out = C.deep_merge(base, {"a": {"b": 9}, "e": 4})
        self.assertEqual(out, {"a": {"b": 9, "c": 2}, "d": 3, "e": 4})
        self.assertEqual(base["a"]["b"], 1)  # input not mutated

    def test_example_profile_paths(self):
        cfg = C.load_config(os.path.join(ROOT, "config", "example.json"))
        self.assertEqual(cfg["capture"]["mode"], "image_dir")
        self.assertEqual(cfg["tunnel"]["provider"], "none")
        self.assertEqual(cfg["capture"]["image_dir"]["directory"],
                         os.path.normpath(os.path.join(ROOT, "runtime", "inbox")))
        self.assertTrue(os.path.isabs(cfg["auth"]["password_file"]))
        self.assertTrue(os.path.isabs(cfg["server"]["page_template"]))

    def test_wechat_profile(self):
        cfg = C.load_config(os.path.join(ROOT, "config", "wechat_member_qr.example.json"))
        self.assertEqual(cfg["capture"]["mode"], "window")
        self.assertEqual(cfg["capture"]["process_exe"], "WeChatAppEx.exe")
        self.assertTrue(cfg["counter"]["enabled"])
        self.assertEqual(cfg["app"]["quota_total"], 400)
        self.assertEqual(cfg["app"]["unit"], "币")


class PasswordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="screenpass_pw_")
        self.old_state = S.PASSWORD_STATE_FILE
        S.PASSWORD_STATE_FILE = os.path.join(self.tmp, "password_state.json")
        self.cka = os.path.join(self.tmp, "passwords.txt")
        with open(self.cka, "w", encoding="utf-8") as f:
            f.write("1111\n2222\n3333\n")

    def tearDown(self):
        S.PASSWORD_STATE_FILE = self.old_state
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_calendar_rotation_crosses_midnight(self):
        today = date.today()
        S.PasswordManager(self.cka)  # fresh state: index 0 active today
        # Simulate the clock reaching the next local midnight.
        pm = S.PasswordManager(self.cka)
        pm._tick(today + timedelta(days=1))
        self.assertEqual(pm.index, 1)
        self.assertFalse(pm.locked)
        self.assertEqual(pm.day, (today + timedelta(days=1)).isoformat())
        self.assertEqual(pm.check("2222"), "ok")
        self.assertEqual(pm.check("1111"), "wrong")
        info = pm.active_info()
        valid = datetime.fromtimestamp(info["valid_until_ms"] / 1000.0)
        self.assertEqual((valid.hour, valid.minute, valid.second), (0, 0, 0))
        self.assertEqual(valid.date(), today + timedelta(days=2))

    def test_mode_normalization_keeps_secret_unchanged(self):
        pm = S.PasswordManager(self.cka)
        self.assertEqual(pm.check("1111"), "ok")
        with open(self.cka, "w", encoding="utf-8") as f:
            f.write("9999\n")  # operator replaced the list
        self.assertEqual(pm.check("9999"), "ok")
        self.assertEqual(pm.check("1111"), "wrong")

    def test_rotate_until_exhausted_then_append_unlocks(self):
        pm = S.PasswordManager(self.cka)
        today = date.today()
        for step in range(1, 3):
            pm._tick(today + timedelta(days=step))
            self.assertEqual(pm.index, step)
            self.assertFalse(pm.locked)
        pm._tick(today + timedelta(days=3))
        self.assertTrue(pm.locked)
        self.assertEqual(pm.check("3333"), "locked")
        # Operator appends a fresh password while the list is exhausted.
        with open(self.cka, "a", encoding="utf-8") as f:
            f.write("4444\n")
        self.assertEqual(pm.check("4444"), "ok")
        self.assertFalse(pm.locked)
        self.assertEqual(pm.index, 3)
        # Next midnight exhausts the list again.
        pm._tick(today + timedelta(days=4))
        self.assertTrue(pm.locked)
        self.assertTrue(os.path.exists(S.PASSWORD_STATE_FILE))

    def test_old_state_file_gets_day_migrated(self):
        legacy_at = int(time.time() * 1000)
        with open(S.PASSWORD_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"index": 0, "activated_at_ms": legacy_at, "locked": False}, f)
        pm = S.PasswordManager(self.cka)
        info = pm.active_info()
        self.assertEqual(info["day"], date.today().isoformat())
        self.assertEqual(info["index"], 0)
        self.assertFalse(info["locked"])

    def test_persistence_roundtrip(self):
        pm = S.PasswordManager(self.cka)
        pm._tick(date.today() + timedelta(days=1))
        pm2 = S.PasswordManager(self.cka)
        self.assertEqual(pm2.index, 1)
        self.assertEqual(pm2.check("2222"), "ok")
        self.assertFalse(pm2.locked)


class CounterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="screenpass_cnt_")
        self.old_jsonl, self.old_csv, self.old_quota = S.EVENTS_JSONL, S.EVENTS_CSV, S.QUOTA_TOTAL
        S.EVENTS_JSONL = os.path.join(self.tmp, "events.jsonl")
        S.EVENTS_CSV = os.path.join(self.tmp, "events.csv")
        S.QUOTA_TOTAL = 400

    def tearDown(self):
        S.EVENTS_JSONL, S.EVENTS_CSV, S.QUOTA_TOTAL = self.old_jsonl, self.old_csv, self.old_quota
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _feed(self, tracker, value, verify=True, ts=1000):
        for _ in range(2):
            tracker.observe(value, ts, 1, 0, 0.99, verify_fn=(lambda v: verify))

    def test_any_decrease_is_recorded(self):
        t = S.CounterTracker()
        self._feed(t, 557)
        self.assertEqual(t.stable, 557)
        self.assertEqual(t.count, 0)
        self._feed(t, 510)
        self.assertEqual(t.count, 1)
        self.assertEqual(t.total, 47)
        evt = t.records[-1]
        self.assertEqual(evt["amount"], 47)
        self.assertEqual(evt["balance_before"], 557)
        self.assertEqual(evt["balance_after"], 510)
        self.assertEqual(evt["event"], "change")
        self.assertTrue(os.path.exists(S.EVENTS_JSONL))

    def test_unverified_change_not_committed(self):
        t = S.CounterTracker()
        self._feed(t, 557)
        self._feed(t, 500, verify=False)
        self.assertEqual(t.count, 0)
        self.assertEqual(t.stable, 557)
        self._feed(t, 500, verify=None)
        self.assertEqual(t.count, 1)
        self.assertEqual(t.total, 57)

    def test_increase_not_recorded(self):
        t = S.CounterTracker()
        self._feed(t, 500)
        self._feed(t, 520)
        self.assertEqual(t.count, 0)
        self.assertEqual(t.stable, 520)

    def test_history_restore_and_quota_snapshot(self):
        with open(S.EVENTS_JSONL, "w", encoding="utf-8") as f:
            for i, amt in ((1, 10), (2, 20)):
                f.write(json.dumps({"event": "change", "id": i, "time": "2027-01-01 00:00:0%d" % i,
                                    "amount": amt, "balance_before": 500 - i, "balance_after": 500 - i - amt}) + "\n")
        mgr = S.QrManager()
        snap = mgr.withdrawals_snapshot()
        self.assertEqual(snap["count"], 2)
        self.assertEqual(snap["total"], 30)
        self.assertEqual([r["id"] for r in snap["records"]], [2, 1])
        self.assertEqual((snap["quota_total"], snap["quota_used"], snap["quota_remaining"]), (400, 30, 370))
        st = mgr.status()
        self.assertEqual(st["events_count"], 2)
        self.assertEqual(st["quota_remaining"], 370)
        self.assertNotIn("{{", json.dumps(st, ensure_ascii=False))
        self.assertEqual(st["app_name"], S.APP.get("name", ""))


class QrTests(unittest.TestCase):
    def test_render_verify_roundtrip(self):
        for i in range(6):
            payload = "https://example.invalid/relay/roundtrip-%d?k=%d" % (i, i * 7919)
            png = S.render_qr_png(payload)
            self.assertTrue(png.startswith(b"\x89PNG"))
            self.assertTrue(S.verify_qr_png(png, payload), payload)

    def test_parse_payload_dynamic_suffix(self):
        ts = int(time.time() * 1000)
        suffix = format(ts * 100, "X")
        base = "SP-DEMO-0001"
        code, dynamic = S.parse_payload(base + suffix, ts)
        self.assertTrue(dynamic)
        self.assertEqual(code, base)
        self.assertEqual(S.parse_payload("STATIC-PAYLOAD-123", ts), ("STATIC-PAYLOAD-123", False))

    def test_build_processed_png_from_synthetic_frame(self):
        import cv2
        import numpy as np
        payload = "https://example.invalid/relay/crop-check"
        img = cv2.cvtColor(cv2.imdecode(np.frombuffer(S.render_qr_png(payload, 10, 4), np.uint8), cv2.IMREAD_COLOR),
                           cv2.COLOR_BGR2GRAY)
        frame = cv2.cvtColor(cv2.copyMakeBorder(img, 80, 80, 80, 80, cv2.BORDER_CONSTANT, value=255), cv2.COLOR_GRAY2BGR)
        data, pts, _ = cv2.QRCodeDetector().detectAndDecode(frame)
        self.assertEqual(data, payload)
        png, note = S.build_processed_png(frame, pts, payload)
        self.assertIsNotNone(png)
        self.assertIsNone(note)
        self.assertTrue(S.verify_qr_png(png, payload))


class PageTests(unittest.TestCase):
    def test_render_page_has_no_placeholders_left(self):
        out = S.render_page()
        self.assertNotIn("{{", out)
        self.assertNotRegex(out, r"\{\{[A-Z_]+\}\}")
        self.assertIn("<title>%s</title>" % S._esc(S.APP["page_title"]), out)
        start = out.index("var CFG = ") + len("var CFG = ")
        end = out.index(";\n", start)
        cfg = json.loads(out[start:end])
        self.assertEqual(cfg["unit"], S.APP["unit"])
        self.assertEqual(cfg["passwordLength"], S.PASSWORD_LENGTH)

    def test_html_escaping(self):
        old = S.APP.get("name")
        try:
            S.APP["name"] = "<script>alert(1)</script>"
            out = S.render_page()
            self.assertNotIn("<script>alert(1)</script>", out)
            self.assertIn("&lt;script&gt;", out)
        finally:
            S.APP["name"] = old


class ImageDirEndToEndTest(unittest.TestCase):
    def test_image_dir_relay_roundtrip(self):
        import qrcode

        tmp = tempfile.mkdtemp(prefix="screenpass_e2e_")
        inbox = os.path.join(tmp, "inbox")
        os.makedirs(inbox)
        pwfile = os.path.join(tmp, "passwords.txt")
        with open(pwfile, "w", encoding="utf-8") as f:
            f.write("1234\n")
        port = _free_port()
        token = "e2e-fixed-token-0001"
        cfg = {
            "profile": "e2e",
            "runtime_dir": tmp,
            "app": {"name": "E2E 示例", "unit": "点", "quota_total": 0, "show_events": False},
            "capture": {
                "mode": "image_dir",
                "interval_active_s": 0.25, "interval_idle_s": 0.35, "on_demand_max_age_s": 0.2,
                "image_dir": {"directory": inbox, "pattern": "*.png", "min_interval_s": 0.2},
            },
            "actions": {
                "restore_minimized": False,
                "tab_refresh": {"enabled": False},
                "value_refresh": {"enabled": False},
                "decode_recovery": {"enabled": False},
            },
            "counter": {"enabled": False},
            "auth": {"password_file": pwfile},
            "server": {"port": port, "path_token": token},
            "tunnel": {"provider": "none"},
        }
        cfg_path = os.path.join(tmp, "e2e.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        env = os.environ.copy()
        env["SCREENPASS_PORT"] = str(port)
        env["PYTHONPATH"] = ROOT + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        proc = subprocess.Popen([sys.executable, "-m", "screenpass.server", "--config", cfg_path],
                                cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        base = "http://127.0.0.1:%d" % port
        entry = "%s/q/%s/" % (base, token)
        try:
            self._wait(lambda: self._get(base + "/healthz")[0] == 200, 25, "server healthz")
            payload1 = "https://example.invalid/e2e/first?n=1"
            self._write_qr(qrcode, os.path.join(inbox, "feed.png"), payload1)

            status, data = self._post(entry + "api/login", {"password": "1234"})
            self.assertEqual(status, 200)
            self.assertTrue(data.get("ok"))
            sid = data["sid"]
            headers = {"Authorization": "Bearer " + sid}

            def first_seen():
                code, st = self._get(entry + "api/status", headers)
                return code == 200 and st.get("version", 0) >= 1 and st.get("ok")
            self._wait(first_seen, 25, "first decoded version")
            status, st = self._get(entry + "api/status", headers)
            self.assertEqual(st["app_name"], "E2E 示例")
            self.assertEqual(st["source"], "image_dir")
            self.assertEqual(st["window_title"], "image_dir:feed.png")

            code, st = self._get(entry + "api/status", {"Authorization": "Bearer wrong"})
            self.assertEqual(code, 401)
            code, st = self._get(entry + "api/events", headers)
            self.assertEqual(code, 200)
            self.assertTrue(st.get("ok"))

            req = urllib.request.Request(entry + "api/qr.png", headers=headers)
            with urllib.request.urlopen(req, timeout=10) as r:
                png = r.read()
                self.assertEqual(r.status, 200)
            self.assertTrue(png.startswith(b"\x89PNG"))
            import cv2
            import numpy as np
            arr = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
            decoded, _, _ = cv2.QRCodeDetector().detectAndDecode(arr)
            self.assertEqual(decoded, payload1)

            payload2 = "https://example.invalid/e2e/second?n=2"
            self._write_qr(qrcode, os.path.join(inbox, "feed.png"), payload2)

            def second_seen():
                code, st = self._get(entry + "api/status", headers)
                return code == 200 and st.get("version", 0) >= 2 and st.get("ok")
            self._wait(second_seen, 25, "second decoded version")
            req = urllib.request.Request(entry + "api/qr.png", headers=headers)
            with urllib.request.urlopen(req, timeout=10) as r:
                png2 = r.read()
            arr = cv2.imdecode(np.frombuffer(png2, np.uint8), cv2.IMREAD_COLOR)
            decoded, _, _ = cv2.QRCodeDetector().detectAndDecode(arr)
            self.assertEqual(decoded, payload2)
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=8)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            shutil.rmtree(tmp, ignore_errors=True)

    @staticmethod
    def _write_qr(qrcode, path, payload):
        qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=4)
        qr.add_data(payload)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
        tmp = path + ".tmp.png"
        img.save(tmp, format="PNG")
        os.replace(tmp, path)

    @staticmethod
    def _get(url, headers=None):
        req = urllib.request.Request(url, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                body = r.read()
                try:
                    return r.status, json.loads(body.decode("utf-8"))
                except Exception:
                    return r.status, body
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read().decode("utf-8"))
            except Exception:
                return e.code, {}

    @staticmethod
    def _post(url, obj):
        data = json.dumps(obj).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read().decode("utf-8"))
            except Exception:
                return e.code, {}

    def _wait(self, fn, timeout, label):
        deadline = time.time() + timeout
        last_exc = None
        while time.time() < deadline:
            try:
                if fn():
                    return
            except Exception as e:  # noqa: BLE001
                last_exc = e
            time.sleep(0.25)
        raise AssertionError("timeout waiting for %s (%s)" % (label, last_exc))


if __name__ == "__main__":
    unittest.main(verbosity=2)
